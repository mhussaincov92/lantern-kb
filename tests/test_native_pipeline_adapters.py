"""Tests for native chat and independent pipeline adapters."""

import asyncio
import base64
import hashlib
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
import numpy as np

import embedding_adapters
import model_discovery_adapters
import lantern_kb as kb
import provider_adapters


PNG_BYTES = b"\x89PNG\r\n\x1a\nfixture-image"
PNG_DATA_URI = "data:image/png;base64," + base64.b64encode(PNG_BYTES).decode("ascii")


class NativeOllamaChatAdapterTests(unittest.TestCase):
    def setUp(self):
        self.adapter = provider_adapters.get_adapter("ollama_native")

    def test_native_adapter_uses_native_chat_and_model_catalogue_routes(self):
        self.assertEqual(
            self.adapter.chat_completions_url("http://127.0.0.1:11434/"),
            "http://127.0.0.1:11434/api/chat",
        )
        self.assertEqual(
            self.adapter.model_catalogue_url("http://127.0.0.1:11434/"),
            "http://127.0.0.1:11434/api/tags",
        )
        self.assertEqual(
            self.adapter.chat_completions_url("http://127.0.0.1:11434/v1/"),
            "http://127.0.0.1:11434/api/chat",
        )
        self.assertEqual(
            self.adapter.extract_model_ids({
                "models": [
                    {"name": "qwen3-vl:8b"},
                    {"name": "nomic-embed-text"},
                    {"name": "qwen3-vl:8b"},
                ]
            }),
            ["qwen3-vl:8b"],
        )
        self.assertEqual(
            self.adapter.capabilities.chat_protocol,
            "ollama-native-chat",
        )

    def test_native_request_maps_openai_messages_options_tools_and_data_images(self):
        payload = {
            "model": "vision-model",
            "messages": [
                {"role": "developer", "content": "Follow the policy."},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "Describe this."},
                        {"type": "image_url", "image_url": {"url": PNG_DATA_URI}},
                    ],
                },
            ],
            "temperature": 0.25,
            "top_p": 0.8,
            "max_completion_tokens": 90,
            "response_format": {"type": "json"},
            "tools": [{
                "type": "function",
                "function": {
                    "name": "lookup",
                    "description": "Look something up",
                    "parameters": {"type": "object", "properties": {}},
                },
            }],
            "stream": False,
        }

        native = self.adapter.prepare_chat_payload(payload)

        self.assertEqual(native["model"], "vision-model")
        self.assertEqual(native["messages"][0], {
            "role": "system",
            "content": "Follow the policy.",
        })
        self.assertEqual(native["messages"][1]["role"], "user")
        self.assertEqual(native["messages"][1]["content"], "Describe this.")
        self.assertEqual(
            native["messages"][1]["images"],
            [base64.b64encode(PNG_BYTES).decode("ascii")],
        )
        self.assertEqual(
            native["options"],
            {"temperature": 0.25, "top_p": 0.8, "num_predict": 90},
        )
        self.assertEqual(native["format"], "json")
        self.assertEqual(native["tools"], payload["tools"])
        self.assertFalse(native["stream"])
        self.assertNotIn("max_completion_tokens", native)
        self.assertNotIn("response_format", native)

    def test_native_chat_rejects_non_boolean_stream_and_non_object_options(self):
        for payload_updates in (
            {"stream": "false"},
            {"stream": 0},
            {"options": []},
            {"options": ""},
        ):
            with self.subTest(payload_updates=payload_updates):
                with self.assertRaises(ValueError):
                    self.adapter.prepare_chat_payload({
                        "model": "model-a",
                        "messages": [{"role": "user", "content": "Hello"}],
                        **payload_updates,
                    })

    def test_native_request_maps_json_schema_and_preserves_native_options(self):
        native = self.adapter.prepare_chat_payload({
            "model": "model-a",
            "messages": [{"role": "user", "content": "Return JSON."}],
            "options": {"num_ctx": 8192},
            "max_tokens": 32,
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "schema": {
                        "type": "object",
                        "properties": {"answer": {"type": "string"}},
                    }
                },
            },
        })
        self.assertEqual(native["options"], {"num_ctx": 8192, "num_predict": 32})
        self.assertEqual(native["format"]["type"], "object")

    def test_native_adapter_rejects_remote_or_unsupported_image_urls(self):
        for url in (
            "https://example.test/image.png",
            "data:image/webp;base64," + base64.b64encode(PNG_BYTES).decode("ascii"),
            "data:image/png,not-base64",
        ):
            with self.subTest(url=url):
                with self.assertRaises(ValueError):
                    self.adapter.prepare_chat_payload({
                        "model": "vision-model",
                        "messages": [{
                            "role": "user",
                            "content": [{
                                "type": "image_url",
                                "image_url": {"url": url},
                            }],
                        }],
                    })

    def test_native_retrieved_image_uses_ollama_images_array_not_openai_content_parts(self):
        messages = [{"role": "user", "content": "Describe the stored image."}]
        updated, count = self.adapter.append_images_to_message(
            messages, 0, [("image/png", PNG_BYTES)]
        )
        self.assertEqual(count, 1)
        self.assertEqual(messages[0]["content"], "Describe the stored image.")
        self.assertNotIn("images", messages[0])
        self.assertEqual(
            updated[0]["images"],
            [base64.b64encode(PNG_BYTES).decode("ascii")],
        )
        self.assertNotIn("image_url", updated[0])


    def test_native_adapter_maps_openai_tool_call_ids_to_native_tool_names(self):
        native = self.adapter.prepare_chat_payload({
            "model": "model-a",
            "messages": [
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{
                        "id": "call_weather_1",
                        "type": "function",
                        "function": {
                            "name": "get_weather",
                            "arguments": "{\"city\":\"Coventry\"}",
                        },
                    }],
                },
                {
                    "role": "tool",
                    "tool_call_id": "call_weather_1",
                    "content": "Rain expected.",
                },
            ],
        })
        self.assertEqual(native["messages"][0]["tool_calls"][0], {
            "function": {
                "name": "get_weather",
                "arguments": {"city": "Coventry"},
            }
        })
        self.assertEqual(native["messages"][1]["tool_name"], "get_weather")
        self.assertNotIn("tool_call_id", native["messages"][1])

    def test_native_adapter_rejects_or_suppresses_unsupported_tool_choice_explicitly(self):
        base = {
            "model": "model-a",
            "messages": [{"role": "user", "content": "Hello"}],
            "tools": [{"type": "function", "function": {"name": "lookup"}}],
        }
        with self.assertRaisesRegex(ValueError, "forced OpenAI tool_choice"):
            self.adapter.prepare_chat_payload({
                **base,
                "tool_choice": {
                    "type": "function",
                    "function": {"name": "lookup"},
                },
            })
        native = self.adapter.prepare_chat_payload({
            **base,
            "tool_choice": "none",
        })
        self.assertNotIn("tools", native)

    def test_native_adapter_reuses_stable_tool_call_id_across_stream_events(self):
        state = self.adapter.create_stream_state({"model": "model-a"})
        first = self.adapter.translate_stream_line(
            json.dumps({
                "message": {
                    "tool_calls": [{
                        "function": {
                            "name": "lookup",
                            "arguments": {"city": "Coventry"},
                        }
                    }]
                },
                "done": False,
            }),
            state,
        )
        second = self.adapter.translate_stream_line(
            json.dumps({
                "message": {
                    "tool_calls": [{
                        "function": {
                            "name": "lookup",
                            "arguments": {"city": "Coventry", "units": "metric"},
                        }
                    }]
                },
                "done": False,
            }),
            state,
        )
        first_chunk = json.loads(first[0][6:])
        second_chunk = json.loads(second[0][6:])
        first_id = first_chunk["choices"][0]["delta"]["tool_calls"][0]["id"]
        second_id = second_chunk["choices"][0]["delta"]["tool_calls"][0]["id"]
        self.assertEqual(first_id, second_id)

    def test_native_adapter_rejects_malformed_existing_images_array(self):
        with self.assertRaisesRegex(ValueError, "images must be base64 strings"):
            self.adapter.prepare_chat_payload({
                "model": "model-a",
                "messages": [{
                    "role": "user",
                    "content": "Describe this.",
                    "images": "not-a-list",
                }],
            })

    def test_native_non_stream_response_is_normalised_to_openai_chat_completion(self):
        result = self.adapter.normalise_chat_response({
            "model": "model-a",
            "message": {
                "role": "assistant",
                "content": "",
                "tool_calls": [{
                    "function": {
                        "name": "lookup",
                        "arguments": {"city": "Coventry"},
                    }
                }],
            },
            "done": True,
            "done_reason": "stop",
            "prompt_eval_count": 12,
            "eval_count": 4,
        })
        choice = result["choices"][0]
        self.assertEqual(result["object"], "chat.completion")
        self.assertEqual(result["model"], "model-a")
        self.assertEqual(choice["finish_reason"], "tool_calls")
        tool_call = choice["message"]["tool_calls"][0]
        self.assertEqual(tool_call["type"], "function")
        self.assertEqual(tool_call["function"]["name"], "lookup")
        self.assertEqual(
            json.loads(tool_call["function"]["arguments"]),
            {"city": "Coventry"},
        )
        self.assertEqual(result["usage"], {
            "prompt_tokens": 12,
            "completion_tokens": 4,
            "total_tokens": 16,
        })

    def test_native_ndjson_stream_is_translated_to_openai_sse(self):
        state = self.adapter.create_stream_state({
            "model": "model-a",
            "stream_options": {"include_usage": True},
        })
        first = self.adapter.translate_stream_line(
            json.dumps({
                "model": "model-a",
                "message": {"role": "assistant", "content": "Hello"},
                "done": False,
            }),
            state,
        )
        final = self.adapter.translate_stream_line(
            json.dumps({
                "model": "model-a",
                "message": {"role": "assistant", "content": ""},
                "done": True,
                "done_reason": "stop",
                "prompt_eval_count": 3,
                "eval_count": 1,
            }),
            state,
        )
        output = "\n".join(first + final)
        self.assertIn('"object":"chat.completion.chunk"', output)
        self.assertIn('"role":"assistant"', output)
        self.assertIn('"content":"Hello"', output)
        self.assertIn('"finish_reason":"stop"', output)
        self.assertIn('"total_tokens":4', output)
        self.assertIn("data: [DONE]", output)
        self.assertEqual(self.adapter.finish_stream(state), [])

    def test_native_adapter_is_used_by_generic_streaming_host(self):
        async def run():
            stream_body = (
                json.dumps({
                    "model": "model-a",
                    "message": {"role": "assistant", "content": "Native"},
                    "done": False,
                })
                + "\n"
                + json.dumps({
                    "model": "model-a",
                    "message": {"role": "assistant", "content": ""},
                    "done": True,
                    "done_reason": "stop",
                })
                + "\n"
            ).encode("utf-8")

            async def handler(_request):
                return httpx.Response(
                    200,
                    headers={"content-type": "application/x-ndjson"},
                    content=stream_body,
                )

            async with httpx.AsyncClient(
                transport=httpx.MockTransport(handler)
            ) as client:
                chunks = [
                    chunk
                    async for chunk in kb.stream_upstream_chat(
                        client,
                        "http://ollama.test/api/chat",
                        {"model": "model-a", "messages": [], "stream": True},
                        adapter=self.adapter,
                    )
                ]
            return "".join(chunks)

        output = asyncio.run(run())
        self.assertIn('"content":"Native"', output)
        self.assertIn("data: [DONE]", output)


class EmbeddingAdapterTests(unittest.TestCase):
    def test_embedding_registry_has_independent_native_legacy_and_compatible_options(self):
        self.assertEqual(
            embedding_adapters.available_adapters(),
            ("ollama_legacy", "ollama_native", "openai_compatible"),
        )


    def test_embedding_adapter_registration_supports_extension_modules(self):
        class ExampleEmbedding(embedding_adapters.EmbeddingAdapter):
            adapter_id = "example_embedding"
            embedding_path = "/embeddings"

            def build_payload(self, model, text):
                return {"model": model, "input": text}

            def extract_embedding(self, payload):
                return payload["vector"]

        extension = ExampleEmbedding()
        original = embedding_adapters._ADAPTERS.copy()
        try:
            embedding_adapters.register_adapter(extension)
            self.assertIn(
                "example_embedding", embedding_adapters.available_adapters()
            )
            self.assertIs(
                embedding_adapters.get_adapter("example_embedding"), extension
            )
            with self.assertRaisesRegex(ValueError, "already registered"):
                embedding_adapters.register_adapter(extension)
            with self.assertRaisesRegex(ValueError, "must use letters"):
                class BadEmbedding(ExampleEmbedding):
                    adapter_id = "bad adapter"
                embedding_adapters.register_adapter(BadEmbedding())
        finally:
            embedding_adapters._ADAPTERS.clear()
            embedding_adapters._ADAPTERS.update(original)

    def test_native_ollama_embedding_uses_api_embed_and_embeddings_response(self):
        adapter = embedding_adapters.get_adapter("ollama_native")
        self.assertEqual(
            adapter.embedding_url("http://127.0.0.1:11434/"),
            "http://127.0.0.1:11434/api/embed",
        )
        self.assertEqual(
            adapter.build_payload("embed-model", "Some text"),
            {"model": "embed-model", "input": "Some text"},
        )
        self.assertEqual(
            adapter.extract_embedding({"embeddings": [[1.0, 0.0, 0.0]]}),
            [1.0, 0.0, 0.0],
        )

    def test_native_embedding_url_strips_openai_v1_prefix_for_native_route(self):
        adapter = embedding_adapters.get_adapter("ollama_native")
        self.assertEqual(
            adapter.embedding_url("https://ollama.example/v1/"),
            "https://ollama.example/api/embed",
        )

    def test_legacy_ollama_embedding_retains_old_endpoint_and_payload(self):
        adapter = embedding_adapters.get_adapter("ollama_legacy")
        self.assertEqual(
            adapter.embedding_url("http://localhost:11434"),
            "http://localhost:11434/api/embeddings",
        )
        self.assertEqual(
            adapter.build_payload("embed-model", "Some text"),
            {"model": "embed-model", "prompt": "Some text"},
        )
        self.assertEqual(
            adapter.extract_embedding({"embedding": [0.5, 0.5]}),
            [0.5, 0.5],
        )

    def test_openai_embedding_adapter_uses_v1_embeddings(self):
        adapter = embedding_adapters.get_adapter("openai_compatible")
        self.assertEqual(
            adapter.embedding_url("https://embeddings.example/v1/"),
            "https://embeddings.example/v1/embeddings",
        )
        self.assertEqual(
            adapter.build_payload("embed-model", "Some text"),
            {"model": "embed-model", "input": "Some text"},
        )
        self.assertEqual(
            adapter.extract_embedding({
                "data": [
                    {"index": 1, "embedding": [0.0, 1.0]},
                    {"index": 0, "embedding": [1.0, 0.0]},
                ]
            }),
            [1.0, 0.0],
        )

    def test_sync_embedding_pipeline_uses_selected_native_adapter_and_separate_key(self):
        body = json.dumps({"embeddings": [[1.0, 2.0, 3.0]]}).encode("utf-8")

        class FakeResponse:
            headers = {
                "Content-Length": str(len(body)),
                "Content-Encoding": "identity",
            }

            def iter_content(self, chunk_size=65536):
                yield body

            def raise_for_status(self):
                return None

            def close(self):
                return None

        class FakeSession:
            _lantern_kb_closed = False

            def __init__(self):
                self.url = None
                self.kwargs = None

            def post(self, url, **kwargs):
                self.url = url
                self.kwargs = kwargs
                return FakeResponse()

            def close(self):
                return None

        session = FakeSession()
        with (
            patch.object(kb, "get_http_session", return_value=session),
            patch.object(kb, "EMBEDDINGS_ENABLED", True),
            patch.object(kb, "EMBEDDING_INDEXING_ENABLED", True),
            patch.object(
                kb, "EMBEDDING_ADAPTER",
                embedding_adapters.get_adapter("ollama_native"),
            ),
            patch.object(kb, "EMBEDDING_BASE_URL", "http://embed.test"),
            patch.object(kb, "EMBEDDING_API_KEY", "embedding-secret"),
            patch.object(kb, "EMBED_MODEL", "embed-model"),
            patch.object(kb, "_shutdown_event", threading.Event()),
        ):
            vector = kb.embed_text("Some text")

        self.assertTrue(np.array_equal(vector, np.asarray([1.0, 2.0, 3.0])))
        self.assertEqual(session.url, "http://embed.test/api/embed")
        self.assertEqual(
            session.kwargs["json"],
            {"model": "embed-model", "input": "Some text"},
        )
        self.assertEqual(
            session.kwargs["headers"]["Authorization"],
            "Bearer embedding-secret",
        )

    def test_embedding_vector_parser_rejects_boolean_and_string_values(self):
        adapter = embedding_adapters.get_adapter("ollama_native")
        for vector in ([True, 0.0], ["1.0", 0.0]):
            with self.subTest(vector=vector):
                with self.assertRaisesRegex(ValueError, "JSON numbers"):
                    kb._embedding_vector_from_payload(
                        {"embeddings": [vector]}, adapter
                    )

    def test_async_embedding_pipeline_uses_openai_adapter_and_v1_base_url(self):
        async def run():
            response_body = json.dumps({
                "data": [{"index": 0, "embedding": [0.0, 3.0, 4.0]}]
            }).encode("utf-8")

            class AsyncResponseBody(httpx.AsyncByteStream):
                async def __aiter__(self):
                    yield response_body

                async def aclose(self):
                    return None

            async def handler(request):
                self.assertEqual(request.url.path, "/v1/embeddings")
                self.assertEqual(
                    json.loads(request.content),
                    {"model": "remote-embed", "input": "Query text"},
                )
                return httpx.Response(
                    200,
                    headers={
                        "Content-Length": str(len(response_body)),
                        "Content-Encoding": "identity",
                    },
                    stream=AsyncResponseBody(),
                )

            with (
                patch.object(kb, "EMBEDDINGS_ENABLED", True),
                patch.object(kb, "EMBEDDING_QUERY_ENABLED", True),
                patch.object(
                    kb, "EMBEDDING_ADAPTER",
                    embedding_adapters.get_adapter("openai_compatible"),
                ),
                patch.object(kb, "EMBEDDING_BASE_URL", "https://embed.test/v1"),
                patch.object(kb, "EMBEDDING_API_KEY", "remote-embedding-key"),
                patch.object(kb, "EMBED_MODEL", "remote-embed"),
            ):
                async with httpx.AsyncClient(
                    transport=httpx.MockTransport(handler)
                ) as client:
                    vector = await kb.embed_text_async("Query text", client, timeout=2)
            return vector

        vector = asyncio.run(run())
        self.assertTrue(np.array_equal(vector, np.asarray([0.0, 3.0, 4.0])))

    def test_embedding_master_and_subpipeline_switches_are_independent(self):
        with (
            patch.object(kb, "_embedding_settings", {
                "enabled": True,
                "indexing_enabled": False,
                "query_enabled": True,
            }),
            patch.dict("os.environ", {}, clear=True),
        ):
            self.assertTrue(kb._embedding_module_enabled(
                "enabled", "LANTERN_KB_EMBEDDINGS_ENABLED"
            ))
            self.assertFalse(kb._embedding_module_enabled(
                "indexing_enabled", "LANTERN_KB_EMBEDDING_INDEXING_ENABLED"
            ))
            self.assertTrue(kb._embedding_module_enabled(
                "query_enabled", "LANTERN_KB_EMBEDDING_QUERY_ENABLED"
            ))

    def test_embedding_environment_switch_overrides_json(self):
        with (
            patch.object(kb, "_embedding_settings", {"query_enabled": False}),
            patch.dict(
                "os.environ",
                {"LANTERN_KB_EMBEDDING_QUERY_ENABLED": "true"},
            ),
        ):
            self.assertTrue(kb._embedding_module_enabled(
                "query_enabled", "LANTERN_KB_EMBEDDING_QUERY_ENABLED"
            ))

    def test_query_embedding_disabled_skips_network_embedding_and_keeps_chat_usable(self):
        async def run():
            with (
                patch.object(kb, "RETRIEVAL_ENABLED", True),
                patch.object(kb, "EMBEDDING_QUERY_ENABLED", False),
                patch.object(kb, "HYBRID_RETRIEVAL_ENABLED", False),
                patch.object(
                    kb, "embed_text_async",
                    side_effect=AssertionError("disabled query pipeline was called"),
                ),
            ):
                return await kb.retrieve_async(
                    "A question requiring knowledge", httpx.AsyncClient()
                )

        self.assertEqual(asyncio.run(run()), ("", None))

    def test_retrieval_can_be_disabled_without_touching_embedding_pipeline(self):
        async def run():
            with (
                patch.object(kb, "RETRIEVAL_ENABLED", False),
                patch.object(
                    kb, "embed_text_async",
                    side_effect=AssertionError("disabled retrieval must not embed"),
                ),
            ):
                return await kb.retrieve_async(
                    "A question requiring knowledge", httpx.AsyncClient()
                )

        self.assertEqual(asyncio.run(run()), ("", None))


class EmbeddingDisabledIngestionTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.original_database = kb.DATABASE_FILE
        self.original_doc_dir = kb.DOCS_DIR
        self.original_doc_dirs = kb.DOCS_DIRS
        kb.DATABASE_FILE = self.root / "knowledge.sqlite3"
        kb.DOCS_DIR = self.root / "docs"
        kb.DOCS_DIRS = (kb.DOCS_DIR.resolve(),)
        kb._cache_state = kb.CacheRuntimeState()
        kb.initialise_database()
        kb.DOCS_DIR.mkdir()

    def tearDown(self):
        kb.DATABASE_FILE = self.original_database
        kb.DOCS_DIR = self.original_doc_dir
        kb.DOCS_DIRS = self.original_doc_dirs
        self.temporary.cleanup()


    def test_health_reports_selected_pipeline_adapters(self):
        chat_adapter = provider_adapters.get_adapter("ollama_native")
        discovery_adapter = model_discovery_adapters.get_adapter("openai_compatible")
        with (
            patch.object(kb, "ACTIVE_CHAT_ADAPTER", chat_adapter),
            patch.object(kb, "ACTIVE_MODEL_ADAPTER", discovery_adapter),
            patch.object(kb, "PROVIDER_MODEL_DISCOVERY_ENABLED", True),
            patch.object(kb, "MODEL_DISCOVERY_ADAPTER_ID", "openai_compatible"),
        ):
            payload = kb.health()

        self.assertEqual(payload["chat_adapter"], "ollama_native")
        self.assertTrue(payload["model_discovery_enabled"])
        self.assertEqual(payload["model_discovery_adapter"], "openai_compatible")
        self.assertEqual(
            payload["configured_model_discovery_adapter"], "openai_compatible"
        )

    def test_health_distinguishes_configured_chat_adapter_from_active_fallback(self):
        configured = provider_adapters.get_adapter("ollama_native")
        active = provider_adapters.get_adapter("openai_compatible")
        discovery = model_discovery_adapters.get_adapter("ollama_native")
        with (
            patch.object(kb, "PROVIDER_ADAPTER", configured),
            patch.object(kb, "PROVIDER_ADAPTER_ID", "ollama_native"),
            patch.object(kb, "ACTIVE_CHAT_ADAPTER", active),
            patch.object(kb, "PROVIDER_CHAT_REQUESTS_ENABLED", False),
            patch.object(kb, "ACTIVE_MODEL_ADAPTER", discovery),
            patch.object(kb, "MODEL_DISCOVERY_ADAPTER_ID", "ollama_native"),
            patch.object(kb, "PROVIDER_MODEL_DISCOVERY_ENABLED", True),
        ):
            payload = kb.health()
            capabilities = kb.service_capabilities()

        self.assertEqual(payload["chat_adapter"], "openai_compatible")
        self.assertEqual(payload["configured_chat_adapter"], "ollama_native")
        self.assertEqual(payload["active_chat_adapter"], "openai_compatible")
        self.assertFalse(payload["chat_requests_enabled"])
        self.assertEqual(payload["configured_chat_protocol"], "ollama-native-chat")
        self.assertEqual(
            payload["active_chat_protocol"], "openai-chat-completions"
        )

        provider_capabilities = capabilities["provider_adapters"]
        self.assertEqual(
            provider_capabilities["configured_adapter"], "ollama_native"
        )
        self.assertEqual(
            provider_capabilities["active"]["chat_requests"],
            "openai_compatible",
        )
        self.assertEqual(
            provider_capabilities["chat_protocol"], "openai-chat-completions"
        )
        self.assertEqual(
            provider_capabilities["configured_chat_protocol"],
            "ollama-native-chat",
        )
        self.assertFalse(
            capabilities["pipelines"]["chat"]["requests_enabled"]
        )
        self.assertEqual(
            capabilities["pipelines"]["chat"]["configured_adapter"],
            "ollama_native",
        )
        self.assertEqual(
            capabilities["pipelines"]["chat"]["adapter"], "openai_compatible"
        )

    def test_health_and_capabilities_report_same_effective_embedding_identity(self):
        adapter = embedding_adapters.get_adapter("openai_compatible")
        with (
            patch.object(kb, "EMBEDDING_ADAPTER", adapter),
            patch.object(kb, "EMBEDDING_ADAPTER_ID", "openai_compatible"),
            patch.object(kb, "EMBEDDING_BASE_URL", "https://embeddings.example/v1"),
            patch.object(kb, "EMBED_MODEL", "test-embedding-model"),
        ):
            health = kb.health()
            capabilities = kb.service_capabilities()

        self.assertEqual(
            health["configured_embedding_identity"],
            capabilities["pipelines"]["embeddings"]["identity"],
        )
        self.assertEqual(
            capabilities["pipelines"]["embeddings"]["active_adapter"],
            "openai_compatible",
        )

    def test_health_reports_ready_when_retrieval_is_intentionally_disabled(self):
        with (
            patch.object(kb, "RETRIEVAL_ENABLED", False),
            patch.object(kb, "EMBEDDING_QUERY_ENABLED", False),
            patch.object(kb, "HYBRID_RETRIEVAL_ENABLED", False),
        ):
            payload = kb.health()

        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["readiness"], "ready")
        self.assertFalse(payload["retrieval_enabled"])
        self.assertFalse(payload["embedding_query_enabled"])

    def test_import_stores_documents_without_creating_embeddings_when_indexing_disabled(self):
        (kb.DOCS_DIR / "note.txt").write_text(
            "This document remains stored when vector indexing is disabled.",
            encoding="utf-8",
        )
        with (
            patch.object(kb, "EMBEDDING_INDEXING_ENABLED", False),
            patch.object(kb, "EMBEDDINGS_ENABLED", True),
            patch.object(
                kb, "embed_text",
                side_effect=AssertionError("disabled indexing must not embed"),
            ),
        ):
            result = kb.import_documents()

        self.assertEqual(result["new_documents"], 1)
        self.assertEqual(result["documents_in_database"], 1)
        self.assertEqual(result["searchable_chunks"], 0)
        self.assertEqual(result["indexing_failures"], 0)
        with kb.database() as db:
            row = db.execute(
                "SELECT extracted_text FROM documents"
            ).fetchone()
            chunk_count = db.execute(
                "SELECT COUNT(*) FROM chunks"
            ).fetchone()[0]
        self.assertIn("vector indexing is disabled", row["extracted_text"])
        self.assertEqual(chunk_count, 0)


if __name__ == "__main__":
    unittest.main()
