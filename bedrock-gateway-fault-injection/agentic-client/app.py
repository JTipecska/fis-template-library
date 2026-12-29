#!/usr/bin/env python3
"""Run a bounded Bedrock agentic failover workload for FIS validation."""

from __future__ import annotations

import json
import logging
import os
import time
import urllib.error
import urllib.request
from typing import Any

import boto3
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

import gateway_messages

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
LOGGER = logging.getLogger("bedrock-fis-agentic-client")

RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504, 529}
TOOL_SPEC = {
    "toolSpec": {
        "name": "lookup_weather",
        "description": "Return a deterministic weather observation for a city.",
        "inputSchema": {
            "json": {
                "type": "object",
                "properties": {"city": {"type": "string"}},
                "required": ["city"],
            }
        },
    }
}


def env_int(name: str, default: int) -> int:
    return int(os.environ.get(name, str(default)))


class GatewayHTTPError(Exception):
    """An HTTP error returned on the Amazon Bedrock Gateway route."""

    def __init__(self, status: int, headers: dict[str, str]) -> None:
        super().__init__(f"gateway returned HTTP {status}")
        self.status = status
        self.headers = headers


class GatewayPolicyRefusal(GatewayHTTPError):
    """The gateway policy refused the request. Never retried on another route."""


def response_status(error: Exception) -> int | None:
    if isinstance(error, GatewayHTTPError):
        return error.status
    if isinstance(error, ClientError):
        return error.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
    return getattr(error, "response", {}).get("ResponseMetadata", {}).get("HTTPStatusCode")


def metric_data(name: str, value: float, route: str) -> dict[str, Any]:
    return {
        "MetricName": name,
        "Dimensions": [
            {"Name": "WorkloadId", "Value": os.environ["WORKLOAD_ID"]},
            {"Name": "Route", "Value": route},
        ],
        "Value": value,
        "Unit": "Count" if name not in {"InvocationLatencyMs", "FailoverSeconds"} else ("Milliseconds" if name == "InvocationLatencyMs" else "Seconds"),
    }


class AgenticClient:
    def __init__(self) -> None:
        self.primary_region = os.environ["PRIMARY_REGION"]
        self.fallback_region = os.environ["FALLBACK_REGION"]
        self.model_id = os.environ["MODEL_ID"]
        self.route_mode = os.environ.get("PRIMARY_ROUTE_MODE", "direct")
        if self.route_mode not in {"direct", "bedrock-gateway"}:
            raise ValueError("PRIMARY_ROUTE_MODE must be direct or bedrock-gateway")
        self.gateway_id = os.environ["GATEWAY_ID"] if self.route_mode == "bedrock-gateway" else ""
        self.gateway_model = os.environ.get("GATEWAY_MODEL", "")
        if self.route_mode == "bedrock-gateway" and not self.gateway_model:
            raise ValueError("GATEWAY_MODEL is required when PRIMARY_ROUTE_MODE is bedrock-gateway")
        self.read_timeout = env_int("READ_TIMEOUT_SECONDS", 5)
        self.max_attempts = env_int("MAX_ATTEMPTS", 2)
        self.initial_backoff = float(os.environ.get("INITIAL_BACKOFF_SECONDS", "0.25"))
        self.max_backoff = float(os.environ.get("MAX_BACKOFF_SECONDS", "2"))
        self.cloudwatch = boto3.client("cloudwatch", region_name=self.primary_region)
        self.client_config = Config(
            connect_timeout=3,
            read_timeout=env_int("READ_TIMEOUT_SECONDS", 5),
            retries={"mode": "standard", "max_attempts": 1},
        )

    def publish(self, metrics: list[dict[str, Any]]) -> None:
        try:
            self.cloudwatch.put_metric_data(Namespace="Bedrock/FIS", MetricData=metrics)
        except (BotoCoreError, ClientError) as error:
            LOGGER.warning("metric_publish_failed error=%s", type(error).__name__)

    @staticmethod
    def initial_messages() -> list[dict[str, Any]]:
        return [
            {
                "role": "user",
                "content": [
                    {
                        "text": "Use the lookup_weather tool for Sydney, then summarize the observation in one sentence."
                    }
                ],
            }
        ]

    def gateway_messages_call(self, messages: list[dict[str, Any]]) -> tuple[dict[str, Any], float]:
        """Call the model through Amazon Bedrock Gateway on the Anthropic Messages API.

        Each call opens a new connection, so an established connection cannot hide a
        newly injected client-path fault.
        """
        if messages and messages[0]["role"] != "user":
            messages = self.initial_messages() + messages
        url = gateway_messages.gateway_url(self.primary_region, self.gateway_id)
        body = json.dumps(
            gateway_messages.build_request(self.gateway_model, messages, TOOL_SPEC, 128)
        ).encode("utf-8")
        headers = {
            "content-type": "application/json",
            "anthropic-version": gateway_messages.ANTHROPIC_VERSION,
        }
        signed = AWSRequest(method="POST", url=url, data=body, headers=headers)
        SigV4Auth(boto3.Session().get_credentials(), "bedrock", self.primary_region).add_auth(signed)
        request = urllib.request.Request(url, data=body, method="POST", headers=dict(signed.headers))
        started = time.monotonic()
        try:
            with urllib.request.urlopen(request, timeout=self.read_timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
                decision = gateway_messages.gateway_decision(dict(response.headers.items()))
        except urllib.error.HTTPError as error:
            error_headers = dict(error.headers.items())
            decision = gateway_messages.gateway_decision(error_headers)
            LOGGER.warning(
                "gateway_error status=%s refusal=%s gateway_retries=%s should_retry=%s",
                error.code,
                decision["refusal"],
                decision["retries"],
                decision["should_retry"],
            )
            if gateway_messages.is_policy_refusal(error_headers):
                raise GatewayPolicyRefusal(error.code, error_headers) from error
            raise GatewayHTTPError(error.code, error_headers) from error
        latency_ms = (time.monotonic() - started) * 1000
        LOGGER.info(
            "gateway_response gateway_retries=%s provider=%s",
            decision["retries"],
            decision["provider"],
        )
        return gateway_messages.to_converse_response(payload), latency_ms

    def converse(self, route: str, messages: list[dict[str, Any]]) -> tuple[dict[str, Any], float]:
        if route == "primary" and self.route_mode == "bedrock-gateway":
            return self.gateway_messages_call(messages)
        region = self.primary_region if route == "primary" else self.fallback_region
        client = boto3.client("bedrock-runtime", region_name=region, config=self.client_config)
        started = time.monotonic()
        try:
            response = client.converse(
                modelId=self.model_id,
                messages=messages,
                toolConfig={"tools": [TOOL_SPEC]},
                inferenceConfig={"maxTokens": 128, "temperature": 0},
            )
        finally:
            client.close()
        latency_ms = (time.monotonic() - started) * 1000
        return response, latency_ms

    def invoke_with_retry(
        self, route: str, messages: list[dict[str, Any]]
    ) -> tuple[dict[str, Any], float, int]:
        delay = self.initial_backoff
        last_error: Exception | None = None
        for attempt in range(1, self.max_attempts + 1):
            try:
                response, latency_ms = self.converse(route, messages)
                return response, latency_ms, attempt
            except Exception as error:
                last_error = error
                status = response_status(error)
                retryable = (
                    status in RETRYABLE_STATUS_CODES or status is None
                ) and not isinstance(error, GatewayPolicyRefusal)
                LOGGER.warning(
                    "model_call_failed route=%s attempt=%s status=%s retryable=%s error=%s",
                    route,
                    attempt,
                    status,
                    retryable,
                    type(error).__name__,
                )
                if not retryable or attempt == self.max_attempts:
                    break
                time.sleep(min(delay, self.max_backoff))
                delay = min(delay * 2, self.max_backoff)
        assert last_error is not None
        raise last_error

    @staticmethod
    def execute_tool(response: dict[str, Any]) -> tuple[dict[str, Any], bool, dict[str, Any] | None]:
        message = response.get("output", {}).get("message", {})
        content = message.get("content", [])
        tool_uses = [item["toolUse"] for item in content if "toolUse" in item]
        if not tool_uses:
            return response, False, None
        tool_use = tool_uses[0]
        city = tool_use.get("input", {}).get("city", "unknown")
        tool_result = {
            "role": "user",
            "content": [
                {
                    "toolResult": {
                        "toolUseId": tool_use["toolUseId"],
                        "content": [{"json": {"city": city, "temperatureC": 22, "condition": "clear"}}],
                    }
                }
            ],
        }
        return {"tool_result": tool_result}, True, message

    def run_once(self) -> None:
        started = time.monotonic()
        messages = self.initial_messages()
        primary_error: Exception | None = None
        route = "primary"
        try:
            response, latency_ms, attempts = self.invoke_with_retry("primary", messages)
            self.publish([
                metric_data("PrimarySuccess", 1, route),
                metric_data("InvocationLatencyMs", latency_ms, route),
            ])
            LOGGER.info("primary_success attempts=%s latency_ms=%.0f", attempts, latency_ms)
        except GatewayPolicyRefusal as error:
            # A spend, rate, or access refusal is the gateway doing its job. Falling
            # back to a direct route would bypass the policy that refused the request.
            self.publish([
                metric_data("GatewayPolicyRefusal", 1, route),
                metric_data("AgentTaskFailure", 1, route),
            ])
            LOGGER.error("agent_task_refused_by_gateway_policy status=%s", error.status)
            return
        except Exception as error:
            primary_error = error
            self.publish([metric_data("PrimaryError", 1, route)])
            LOGGER.warning("primary_exhausted error=%s", type(error).__name__)
            route = "fallback"
            try:
                response, latency_ms, attempts = self.invoke_with_retry("fallback", messages)
                self.publish([
                    metric_data("FallbackInvocation", 1, route),
                    metric_data("InvocationLatencyMs", latency_ms, route),
                ])
                LOGGER.info("fallback_success attempts=%s latency_ms=%.0f", attempts, latency_ms)
            except Exception as fallback_error:
                self.publish([metric_data("AgentTaskFailure", 1, route)])
                LOGGER.error(
                    "agent_task_failed primary=%s fallback=%s",
                    type(primary_error).__name__,
                    type(fallback_error).__name__,
                )
                return

        tool_result, tool_called, assistant_message = self.execute_tool(response)
        if tool_called and assistant_message is not None:
            self.publish([metric_data("ToolCallCompleted", 1, route)])
            LOGGER.info("tool_call_completed route=%s", route)
            follow_up_messages = [assistant_message, tool_result["tool_result"]]
            try:
                final_response, final_latency_ms, final_attempts = self.invoke_with_retry(
                    route, follow_up_messages
                )
                self.publish([metric_data("InvocationLatencyMs", final_latency_ms, route)])
                LOGGER.info(
                    "tool_result_completed route=%s attempts=%s latency_ms=%.0f stop_reason=%s",
                    route,
                    final_attempts,
                    final_latency_ms,
                    final_response.get("stopReason"),
                )
            except Exception as error:
                self.publish([metric_data("AgentTaskFailure", 1, route)])
                LOGGER.error("tool_result_failed route=%s error=%s", route, type(error).__name__)
                return
        else:
            self.publish([metric_data("ToolCallMiss", 1, route)])
            LOGGER.warning("tool_call_missing route=%s", route)
        self.publish([
            metric_data("AgentTaskSuccess", 1, route),
            metric_data("FailoverSeconds", time.monotonic() - started, route),
        ])

    def run(self) -> None:
        duration = env_int("DURATION_SECONDS", 900)
        interval = env_int("REQUEST_INTERVAL_SECONDS", 10)
        deadline = time.monotonic() + duration
        LOGGER.info(
            "workload_started workload_id=%s primary_route_mode=%s primary_region=%s fallback_region=%s model_id=%s duration=%s",
            os.environ["WORKLOAD_ID"],
            self.route_mode,
            self.primary_region,
            self.fallback_region,
            self.model_id,
            duration,
        )
        while time.monotonic() < deadline:
            self.run_once()
            remaining = deadline - time.monotonic()
            if remaining > 0:
                time.sleep(min(interval, remaining))
        LOGGER.info("workload_finished workload_id=%s", os.environ["WORKLOAD_ID"])


if __name__ == "__main__":
    AgenticClient().run()
