"""Offline contract tests for the embedding-provider boundary."""

import unittest
from unittest.mock import AsyncMock, patch

import numpy as np

import lantern_kb as kb


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


class FakeRequestsSession:
    def __init__(self, payload):
        self.payload = payload
        self.calls = []
        self._lantern_kb_closed = False

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return FakeResponse(self.payload)


class EmbeddingProviderContractTests(unittest.IsolatedAsyncioTestCase):
    def test_ollama_identity_preserves_legacy_sqlite_key(self):
        provider = kb.OllamaEmbeddingProvider()

        with patch.object(kb, "EMBED_MODEL", "nomic-embed-text"):
            self.assertEqual(provider.provider_id, "ollama")
            self.assertEqual(provider.model_id, "nomic-embed-text")
            self.assertEqual(provider.storage_identity, "nomic-embed-text")

    def test_document_embedding_uses_existing_ollama_wire_contract(self):
        provider = kb.OllamaEmbeddingProvider()
        session = FakeRequestsSession({"embedding": [1.0, 2.0, 3.0]})

        with (
            patch.object(kb, "get_http_session", return_value=session),
            patch.object(kb, "OLLAMA_URL", "http://ollama.test:11434"),
            patch.object(kb, "EMBED_MODEL", "nomic-embed-text"),
            patch.object(kb, "OLLAMA_CONNECT_TIMEOUT", 4.0),
            patch.object(kb, "DOCUMENT_EMBED_READ_TIMEOUT", 17.0),
            patch.object(kb, "EMBED_MAX_RETRIES", 1),
            patch.object(kb, "_shutdown_event") as shutdown,
        ):
            shutdown.is_set.return_value = False
            vector = provider.embed_document("document passage")

        self.assertTrue(np.array_equal(vector, np.asarray([1, 2, 3], dtype=np.float32)))
        self.assertEqual(len(session.calls), 1)
        url, kwargs = session.calls[0]
        self.assertEqual(url, "http://ollama.test:11434/api/embeddings")
        self.assertEqual(kwargs["json"], {
            "model": "nomic-embed-text",
            "prompt": "document passage",
        })
        self.assertEqual(kwargs["timeout"], (4.0, 17.0))

    async def test_query_embedding_uses_same_model_and_ollama_wire_contract(self):
        provider = kb.OllamaEmbeddingProvider()
        response = FakeResponse({"embedding": [0.25, 0.5, 0.75]})
        client = AsyncMock()
        client.post.return_value = response

        with (
            patch.object(kb, "OLLAMA_URL", "http://ollama.test:11434"),
            patch.object(kb, "EMBED_MODEL", "nomic-embed-text"),
            patch.object(kb, "EMBED_MAX_RETRIES", 1),
        ):
            vector = await provider.embed_query(
                "query passage", client, timeout=23.0
            )

        self.assertTrue(np.array_equal(
            vector, np.asarray([0.25, 0.5, 0.75], dtype=np.float32)
        ))
        client.post.assert_awaited_once_with(
            "http://ollama.test:11434/api/embeddings",
            json={"model": "nomic-embed-text", "prompt": "query passage"},
            timeout=23.0,
        )

    async def test_query_embedding_rejects_zero_and_non_finite_vectors(self):
        provider = kb.OllamaEmbeddingProvider()
        for payload in (
            {"embedding": [0.0, 0.0]},
            {"embedding": [1.0, float("nan")]},
        ):
            with self.subTest(payload=payload):
                client = AsyncMock()
                client.post.return_value = FakeResponse(payload)
                with (
                    patch.object(kb, "EMBED_MAX_RETRIES", 1),
                    self.assertRaises(ValueError),
                ):
                    await provider.embed_query("query", client)


if __name__ == "__main__":
    unittest.main()
