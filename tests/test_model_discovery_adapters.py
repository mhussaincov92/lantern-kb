"""Independent model-discovery adapter registry and request-routing tests."""

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import httpx

import lantern_kb as kb
import model_discovery_adapters
import provider_adapters


class ModelDiscoveryAdapterTests(unittest.TestCase):
    def test_registry_exposes_independent_ollama_and_openai_catalogue_adapters(self):
        self.assertEqual(
            model_discovery_adapters.available_adapters(),
            ("ollama", "ollama_native", "openai_compatible"),
        )
        self.assertEqual(
            model_discovery_adapters.get_adapter("OLLAMA_NATIVE").adapter_id,
            "ollama_native",
        )
        self.assertEqual(
            model_discovery_adapters.GENERIC_ADAPTER.adapter_id,
            "openai_compatible",
        )

    def test_ollama_catalogue_parser_deduplicates_and_excludes_embeddings(self):
        adapter = model_discovery_adapters.get_adapter("ollama_native")
        self.assertEqual(
            adapter.extract_model_ids({
                "models": [
                    {"name": "qwen3-vl:8b"},
                    {"name": "nomic-embed-text"},
                    {"name": "qwen3-vl:8b"},
                    {"model": "llama3.2"},
                    None,
                ]
            }),
            ["qwen3-vl:8b", "llama3.2"],
        )

    def test_openai_catalogue_adapter_normalises_v1_root(self):
        adapter = model_discovery_adapters.get_adapter("openai_compatible")
        self.assertEqual(
            adapter.model_catalogue_url("https://catalogue.example/v1/"),
            "https://catalogue.example/v1/models",
        )
        self.assertEqual(
            adapter.extract_model_ids({
                "data": [{"id": "chat-model"}, {"id": "chat-model"}]
            }),
            ["chat-model"],
        )

    def test_ollama_catalogue_adapter_strips_v1_from_native_api_root(self):
        adapter = model_discovery_adapters.get_adapter("ollama_native")
        self.assertEqual(
            adapter.model_catalogue_url("https://ollama.example/v1/"),
            "https://ollama.example/api/tags",
        )

    def test_independent_chat_and_model_discovery_adapters_use_separate_urls_and_keys(self):
        async def run():
            observed = []

            response_body = (
                b'{"object":"list","data":[{"id":"catalogue-model"}]}'
            )

            class AsyncResponseBody(httpx.AsyncByteStream):
                async def __aiter__(self):
                    yield response_body

                async def aclose(self):
                    return None

            async def handler(request):
                observed.append({
                    "url": str(request.url),
                    "authorization": request.headers.get("authorization"),
                })
                return httpx.Response(
                    200,
                    headers={
                        "content-type": "application/json",
                        "content-length": str(len(response_body)),
                        "content-encoding": "identity",
                    },
                    stream=AsyncResponseBody(),
                    request=request,
                )

            chat_adapter = provider_adapters.get_adapter("ollama_native")
            catalogue_adapter = model_discovery_adapters.get_adapter(
                "openai_compatible"
            )
            state = SimpleNamespace(
                ollama_client=None,
                models_cache=None,
                models_cache_lock=asyncio.Lock(),
            )
            request = SimpleNamespace(
                app=SimpleNamespace(state=state),
                headers={"authorization": "Bearer client-token"},
            )

            with (
                patch.object(kb, "ACTIVE_CHAT_ADAPTER", chat_adapter),
                patch.object(kb, "ACTIVE_MODEL_ADAPTER", catalogue_adapter),
                patch.object(kb, "MODEL_DISCOVERY_BASE_URL", "https://catalogue.example/v1"),
                patch.object(kb, "MODEL_DISCOVERY_BASE_URL_EXPLICIT", True),
                patch.object(kb, "UPSTREAM_BASE_URL", "http://chat.example:11434"),
                patch.object(kb, "UPSTREAM_BASE_URL_EXPLICIT", False),
                patch.object(kb, "MODEL_LIST_URL", ""),
                patch.object(kb, "MODEL_DISCOVERY_API_KEY", "catalogue-secret"),
                patch.object(kb, "UPSTREAM_API_KEY", "chat-secret"),
                patch.object(kb, "PROXY_API_KEY", ""),
                patch.object(kb, "MODEL_LIST_CACHE_TTL", 0.0),
            ):
                self.assertEqual(
                    chat_adapter.chat_completions_url("http://chat.example:11434"),
                    "http://chat.example:11434/api/chat",
                )
                self.assertEqual(
                    catalogue_adapter.model_catalogue_url(
                        "https://catalogue.example/v1"
                    ),
                    "https://catalogue.example/v1/models",
                )
                async with httpx.AsyncClient(
                    transport=httpx.MockTransport(handler)
                ) as client:
                    state.ollama_client = client
                    result = await kb.list_models(request)

            return result, observed

        result, observed = asyncio.run(run())
        self.assertEqual(
            [item["id"] for item in result["data"]],
            ["catalogue-model"],
        )
        self.assertEqual(observed, [{
            "url": "https://catalogue.example/v1/models",
            "authorization": "Bearer catalogue-secret",
        }])

    def test_model_discovery_key_falls_back_to_shared_upstream_key(self):
        request = SimpleNamespace(headers={})
        adapter = model_discovery_adapters.get_adapter("ollama_native")
        with (
            patch.object(kb, "ACTIVE_MODEL_ADAPTER", adapter),
            patch.object(kb, "MODEL_DISCOVERY_API_KEY", ""),
            patch.object(kb, "UPSTREAM_API_KEY", "legacy-shared-key"),
        ):
            self.assertEqual(
                kb._upstream_auth_headers(request, "models"),
                {"Authorization": "Bearer legacy-shared-key"},
            )

    def test_independent_model_discovery_server_key_prevents_client_catalogue_cache_scope(self):
        request = SimpleNamespace(
            headers={"authorization": "Bearer per-user-key"}
        )
        with (
            patch.object(kb, "MODEL_LIST_URL", ""),
            patch.object(kb, "MODEL_DISCOVERY_BASE_URL_EXPLICIT", True),
            patch.object(kb, "UPSTREAM_BASE_URL_EXPLICIT", False),
            patch.object(kb, "MODEL_DISCOVERY_API_KEY", "server-catalogue-key"),
            patch.object(kb, "UPSTREAM_API_KEY", ""),
            patch.object(kb, "PROXY_API_KEY", ""),
        ):
            self.assertFalse(kb._uses_client_scoped_model_list(request))

    def test_registration_rejects_duplicate_and_invalid_adapter_ids(self):
        class ExampleCatalogue(model_discovery_adapters.ModelDiscoveryAdapter):
            adapter_id = "example_catalogue"
            catalogue_path = "/models"

        extension = ExampleCatalogue()
        original = model_discovery_adapters._ADAPTERS.copy()
        try:
            model_discovery_adapters.register_adapter(extension)
            self.assertIs(
                model_discovery_adapters.get_adapter("example_catalogue"),
                extension,
            )
            with self.assertRaisesRegex(ValueError, "already registered"):
                model_discovery_adapters.register_adapter(extension)

            class InvalidCatalogue(ExampleCatalogue):
                adapter_id = "not a valid id"

            with self.assertRaisesRegex(ValueError, "letters, digits"):
                model_discovery_adapters.register_adapter(InvalidCatalogue())
        finally:
            model_discovery_adapters._ADAPTERS.clear()
            model_discovery_adapters._ADAPTERS.update(original)


if __name__ == "__main__":
    unittest.main()
