#!/usr/bin/env python3
"""Validate a Bedrock agentic failover contract and optionally read AWS state."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

PLACEHOLDER = re.compile(r"<[^>]+>")
REQUIRED_TOP_LEVEL = {
    "name",
    "gateway_type",
    "workload_runtime",
    "primary",
    "fallback",
    "traffic",
    "retry",
    "success_criteria",
    "observability",
}
RETRYABLE_STATUSES = {429, 503, 529}
VALID_STRATEGIES = {
    "alternate-model",
    "alternate-source-region",
    "alternate-inference-profile",
    "application-defined",
}
VALID_GATEWAYS = {"agentcore", "litellm"}
VALID_RUNTIMES = {"ecs", "ec2", "eks", "lambda"}


def fail(message: str) -> None:
    raise ValueError(message)


def require_number(value: Any, name: str, minimum: float = 0) -> float:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        fail(f"{name} must be a number")
    if value < minimum:
        fail(f"{name} must be at least {minimum}")
    return float(value)


def require_string(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        fail(f"{name} must be a non-empty string")
    return value


def validate(contract: dict[str, Any], allow_placeholders: bool) -> None:
    missing = REQUIRED_TOP_LEVEL - contract.keys()
    if missing:
        fail(f"missing top-level fields: {', '.join(sorted(missing))}")

    gateway = require_string(contract["gateway_type"], "gateway_type")
    runtime = require_string(contract["workload_runtime"], "workload_runtime")
    if gateway not in VALID_GATEWAYS:
        fail(f"gateway_type must be one of {sorted(VALID_GATEWAYS)}")
    if runtime not in VALID_RUNTIMES:
        fail(f"workload_runtime must be one of {sorted(VALID_RUNTIMES)}")

    for route_name in ("primary", "fallback"):
        route = contract[route_name]
        if not isinstance(route, dict):
            fail(f"{route_name} must be an object")
        for field in ("source_region", "model_id", "bedrock_endpoint"):
            require_string(route.get(field), f"{route_name}.{field}")

    strategy = require_string(contract["fallback"].get("strategy"), "fallback.strategy")
    if strategy not in VALID_STRATEGIES:
        fail(f"fallback.strategy must be one of {sorted(VALID_STRATEGIES)}")

    traffic = contract["traffic"]
    require_number(traffic.get("peak_requests_per_minute"), "traffic.peak_requests_per_minute", 1)
    require_number(traffic.get("peak_input_tokens_per_minute"), "traffic.peak_input_tokens_per_minute", 1)
    require_number(traffic.get("max_tokens_per_request"), "traffic.max_tokens_per_request", 1)
    fraction = require_number(traffic.get("critical_traffic_fraction"), "traffic.critical_traffic_fraction")
    if fraction > 1:
        fail("traffic.critical_traffic_fraction must be at most 1")
    if not isinstance(traffic.get("streaming"), bool):
        fail("traffic.streaming must be true or false")

    retry = contract["retry"]
    attempts = int(require_number(retry.get("max_attempts"), "retry.max_attempts", 1))
    if attempts > 10:
        fail("retry.max_attempts must be at most 10")
    initial = require_number(retry.get("initial_backoff_ms"), "retry.initial_backoff_ms", 1)
    maximum = require_number(retry.get("max_backoff_ms"), "retry.max_backoff_ms", initial)
    if not isinstance(retry.get("jitter"), bool):
        fail("retry.jitter must be true or false")
    statuses = retry.get("retryable_statuses")
    if not isinstance(statuses, list) or not statuses:
        fail("retry.retryable_statuses must be a non-empty list")
    if not set(statuses).issubset(RETRYABLE_STATUSES):
        fail(f"retry.retryable_statuses may contain only {sorted(RETRYABLE_STATUSES)}")

    criteria = contract["success_criteria"]
    require_number(criteria.get("max_failover_seconds"), "success_criteria.max_failover_seconds", 1)
    error_rate = require_number(criteria.get("max_fallback_error_rate"), "success_criteria.max_fallback_error_rate")
    if error_rate > 1:
        fail("success_criteria.max_fallback_error_rate must be at most 1")
    require_number(criteria.get("max_p90_ttft_ms"), "success_criteria.max_p90_ttft_ms", 1)
    require_number(criteria.get("max_failback_seconds"), "success_criteria.max_failback_seconds", 1)

    alarm = contract["observability"].get("stop_condition_alarm_arn")
    require_string(alarm, "observability.stop_condition_alarm_arn")
    if not isinstance(contract["observability"].get("record_cloudtrail_inference_region"), bool):
        fail("observability.record_cloudtrail_inference_region must be true or false")
    if not isinstance(contract["observability"].get("require_tool_call_completion"), bool):
        fail("observability.require_tool_call_completion must be true or false")

    encoded_values = json.dumps(contract)
    if not allow_placeholders and PLACEHOLDER.search(encoded_values):
        fail("configuration still contains placeholders; use --allow-placeholders only for examples")


def run_aws(args: list[str], region: str) -> Any:
    result = subprocess.run(
        ["aws", *args, "--region", region, "--output", "json"],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        detail = result.stderr.strip().splitlines()[-1] if result.stderr.strip() else "unknown AWS CLI error"
        raise RuntimeError(detail)
    return json.loads(result.stdout or "null")


def check_aws(contract: dict[str, Any]) -> None:
    identity = subprocess.run(
        ["aws", "sts", "get-caller-identity", "--query", "Account", "--output", "text"],
        check=False,
        capture_output=True,
        text=True,
    )
    if identity.returncode != 0:
        raise RuntimeError("AWS identity check failed")
    print("AWS identity: available")

    for route_name in ("primary", "fallback"):
        route = contract[route_name]
        region = route["source_region"]
        model_id = route["model_id"]
        try:
            run_aws(["bedrock", "get-inference-profile", "--inference-profile-identifier", model_id], region)
            print(f"{route_name} inference profile: available in {region}")
        except RuntimeError:
            try:
                run_aws(["bedrock", "get-foundation-model", "--model-identifier", model_id], region)
                print(f"{route_name} foundation model: available in {region}")
            except RuntimeError as error:
                print(f"{route_name} model lookup: REVIEW ({error})")

        quotas = run_aws(["service-quotas", "list-service-quotas", "--service-code", "bedrock"], region)
        matches = [
            quota for quota in quotas.get("Quotas", [])
            if any(term in quota.get("QuotaName", "").lower() for term in ("token", "request"))
        ]
        print(f"{route_name} quota candidates: {len(matches)}")
        for quota in matches:
            name = quota.get("QuotaName", "unknown")
            value = quota.get("Value", "unknown")
            print(f"  {name}: {value}")

    alarm_arn = contract["observability"]["stop_condition_alarm_arn"]
    alarm_name = alarm_arn.rsplit(":", 1)[-1]
    alarm_region = alarm_arn.split(":")[3]
    alarms = run_aws(["cloudwatch", "describe-alarms", "--alarm-names", alarm_name], alarm_region)
    if alarms.get("MetricAlarms") or alarms.get("CompositeAlarms"):
        print("Stop-condition alarm: available")
    else:
        print("Stop-condition alarm: REVIEW (not found)")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--contract", required=True, type=Path)
    parser.add_argument("--allow-placeholders", action="store_true")
    parser.add_argument("--aws-readonly", action="store_true")
    args = parser.parse_args()

    try:
        contract = json.loads(args.contract.read_text())
        if not isinstance(contract, dict):
            fail("contract must be a JSON object")
        validate(contract, args.allow_placeholders)
        traffic = contract["traffic"]
        reserved = traffic["peak_requests_per_minute"] * (
            traffic["max_tokens_per_request"]
            + traffic["peak_input_tokens_per_minute"] / traffic["peak_requests_per_minute"]
        )
        print("Contract validation: PASS")
        print(f"Reserved input-plus-max-output tokens per minute: {reserved:.0f}")
        if args.aws_readonly:
            if args.allow_placeholders:
                fail("--aws-readonly cannot be used with --allow-placeholders")
            check_aws(contract)
    except (OSError, json.JSONDecodeError, ValueError, RuntimeError) as error:
        print(f"Contract preflight: FAIL: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
