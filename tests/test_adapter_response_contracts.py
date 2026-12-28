"""Tests for the common request and response boundaries of pipeline adapters."""

import asyncio
import unittest

import httpx

import adapter_validation
import lantern_kb as kb
import provider_adapters


class AdapterResponseContractTests(unittest.TestCase):
    def test_json_object_requires_mapping_and_json_compatible_values(self):
        source = {"model": "chat-a"}
        result = adapter_validation.require_json_object(source, "payload")
        self.assertEqual(result, source)
        self.assertIsNot(result, source)
        invalid_values = (
            None,
            [],
            "object",
            {1: "not a string key"},
            {"score": float("nan")},
            {"value": object()},
        )
        for invalid in invalid_values:
            with self.subTest(invalid=invalid):
                with self.assertRaises(adapter_validation.AdapterContractViolation):
                    adapter_validation.require_json_object(invalid, "payload")

    def test_model_ids_are_trimmed_and_deduplicated(self):
        self.assertEqual(
            adapter_validation.validate_model_ids(
                ["  qwen3:8b ", "llama3.2", "qwen3:8b"]
            ),
            ["qwen3:8b", "llama3.2"],
        )

    def test_model_ids_reject_non_string_empty_and_control_values(self):
        invalid_values = (None, "model-a", [None], [""], ["model\nname"], [4])
        for invalid in invalid_values:
            with self.subTest(invalid=invalid):
                with self.assertRaises(adapter_validation.AdapterContractViolation):
                    adapter_validation.validate_model_ids(invalid)

    def test_chat_request_contract_checks_model_messages_roles_and_stream(self):
        valid = {
            "model": "chat-a",
            "messages": [{"role": "user", "content": "Hello"}],
            "stream": False,
        }
        self.assertEqual(
            adapter_validation.validate_chat_request_payload(valid), valid
        )
        invalid_requests = (
            {**valid, "model": ""},
            {**valid, "messages": "not-a-list"},
            {**valid, "messages": [None]},
            {**valid, "messages": [{"content": "missing role"}]},
            {**valid, "stream": "false"},
        )
        for invalid in invalid_requests:
            with self.subTest(invalid=invalid):
                with self.assertRaises(adapter_validation.AdapterContractViolation):
                    adapter_validation.validate_chat_request_payload(invalid)

    def test_chat_response_contract_checks_normalised_completion_structure(self):
        valid = {
            "id": "chatcmpl-test",
            "object": "chat.completion",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": "Hello"},
                    "finish_reason": "stop",
                }
            ],
        }
        self.assertEqual(
            adapter_validation.validate_chat_response_payload(valid), valid
        )
        invalid_values = (
            [],
            {"choices": "not-a-list"},
            {"choices": [None]},
            {"choices": [{"message": []}]},
            {"choices": [{"message": {"role": "assistant", "content": {}}}]},
        )
        for invalid in invalid_values:
            with self.subTest(invalid=invalid):
                with self.assertRaises(adapter_validation.AdapterContractViolation):
                    adapter_validation.validate_chat_response_payload(invalid)

    def test_chat_response_requires_non_empty_choices_and_object_tool_calls(self):
        empty_choices = {
            "id": "chatcmpl-empty",
            "object": "chat.completion",
            "choices": [],
        }
        with self.assertRaisesRegex(
            adapter_validation.AdapterContractViolation,
            "non-empty list",
        ):
            adapter_validation.validate_chat_response_payload(empty_choices)

        malformed_tool_calls = {
            "id": "chatcmpl-tool",
            "object": "chat.completion",
            "choices": [
                {
                    "index": 0,
                    "message": {
                        "role": "assistant",
                        "tool_calls": [None],
                    },
                    "finish_reason": "tool_calls",
                }
            ],
        }
        with self.assertRaisesRegex(
            adapter_validation.AdapterContractViolation,
            "tool call 0 must be an object",
        ):
            adapter_validation.validate_chat_response_payload(malformed_tool_calls)

        valid_tool_call = {
            "id": "chatcmpl-tool",
            "object": "chat.completion",
            "choices": [
                {
                    "index": 0,
                    "message": {
                        "role": "assistant",
                        "tool_calls": [
                            {
                                "id": "call-1",
                                "type": "function",
                                "function": {"name": "lookup", "arguments": "{}"},
                            }
                        ],
                    },
                    "finish_reason": "tool_calls",
                }
            ],
        }
        self.assertEqual(
            adapter_validation.validate_chat_response_payload(valid_tool_call),
            valid_tool_call,
        )

    def test_stream_contract_requires_dict_state_and_safe_single_lines(self):
        state = {}
        self.assertIs(adapter_validation.validate_stream_state(state), state)
        self.assertEqual(
            adapter_validation.validate_stream_lines(
                ["data: {}", "", "data: [DONE]"], "stream"
            ),
            ["data: {}", "", "data: [DONE]"],
        )
        for invalid in (None, [], "state"):
            with self.subTest(invalid=invalid):
                with self.assertRaises(adapter_validation.AdapterContractViolation):
                    adapter_validation.validate_stream_state(invalid)
        for invalid in ("data: value", ["one\ntwo"], [None], {"line": "bad"}):
            with self.subTest(invalid=invalid):
                with self.assertRaises(adapter_validation.AdapterContractViolation):
                    adapter_validation.validate_stream_lines(invalid, "stream")

    def test_invalid_stream_adapter_output_is_converted_to_safe_sse_error(self):
        class InvalidTranslation(provider_adapters.OpenAICompatibleAdapter):
            def translate_stream_event(self, event_lines):
                return "not-a-list"

        async def run():
            def handler(request):
                return httpx.Response(
                    200,
                    headers={"Content-Type": "text/event-stream"},
                    content=b"data: original\n\n",
                )

            async with httpx.AsyncClient(
                transport=httpx.MockTransport(handler)
            ) as client:
                return "".join(
                    [
                        chunk
                        async for chunk in kb.stream_upstream_chat(
                            client,
                            "https://provider.example/v1/chat/completions",
                            {"model": "chat-a", "messages": [], "stream": True},
                            adapter=InvalidTranslation(),
                        )
                    ]
                )

        output = asyncio.run(run())
        self.assertIn("The upstream response could not be translated.", output)
        self.assertTrue(output.endswith("data: [DONE]\n\n"))
        self.assertNotIn("not-a-list", output)


if __name__ == "__main__":
    unittest.main()
