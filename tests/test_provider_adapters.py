"""Unit tests for the provider adapter registry and module switches."""

import asyncio
import base64
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import httpx

import lantern_kb as kb
import provider_adapters


PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+nmN8AAAAASUVORK5CYII="
)


class ProviderAdapterTests(unittest.TestCase):
    def test_registry_exposes_ollama_and_generic_openai_compatible_adapters(self):
        self.assertEqual(
            provider_adapters.available_adapters(),
            ("ollama", "ollama_native", "openai_compatible"),
        )
        self.assertEqual(
            provider_adapters.get_adapter("OLLAMA").adapter_id,
            "ollama",
        )
        self.assertEqual(
            provider_adapters.get_adapter("openai_compatible").adapter_id,
            "openai_compatible",
        )

    def test_unknown_adapter_fails_with_available_choices(self):
        with self.assertRaisesRegex(ValueError, "Available adapters"):
            provider_adapters.get_adapter("not-installed")


    def test_adapter_registration_is_explicit_and_scoped(self):
        class ExampleExtension(provider_adapters.ProviderAdapter):
            adapter_id = "example_extension"

        extension = ExampleExtension()
        with patch.dict(provider_adapters._ADAPTERS, {}, clear=False):
            provider_adapters.register_adapter(extension)
            self.assertIn(
                "example_extension", provider_adapters.available_adapters()
            )
            self.assertIs(
                provider_adapters.get_adapter("example_extension"), extension
            )
            with self.assertRaisesRegex(ValueError, "already registered"):
                provider_adapters.register_adapter(extension)
            with self.assertRaisesRegex(ValueError, "must use letters"):
                provider_adapters.register_adapter(
                    type("BadAdapter", (provider_adapters.ProviderAdapter,), {
                        "adapter_id": "bad adapter"
                    })()
                )

    def test_openai_base_url_with_v1_suffix_does_not_duplicate_path(self):
        adapter = provider_adapters.get_adapter("openai_compatible")
        self.assertEqual(
            adapter.chat_completions_url("https://api.example/v1/"),
            "https://api.example/v1/chat/completions",
        )

    def test_ollama_adapter_exposes_chat_route_without_catalogue_responsibilities(self):
        adapter = provider_adapters.get_adapter("ollama")
        self.assertEqual(
            adapter.chat_completions_url("http://127.0.0.1:11434/"),
            "http://127.0.0.1:11434/v1/chat/completions",
        )
        self.assertEqual(
            adapter.chat_completions_url("http://127.0.0.1:11434/v1/"),
            "http://127.0.0.1:11434/v1/chat/completions",
        )
        self.assertFalse(hasattr(adapter, "model_catalogue_url"))
        self.assertFalse(hasattr(adapter, "extract_model_ids"))
        self.assertNotIn("model_catalogue", adapter.capabilities.__dataclass_fields__)

    def test_openai_adapter_exposes_chat_completions_route_only(self):
        adapter = provider_adapters.get_adapter("openai_compatible")
        self.assertEqual(
            adapter.chat_completions_url("https://api.example/"),
            "https://api.example/v1/chat/completions",
        )
        self.assertEqual(
            adapter.chat_completions_url("https://api.example/v1/"),
            "https://api.example/v1/chat/completions",
        )
        self.assertFalse(hasattr(adapter, "model_catalogue_url"))
        self.assertFalse(hasattr(adapter, "extract_model_ids"))

    def test_generic_adapter_formats_image_content_without_mutating_original_messages(self):
        adapter = provider_adapters.get_adapter("openai_compatible")
        messages = [{"role": "user", "content": "Describe this."}]
        updated, count = adapter.append_images_to_message(
            messages, 0, [("image/png", PNG_BYTES)]
        )

        self.assertEqual(count, 1)
        self.assertEqual(messages[0]["content"], "Describe this.")
        parts = updated[0]["content"]
        self.assertEqual(parts[0], {"type": "text", "text": "Describe this."})
        self.assertEqual(parts[1]["type"], "image_url")
        self.assertEqual(parts[1]["image_url"]["url"].split(",", 1)[0],
                         "data:image/png;base64")
        self.assertEqual(
            base64.b64decode(parts[1]["image_url"]["url"].split(",", 1)[1]),
            PNG_BYTES,
        )

    def test_adapter_skips_formats_it_does_not_advertise(self):
        adapter = provider_adapters.get_adapter("openai_compatible")
        messages = [{"role": "user", "content": "Describe this."}]
        updated, count = adapter.append_images_to_message(
            messages, 0, [("image/svg+xml", b"<svg/>")]
        )
        self.assertEqual(count, 0)
        self.assertIs(updated, messages)

    def test_chat_request_response_and_stream_hooks_are_provider_scoped(self):
        adapter = provider_adapters.get_adapter("ollama")
        payload = {"model": "model-a", "messages": [{"role": "user", "content": "Hi"}]}
        self.assertEqual(adapter.prepare_chat_payload(payload), payload)
        self.assertEqual(adapter.normalise_chat_response({"choices": []}), {"choices": []})
        event = ["data: {\"choices\":[]}"]
        self.assertEqual(adapter.translate_stream_event(event), event)


    def test_ollama_openai_adapter_disables_thinking_by_default(self):
        adapter = provider_adapters.get_adapter("ollama")
        original = {
            "model": "qwen3.5:4b",
            "messages": [{"role": "user", "content": "Hello"}],
            "stream": False,
        }
        result = kb._apply_provider_thinking_default(original, adapter, True)
        self.assertEqual(result["reasoning_effort"], "none")
        self.assertNotIn("reasoning_effort", original)

    def test_ollama_openai_adapter_preserves_explicit_reasoning_effort(self):
        adapter = provider_adapters.get_adapter("ollama")
        payload = {
            "model": "qwen3.5:4b",
            "messages": [],
            "reasoning_effort": "high",
        }
        result = kb._apply_provider_thinking_default(payload, adapter, True)
        self.assertEqual(result["reasoning_effort"], "high")

    def test_native_ollama_adapter_disables_thinking_and_maps_explicit_effort(self):
        adapter = provider_adapters.get_adapter("ollama_native")
        payload = {"model": "qwen3.5:4b", "messages": []}
        result = kb._apply_provider_thinking_default(payload, adapter, True)
        self.assertIs(result["think"], False)

        no_thinking = kb._apply_provider_thinking_default(
            {**payload, "reasoning_effort": "none"}, adapter, True
        )
        self.assertIs(no_thinking["think"], False)

        with_thinking = kb._apply_provider_thinking_default(
            {**payload, "reasoning_effort": "high"}, adapter, True
        )
        self.assertIs(with_thinking["think"], True)

    def test_native_ollama_adapter_preserves_explicit_think_choice(self):
        adapter = provider_adapters.get_adapter("ollama_native")
        for value in (False, True):
            with self.subTest(value=value):
                result = kb._apply_provider_thinking_default(
                    {"model": "qwen3.5:4b", "messages": [], "think": value},
                    adapter,
                    True,
                )
                self.assertIs(result["think"], value)

    def test_thinking_default_is_opt_in_per_ollama_adapter_only(self):
        generic = provider_adapters.get_adapter("openai_compatible")
        payload = {"model": "provider-model", "messages": []}
        self.assertEqual(
            kb._apply_provider_thinking_default(payload, generic, True),
            payload,
        )
        ollama = provider_adapters.get_adapter("ollama")
        self.assertEqual(
            kb._apply_provider_thinking_default(payload, ollama, False),
            payload,
        )

    def test_streaming_sse_events_are_delegated_to_selected_adapter(self):
        class RewritingAdapter(provider_adapters.OpenAICompatibleAdapter):
            def __init__(self):
                self.seen_events = []

            def translate_stream_event(self, event_lines):
                self.seen_events.append(tuple(event_lines))
                return ["data: rewritten", ""]

        adapter = RewritingAdapter()

        async def run():
            async def handler(_request):
                return httpx.Response(
                    200,
                    headers={"content-type": "text/event-stream"},
                    content=b"data: original\n\n",
                )

            async with httpx.AsyncClient(
                transport=httpx.MockTransport(handler)
            ) as client:
                chunks = [
                    chunk
                    async for chunk in kb.stream_upstream_chat(
                        client,
                        "https://provider.example/v1/chat/completions",
                        {"model": "test", "messages": [], "stream": True},
                        adapter=adapter,
                    )
                ]
            return "".join(chunks)

        streamed = asyncio.run(run())
        self.assertEqual(streamed, "data: rewritten\n\n")
        self.assertEqual(adapter.seen_events, [("data: original", "")])


    def test_streaming_adapter_failure_returns_terminated_sse_error(self):
        class BrokenAdapter(provider_adapters.OpenAICompatibleAdapter):
            def translate_stream_event(self, _event_lines):
                raise ValueError("private provider response details")

        async def run():
            async def handler(_request):
                return httpx.Response(
                    200,
                    headers={"content-type": "text/event-stream"},
                    content=b"data: upstream\n\n",
                )

            async with httpx.AsyncClient(
                transport=httpx.MockTransport(handler)
            ) as client:
                return "".join([
                    chunk
                    async for chunk in kb.stream_upstream_chat(
                        client,
                        "https://provider.example/v1/chat/completions",
                        {"model": "test", "messages": [], "stream": True},
                        adapter=BrokenAdapter(),
                    )
                ])

        streamed = asyncio.run(run())
        self.assertIn("The upstream response could not be translated.", streamed)
        self.assertTrue(streamed.endswith("data: [DONE]\n\n"))
        self.assertNotIn("private provider response details", streamed)

    def test_multimodal_adapter_uses_active_chat_wire_protocol(self):
        native = provider_adapters.get_adapter("ollama_native")
        generic = provider_adapters.GENERIC_ADAPTER
        self.assertIs(kb._select_multimodal_adapter(native, True), native)
        self.assertIs(kb._select_multimodal_adapter(generic, True), generic)
        # Disabling chat translation switches its payload wire format to the
        # generic adapter; image enrichment must follow that same choice.
        self.assertIs(kb._select_multimodal_adapter(native, False), generic)

    def test_module_json_values_can_be_disabled_independently(self):
        values = {
            "chat_requests": False,
            "model_discovery": True,
            "multimodal": False,
        }
        with (
            patch.object(kb, "_provider_modules", values),
            patch.dict(os.environ, {}, clear=True),
        ):
            self.assertFalse(kb._provider_module_enabled("chat_requests"))
            self.assertTrue(kb._provider_module_enabled("model_discovery"))
            self.assertFalse(kb._provider_module_enabled("multimodal"))


    def test_provider_adapter_owns_auth_header_format_but_not_proxy_secret(self):
        class ApiKeyHeaderAdapter(provider_adapters.OpenAICompatibleAdapter):
            adapter_id = "api_key_header_test"

            def build_auth_headers(self, api_key):
                return {"x-api-key": api_key} if api_key else {}

        adapter = ApiKeyHeaderAdapter()
        request = SimpleNamespace(headers={
            "authorization": "Bearer client-upstream-token"
        })
        with (
            patch.object(kb, "ACTIVE_CHAT_ADAPTER", adapter),
            patch.object(kb, "UPSTREAM_API_KEY", "server-upstream-key"),
            patch.object(kb, "PROXY_API_KEY", ""),
        ):
            server_headers = kb._upstream_auth_headers(request, "chat")
        self.assertEqual(server_headers, {"x-api-key": "server-upstream-key"})

        with (
            patch.object(kb, "ACTIVE_CHAT_ADAPTER", adapter),
            patch.object(kb, "UPSTREAM_API_KEY", ""),
            patch.object(kb, "PROXY_API_KEY", "proxy-only-secret"),
        ):
            proxy_headers = kb._upstream_auth_headers(request, "chat")
        self.assertIsNone(proxy_headers)

        with (
            patch.object(kb, "ACTIVE_CHAT_ADAPTER", adapter),
            patch.object(kb, "UPSTREAM_API_KEY", ""),
            patch.object(kb, "PROXY_API_KEY", ""),
            patch.object(kb, "CHAT_COMPLETIONS_URL", "https://provider.example/chat"),
            patch.object(kb, "UPSTREAM_BASE_URL_EXPLICIT", False),
        ):
            client_headers = kb._upstream_auth_headers(request, "chat")
        self.assertEqual(
            client_headers, {"x-api-key": "client-upstream-token"}
        )

    def test_environment_toggle_overrides_json_module_value(self):
        with (
            patch.object(kb, "_provider_modules", {"multimodal": False}),
            patch.dict(
                os.environ,
                {"LANTERN_KB_PROVIDER_MULTIMODAL_ENABLED": "yes"},
            ),
        ):
            self.assertTrue(kb._provider_module_enabled("multimodal"))

    def test_invalid_module_toggle_fails_clearly(self):
        with (
            patch.object(kb, "_provider_modules", {"chat_requests": "sometimes"}),
            patch.dict(os.environ, {}, clear=True),
        ):
            with self.assertRaisesRegex(RuntimeError, "must be a boolean"):
                kb._provider_module_enabled("chat_requests")


if __name__ == "__main__":
    unittest.main()
