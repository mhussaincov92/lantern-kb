"""Offline tests proving both embedding paths use one injected provider."""

import asyncio
import tempfile
import unittest
from pathlib import Path

import numpy as np

import lantern_kb as kb


class FakeEmbeddingProvider:
    provider_id = "test-provider"
    model_id = "deterministic-test-model"
    storage_identity = "test-provider:deterministic-test-model:v1"

    def __init__(self):
        self.document_calls = []
        self.query_calls = []
        self.vector = np.asarray([1.0, 0.0, 0.0], dtype=np.float32)

    def embed_document(self, text, timeout=None):
        self.document_calls.append((text, timeout))
        return self.vector.copy()

    async def embed_query(self, text, client, timeout=kb.QUERY_EMBED_TIMEOUT):
        self.query_calls.append((text, client, timeout))
        return self.vector.copy()


class EmbeddingProviderInjectionTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.docs_dir = self.root / "docs"
        self.docs_dir.mkdir()
        self.original_database_file = kb.DATABASE_FILE
        self.original_docs_dir = kb.DOCS_DIR
        self.original_provider = kb.get_embedding_provider()
        kb.DATABASE_FILE = self.root / "knowledge.sqlite3"
        kb.DOCS_DIR = self.docs_dir
        kb._cache_state = kb.CacheRuntimeState()
        kb._shutdown_event.clear()
        kb.initialise_database()
        self.provider = FakeEmbeddingProvider()
        kb.configure_embedding_provider(self.provider)

    def tearDown(self):
        kb.configure_embedding_provider(self.original_provider)
        kb.DATABASE_FILE = self.original_database_file
        kb.DOCS_DIR = self.original_docs_dir
        kb._shutdown_event.clear()
        self.temp_dir.cleanup()

    def test_configured_provider_is_shared_by_ingestion_and_async_retrieval(self):
        expected = (
            "The injected embedding provider must index and retrieve this passage "
            "using the same selected vector space."
        )
        (self.docs_dir / "provider-test.txt").write_text(expected, encoding="utf-8")

        imported = kb.import_documents()
        self.assertEqual(imported["new_documents"], 1)
        self.assertEqual(imported["searchable_chunks"], 1)
        self.assertEqual(len(self.provider.document_calls), 1)
        self.assertEqual(self.provider.document_calls[0][0], expected)

        with kb.database() as db:
            row = db.execute("SELECT embedding_model FROM chunks").fetchone()
        self.assertEqual(row["embedding_model"], self.provider.storage_identity)

        generation = kb.rebuild_and_publish_cache()
        self.assertEqual(generation.embedding_model, self.provider.storage_identity)
        self.assertEqual(generation.row_count, 1)

        health = kb.health()
        self.assertEqual(health["embedding_provider"], self.provider.provider_id)
        self.assertEqual(health["configured_embed_model"], self.provider.model_id)
        self.assertEqual(
            health["embedding_storage_identity"], self.provider.storage_identity
        )
        self.assertEqual(health["cached_rows"], 1)

        query_client = object()
        context, used_generation = asyncio.run(
            kb.retrieve_async(
                "find the injected provider passage",
                client=query_client,
                top_k=1,
                min_score=0.1,
            )
        )
        self.assertIn(expected, context)
        self.assertEqual(used_generation, generation.generation)
        self.assertEqual(len(self.provider.query_calls), 1)
        self.assertEqual(
            self.provider.query_calls[0][0],
            "find the injected provider passage",
        )
        self.assertIs(self.provider.query_calls[0][1], query_client)

    def test_cache_for_another_provider_identity_is_not_used(self):
        other_identity = "different-provider:another-model:v1"
        with kb.database() as db:
            cursor = db.execute(
                "INSERT INTO documents (content_hash, filename, extracted_text) "
                "VALUES ('identity-test', 'identity.txt', 'Identity isolation test.')"
            )
            document_id = int(cursor.lastrowid)
            db.execute(
                "INSERT INTO chunks "
                "(document_id, chunk_number, start_offset, end_offset, embedding, embedding_model) "
                "VALUES (?, 1, 0, 24, ?, ?)",
                (
                    document_id,
                    np.asarray([1.0, 0.0, 0.0], dtype="<f4").tobytes(),
                    other_identity,
                ),
            )

        kb.rebuild_and_publish_cache(other_identity)
        context, used_generation = asyncio.run(
            kb.retrieve_async("identity isolation", client=object())
        )
        self.assertEqual(context, "")
        self.assertIsNone(used_generation)
        self.assertEqual(self.provider.query_calls, [])

    def test_provider_configuration_rejects_incomplete_contract(self):
        class IncompleteProvider:
            provider_id = "incomplete"
            model_id = "model"
            storage_identity = "space"

            def embed_document(self, text, timeout=None):
                return np.asarray([1.0, 0.0, 0.0], dtype=np.float32)

        previous = kb.get_embedding_provider()
        with self.assertRaisesRegex(TypeError, "embed_query"):
            kb.configure_embedding_provider(IncompleteProvider())
        self.assertIs(kb.get_embedding_provider(), previous)


if __name__ == "__main__":
    unittest.main()
