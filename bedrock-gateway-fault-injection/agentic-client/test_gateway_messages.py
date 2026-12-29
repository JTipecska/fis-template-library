import unittest

import gateway_messages as gm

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


class GatewayMessageTranslationTests(unittest.TestCase):
    def test_gateway_url_uses_the_bedrock_runtime_host_the_fis_action_targets(self):
        self.assertEqual(
            gm.gateway_url("us-east-1", "gw_EXAMPLE1234567890abcd"),
            "https://bedrock-runtime.us-east-1.amazonaws.com/gateway/gw_EXAMPLE1234567890abcd/anthropic/v1/messages",
        )

    def test_request_carries_tool_and_translated_conversation(self):
        messages = [
            {"role": "user", "content": [{"text": "Use the tool."}]},
            {
                "role": "assistant",
                "content": [{"toolUse": {"toolUseId": "t1", "name": "lookup_weather", "input": {"city": "Sydney"}}}],
            },
            {
                "role": "user",
                "content": [{"toolResult": {"toolUseId": "t1", "content": [{"json": {"temperatureC": 22}}]}}],
            },
        ]
        request = gm.build_request("agent-model", messages, TOOL_SPEC, 128)
        self.assertEqual(request["model"], "agent-model")
        self.assertEqual(request["tools"][0]["input_schema"]["required"], ["city"])
        self.assertEqual(request["messages"][0]["content"], [{"type": "text", "text": "Use the tool."}])
        self.assertEqual(
            request["messages"][1]["content"][0],
            {"type": "tool_use", "id": "t1", "name": "lookup_weather", "input": {"city": "Sydney"}},
        )
        self.assertEqual(
            request["messages"][2]["content"][0],
            {"type": "tool_result", "tool_use_id": "t1", "content": '{"temperatureC": 22}'},
        )

    def test_response_is_returned_in_the_converse_shape_the_tool_check_reads(self):
        body = {
            "content": [
                {"type": "text", "text": "Checking."},
                {"type": "tool_use", "id": "toolu_1", "name": "lookup_weather", "input": {"city": "Sydney"}},
            ],
            "stop_reason": "tool_use",
        }
        response = gm.to_converse_response(body)
        content = response["output"]["message"]["content"]
        self.assertEqual(content[0], {"text": "Checking."})
        self.assertEqual(content[1]["toolUse"]["toolUseId"], "toolu_1")
        self.assertEqual(response["stopReason"], "tool_use")

    def test_policy_refusal_is_detected_from_the_gateway_header(self):
        refused = {"X-Amzn-Gateway-Refusal": "gateway_spending_limit_exceeded", "x-should-retry": "false"}
        self.assertTrue(gm.is_policy_refusal(refused))
        self.assertEqual(gm.gateway_decision(refused)["should_retry"], "false")

    def test_model_or_network_failure_is_not_a_policy_refusal(self):
        self.assertFalse(gm.is_policy_refusal({"x-amzn-gateway-retries": "1"}))
        self.assertFalse(gm.is_policy_refusal({}))

    def test_unknown_content_block_is_rejected(self):
        with self.assertRaises(ValueError):
            gm.to_anthropic_messages([{"role": "user", "content": [{"image": {}}]}])


if __name__ == "__main__":
    unittest.main()
