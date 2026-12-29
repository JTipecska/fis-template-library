"""Translate between the Converse message shape and the Anthropic Messages API.

Amazon Bedrock Gateway serves the Anthropic Messages, OpenAI Chat Completions, and
OpenAI Responses APIs. It does not serve Converse. The workload keeps one internal
message shape (Converse) so the same tool-call check runs on the gateway route and
on the direct fallback route.
"""

from __future__ import annotations

import json
from typing import Any

ANTHROPIC_VERSION = "2023-06-01"


def gateway_url(region: str, gateway_id: str) -> str:
    return f"https://bedrock-runtime.{region}.amazonaws.com/gateway/{gateway_id}/anthropic/v1/messages"


def to_anthropic_tool(tool_spec: dict[str, Any]) -> dict[str, Any]:
    spec = tool_spec["toolSpec"]
    return {
        "name": spec["name"],
        "description": spec["description"],
        "input_schema": spec["inputSchema"]["json"],
    }


def _to_anthropic_block(block: dict[str, Any]) -> dict[str, Any]:
    if "text" in block:
        return {"type": "text", "text": block["text"]}
    if "toolUse" in block:
        tool_use = block["toolUse"]
        return {
            "type": "tool_use",
            "id": tool_use["toolUseId"],
            "name": tool_use["name"],
            "input": tool_use.get("input", {}),
        }
    if "toolResult" in block:
        tool_result = block["toolResult"]
        parts = []
        for item in tool_result.get("content", []):
            parts.append(json.dumps(item["json"]) if "json" in item else item.get("text", ""))
        return {
            "type": "tool_result",
            "tool_use_id": tool_result["toolUseId"],
            "content": "\n".join(parts),
        }
    raise ValueError(f"unsupported content block: {sorted(block)}")


def to_anthropic_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {"role": message["role"], "content": [_to_anthropic_block(b) for b in message["content"]]}
        for message in messages
    ]


def build_request(
    model: str, messages: list[dict[str, Any]], tool_spec: dict[str, Any], max_tokens: int
) -> dict[str, Any]:
    return {
        "model": model,
        "max_tokens": max_tokens,
        "temperature": 0,
        "tools": [to_anthropic_tool(tool_spec)],
        "messages": to_anthropic_messages(messages),
    }


def to_converse_response(body: dict[str, Any]) -> dict[str, Any]:
    content: list[dict[str, Any]] = []
    for block in body.get("content", []):
        if block.get("type") == "text":
            content.append({"text": block.get("text", "")})
        elif block.get("type") == "tool_use":
            content.append(
                {
                    "toolUse": {
                        "toolUseId": block["id"],
                        "name": block["name"],
                        "input": block.get("input", {}),
                    }
                }
            )
    return {
        "output": {"message": {"role": "assistant", "content": content}},
        "stopReason": body.get("stop_reason"),
    }


def gateway_decision(headers: dict[str, str]) -> dict[str, str | None]:
    """Return the gateway's own account of what it did with a request."""
    lowered = {key.lower(): value for key, value in headers.items()}
    return {
        "refusal": lowered.get("x-amzn-gateway-refusal"),
        "provider": lowered.get("x-amzn-gateway-provider"),
        "retries": lowered.get("x-amzn-gateway-retries"),
        "should_retry": lowered.get("x-should-retry"),
    }


def is_policy_refusal(headers: dict[str, str]) -> bool:
    """True when the gateway policy refused the request (spend, rate, or access).

    A policy refusal is a governance decision. The workload must not retry it on
    another route, because a direct fallback would bypass the limit that refused it.
    """
    return gateway_decision(headers)["refusal"] is not None
