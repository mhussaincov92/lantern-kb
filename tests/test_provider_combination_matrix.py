"""Pairwise integration matrix for independent pipeline adapters."""

from __future__ import annotations

import asyncio
import itertools
import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import httpx

import adapter_validation
import embedding_adapters
import lantern_kb as kb
import model_discovery_adapters
import provider_adapters
import reranking_adapters


MATRIX_CASES = (
    ("case-01", "ollama", "ollama", "ollama_legacy", False),
    ("case-02", "ollama", "ollama_native", "ollama_native", False),
    ("case-03", "ollama", "openai_compatible", "openai_compatible", True),
    ("case-04", "ollama_native", "ollama", "ollama_native", True),
    ("case-05", "ollama_native", "ollama_native", "openai_compatible", True),
    ("case-06", "ollama_native", "openai_compatible", "ollama_legacy", False),
    ("case-07", "openai_compatible", "ollama", "openai_compatible", False),
    ("case-08", "openai_compatible", "ollama_native", "ollama_legacy", True),
    ("case-09", "openai_compatible", "openai_compatible", "ollama_native", False),
)

_DIMENSIONS = (
    ("chat", 1, ("ollama", "ollama_native", "openai_compatible")),
    ("model_discovery", 2, ("ollama", "ollama_native", "openai_compatible")),
    ("embeddings", 3, ("ollama_legacy", "ollama_native", "openai_compatible")),
    ("reranking", 4, (False, True)),
)


def _candidate(document_id: int) -> dict:
    return {
        "document_id": document_id,
        "chunk_number": 0,
        "start_offset": 0,
        "end_offset": 16,
        "cosine_score": 0.8,
        "text": f"matrix passage {document_id}",
    }


def _selected_cases() -> tuple[tuple, ...]:
    selected_id = os.getenv("LANTERN_KB_PROVIDER_MATRIX_CASE", "").strip()
    if not selected_id:
        return MATRIX_CASES
    selected = tuple(row for row in MATRIX_CASES if row[0] == selected_id)
    if not selected:
        raise RuntimeError("Unknown LANTERN_KB_PROVIDER_MATRIX_CASE: " + selected_id)
    return selected


class ProviderCombinationMatrixTests(unittest.TestCase):
    def test_matrix_has_pairwise_coverage_for_every_pipeline_pair(self):
        for (left_name, left_index, left_values), (
            right_name, right_index, right_values
        ) in itertools.combinations(_DIMENSIONS, 2):
            with self.subTest(left=left_name, right=right_name):
                observed = {
                    (row[left_index], row[right_index])
                    for row in MATRIX_CASES
                }
                expected = set(itertools.product(left_values, right_values))
                self.assertEqual(observed, expected)

    def test_nine_cases_are_unique_and_cover_all_reranking_states(self):
        case_ids = [row[0] for row in MATRIX_CASES]
        self.assertEqual(len(case_ids), 9)
        self.assertEqual(len(set(case_ids)), len(case_ids))
        self.assertEqual({row[4] for row in MATRIX_CASES}, {False, True})

    def test_selected_provider_combinations_translate_each_pipeline(self):
        for case_id, chat_id, discovery_id, embedding_id, reranking_enabled in _selected_cases():
            with self.subTest(case=case_id):
                chat = provider_adapters.get_adapter(chat_id)
                discovery = model_discovery_adapters.get_adapter(discovery_id)
                embedding = embedding_adapters.get_adapter(embedding_id)

                expected_chat_path = (
                    "/api/chat"
                    if chat_id == "ollama_native"
                    else "/v1/chat/completions"
                )
                self.assertTrue(
                    chat.chat_completions_url("https://chat.example").endswith(
                        expected_chat_path
                    )
                )

                public_request = {
                    "model": "matrix-chat-model",
                    "messages": [{"role": "user", "content": "matrix request"}],
                    "stream": False,
                }
                translated_request = adapter_validation.validate_chat_request_payload(
                    chat.prepare_chat_payload(public_request)
                )
                self.assertEqual(translated_request["model"], "matrix-chat-model")
                self.assertFalse(translated_request["stream"])

                if chat_id == "ollama_native":
                    provider_response = {
                        "model": "matrix-chat-model",
                        "message": {
                            "role": "assistant",
                            "content": "matrix response",
                        },
                        "done": True,
                    }
                else:
                    provider_response = {
                        "id": "chatcmpl-matrix",
                        "object": "chat.completion",
                        "choices": [{
                            "index": 0,
                            "message": {
                                "role": "assistant",
                                "content": "matrix response",
                            },
                            "finish_reason": "stop",
                        }],
                    }
                normalised_response = adapter_validation.validate_chat_response_payload(
                    chat.normalise_chat_response(provider_response)
                )
                self.assertEqual(
                    normalised_response["choices"][0]["message"]["content"],
                    "matrix response",
                )

                if chat.stream_format == "ndjson":
                    stream_state = adapter_validation.validate_stream_state(
                        chat.create_stream_state({"model": "matrix-chat-model"})
                    )
                    translated_lines = adapter_validation.validate_stream_lines(
                        chat.translate_stream_line(
                            json.dumps({
                                "message": {
                                    "role": "assistant",
                                    "content": "streamed",
                                },
                                "done": False,
                            }),
                            stream_state,
                        ),
                        "matrix NDJSON translation",
                    )
                    final_lines = adapter_validation.validate_stream_lines(
                        chat.finish_stream(stream_state),
                        "matrix stream finalisation",
                    )
                    self.assertTrue(
                        any(line.startswith("data: ") for line in translated_lines)
                    )
                    self.assertTrue(final_lines)
                else:
                    translated_lines = adapter_validation.validate_stream_lines(
                        chat.translate_stream_event(['data: {"choices":[]}', ""]),
                        "matrix SSE translation",
                    )
                    self.assertEqual(translated_lines, ['data: {"choices":[]}', ""])

                expected_discovery_path = (
                    "/api/tags"
                    if discovery_id in {"ollama", "ollama_native"}
                    else "/v1/models"
                )
                self.assertTrue(
                    discovery.model_catalogue_url(
                        "https://catalogue.example"
                    ).endswith(expected_discovery_path)
                )
                if discovery_id in {"ollama", "ollama_native"}:
                    catalogue_payload = {
                        "models": [
                            {"name": "matrix-chat-model"},
                            {"name": "nomic-embed-text"},
                        ]
                    }
                else:
                    catalogue_payload = {
                        "data": [
                            {"id": "matrix-chat-model"},
                            {"id": "text-embedding-matrix"},
                        ]
                    }
                discovered = adapter_validation.validate_model_ids(
                    discovery.extract_model_ids(catalogue_payload)
                )
                self.assertEqual(discovered, ["matrix-chat-model"])

                expected_embedding_path = {
                    "ollama_legacy": "/api/embeddings",
                    "ollama_native": "/api/embed",
                    "openai_compatible": "/v1/embeddings",
                }[embedding_id]
                self.assertTrue(
                    embedding.embedding_url("https://embedding.example").endswith(
                        expected_embedding_path
                    )
                )
                embedding_payload = adapter_validation.require_json_object(
                    embedding.build_payload(
                        "matrix-embedding-model", "matrix embedding input"
                    ),
                    "matrix embedding request",
                )
                self.assertEqual(
                    embedding_payload["model"], "matrix-embedding-model"
                )
                provider_embedding_response = {
                    "ollama_legacy": {"embedding": [0.0, 1.0, 2.0]},
                    "ollama_native": {"embeddings": [[0.0, 1.0, 2.0]]},
                    "openai_compatible": {
                        "data": [{"index": 0, "embedding": [0.0, 1.0, 2.0]}]
                    },
                }[embedding_id]
                self.assertEqual(
                    embedding.extract_embedding(provider_embedding_response),
                    [0.0, 1.0, 2.0],
                )

                reranker = reranking_adapters.get_adapter("reciprocal_rank_fusion")
                with (
                    patch.object(kb, "RERANKING_ENABLED", reranking_enabled),
                    patch.object(kb, "ACTIVE_RERANKING_ADAPTER", reranker),
                    patch.object(kb, "HYBRID_FUSED_CANDIDATE_K", 5),
                    patch.object(kb, "HYBRID_RRF_CONSTANT", 60),
                ):
                    ranked, ranking_name = kb._rerank_candidate_sets(
                        "matrix query", [_candidate(1)], [_candidate(2)]
                    )
                self.assertEqual(len(ranked), 2 if reranking_enabled else 1)
                self.assertEqual(
                    ranking_name,
                    "Hybrid RRF"
                    if reranking_enabled
                    else "Semantic-only (reranking disabled)",
                )

    def test_authentication_keys_are_separate_across_chat_discovery_and_embeddings(self):
        request = SimpleNamespace(
            headers={"authorization": "Bearer client-supplied-token"}
        )
        chat = provider_adapters.get_adapter("ollama_native")
        discovery = model_discovery_adapters.get_adapter("openai_compatible")
        embedding = embedding_adapters.get_adapter("ollama_native")
        with (
            patch.object(kb, "ACTIVE_CHAT_ADAPTER", chat),
            patch.object(kb, "ACTIVE_MODEL_ADAPTER", discovery),
            patch.object(kb, "UPSTREAM_API_KEY", "chat-server-secret"),
            patch.object(kb, "MODEL_DISCOVERY_API_KEY", "catalogue-server-secret"),
            patch.object(kb, "EMBEDDING_API_KEY", "embedding-server-secret"),
            patch.object(kb, "EMBEDDING_ADAPTER", embedding),
            patch.object(kb, "PROXY_API_KEY", "proxy-only-secret"),
            patch.object(kb, "CHAT_COMPLETIONS_URL", "https://chat.example/api/chat"),
            patch.object(kb, "MODEL_DISCOVERY_BASE_URL_EXPLICIT", True),
            patch.object(kb, "MODEL_LIST_URL", ""),
        ):
            chat_headers = kb._upstream_auth_headers(request, "chat")
            discovery_headers = kb._upstream_auth_headers(request, "models")
            embedding_headers = embedding.build_auth_headers(kb.EMBEDDING_API_KEY)

        self.assertEqual(chat_headers, {"Authorization": "Bearer chat-server-secret"})
        self.assertEqual(
            discovery_headers,
            {"Authorization": "Bearer catalogue-server-secret"},
        )
        self.assertEqual(
            embedding_headers,
            {"Authorization": "Bearer embedding-server-secret"},
        )
        combined = json.dumps([chat_headers, discovery_headers, embedding_headers])
        self.assertNotIn("proxy-only-secret", combined)
        self.assertNotIn("client-supplied-token", combined)

    def test_disabled_chat_and_discovery_use_their_own_generic_fallbacks(self):
        chat = provider_adapters.get_adapter("ollama_native")
        discovery = model_discovery_adapters.get_adapter("ollama_native")
        self.assertIs(kb._select_chat_adapter(chat, True), chat)
        self.assertIs(
            kb._select_chat_adapter(chat, False), provider_adapters.GENERIC_ADAPTER
        )
        self.assertIs(kb._select_model_discovery_adapter(discovery, True), discovery)
        self.assertIs(
            kb._select_model_discovery_adapter(discovery, False),
            model_discovery_adapters.GENERIC_ADAPTER,
        )
        self.assertIs(
            kb._select_multimodal_adapter(chat, False),
            provider_adapters.GENERIC_ADAPTER,
        )

    def test_model_discovery_failure_uses_last_successful_catalogue(self):
        async def run():
            def handler(request):
                return httpx.Response(200, json={"unexpected": []}, request=request)

            state = SimpleNamespace(
                models_cache=(0.0, ("last-known-good-model",)),
                models_cache_lock=asyncio.Lock(),
                ollama_client=httpx.AsyncClient(
                    transport=httpx.MockTransport(handler)
                ),
            )
            request = SimpleNamespace(app=SimpleNamespace(state=state), headers={})
            try:
                with (
                    patch.object(
                        kb,
                        "ACTIVE_MODEL_ADAPTER",
                        model_discovery_adapters.get_adapter("openai_compatible"),
                    ),
                    patch.object(kb, "MODEL_LIST_URL", ""),
                    patch.object(
                        kb, "MODEL_DISCOVERY_BASE_URL", "https://catalogue.example/v1"
                    ),
                    patch.object(kb, "MODEL_DISCOVERY_BASE_URL_EXPLICIT", True),
                    patch.object(kb, "MODEL_LIST_CACHE_TTL", 0.0),
                    patch.object(kb, "MODEL_DISCOVERY_API_KEY", ""),
                    patch.object(kb, "UPSTREAM_API_KEY", ""),
                    patch.object(kb, "PROXY_API_KEY", ""),
                ):
                    return await kb.list_models(request)
            finally:
                await state.ollama_client.aclose()

        result = asyncio.run(run())
        self.assertEqual(
            [item["id"] for item in result["data"]],
            ["last-known-good-model"],
        )


if __name__ == "__main__":
    unittest.main()
