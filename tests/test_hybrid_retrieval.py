"""End-to-end local tests for the optional hybrid retrieval request path."""

from __future__ import annotations

import asyncio
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import numpy as np

import lantern_kb as kb
import retrieval_index
from retrieval_fusion import reciprocal_rank_fusion


class HybridRetrievalPathTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory(prefix="lantern-hybrid-path-")
        self.previous = {
            "database": kb.DATABASE_FILE,
            "model": kb.EMBED_MODEL,
            "cache": kb._cache_state,
            "shutdown": kb._shutdown_event.is_set(),
            "enabled": kb.HYBRID_RETRIEVAL_ENABLED,
            "semantic_k": kb.HYBRID_SEMANTIC_CANDIDATE_K,
            "lexical_k": kb.HYBRID_LEXICAL_CANDIDATE_K,
            "fused_k": kb.HYBRID_FUSED_CANDIDATE_K,
            "rrf": kb.HYBRID_RRF_CONSTANT,
            "max_chars": kb.HYBRID_LEXICAL_MAX_QUERY_CHARS,
            "max_tokens": kb.HYBRID_LEXICAL_MAX_TOKENS,
        }
        kb.DATABASE_FILE = Path(self.temp_dir.name) / "hybrid.sqlite3"
        kb.EMBED_MODEL = "lantern-hybrid-path-test"
        kb._cache_state = kb.CacheRuntimeState()
        kb._shutdown_event.clear()
        kb.HYBRID_RETRIEVAL_ENABLED = True
        kb.HYBRID_SEMANTIC_CANDIDATE_K = 10
        kb.HYBRID_LEXICAL_CANDIDATE_K = 10
        kb.HYBRID_FUSED_CANDIDATE_K = 20
        kb.HYBRID_RRF_CONSTANT = 60
        kb.HYBRID_LEXICAL_MAX_QUERY_CHARS = 512
        kb.HYBRID_LEXICAL_MAX_TOKENS = 32

        kb.initialise_database()
        self._add_passage(
            "semantic-neighbour.txt",
            "An unrelated reference about a local knowledge proxy and SQLite.",
            (1.0, 0.0, 0.0, 0.0),
        )
        self._add_passage(
            "firmware-target.txt",
            "The exact firmware image filename is qcvss8380_pa.mbn.",
            (-1.0, 0.0, 0.0, 0.0),
        )
        self._add_passage(
            "other-reference.txt",
            "A third synthetic reference discusses ordinary technical documentation.",
            (0.0, 1.0, 0.0, 0.0),
        )

        self.generation = kb.rebuild_and_publish_cache(kb.EMBED_MODEL)
        self.index_result = retrieval_index.ensure_index(
            kb.database,
            kb.EMBED_MODEL,
            batch_size=1,
        )
        if self.index_result.get("status") != "ready":
            raise RuntimeError("Test FTS index did not become ready.")

    def tearDown(self):
        kb.DATABASE_FILE = self.previous["database"]
        kb.EMBED_MODEL = self.previous["model"]
        kb._cache_state = self.previous["cache"]
        kb.HYBRID_RETRIEVAL_ENABLED = self.previous["enabled"]
        kb.HYBRID_SEMANTIC_CANDIDATE_K = self.previous["semantic_k"]
        kb.HYBRID_LEXICAL_CANDIDATE_K = self.previous["lexical_k"]
        kb.HYBRID_FUSED_CANDIDATE_K = self.previous["fused_k"]
        kb.HYBRID_RRF_CONSTANT = self.previous["rrf"]
        kb.HYBRID_LEXICAL_MAX_QUERY_CHARS = self.previous["max_chars"]
        kb.HYBRID_LEXICAL_MAX_TOKENS = self.previous["max_tokens"]
        if self.previous["shutdown"]:
            kb._shutdown_event.set()
        else:
            kb._shutdown_event.clear()
        self.temp_dir.cleanup()

    def _add_passage(self, filename, text, vector):
        with kb.database() as db:
            cursor = db.execute(
                """
                INSERT INTO documents(content_hash, filename, extracted_text)
                VALUES (?, ?, ?)
                """,
                (f"hash-{filename}", filename, text),
            )
            document_id = int(cursor.lastrowid)
            chunks = kb.split_into_chunks(text)
            for chunk_number, (start, end, _chunk_text) in enumerate(chunks, start=1):
                db.execute(
                    """
                    INSERT INTO chunks(
                        document_id, chunk_number, start_offset, end_offset,
                        embedding, embedding_model
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        document_id,
                        chunk_number,
                        start,
                        end,
                        np.asarray(vector, dtype="<f4").tobytes(),
                        kb.EMBED_MODEL,
                    ),
                )

    def test_async_retrieve_fuses_low_similarity_exact_identifier(self):
        query = "Find the firmware filename qcvss8380_pa.mbn."
        vector = np.asarray((1.0, 0.0, 0.0, 0.0), dtype=np.float32)

        async def invoke():
            async with httpx.AsyncClient() as client:
                return await kb.retrieve_async(
                    query,
                    client,
                    top_k=5,
                    min_score=0.42,
                )

        with patch.object(kb, "embed_text_async", new=AsyncMock(return_value=vector)):
            context, generation = asyncio.run(invoke())

        self.assertEqual(generation, self.generation.generation)
        self.assertIn("[Source: firmware-target.txt, section 1]", context)
        self.assertIn("qcvss8380_pa.mbn", context)
        self.assertNotIn("firmware-target.txt", context.split("---")[0])

    def test_sync_retrieve_uses_hybrid_path_when_enabled(self):
        query = "Find the firmware filename qcvss8380_pa.mbn."
        vector = np.asarray((1.0, 0.0, 0.0, 0.0), dtype=np.float32)
        with patch.object(kb, "embed_text", return_value=vector):
            context, generation = kb.retrieve(query, top_k=5, min_score=0.42)

        self.assertEqual(generation, self.generation.generation)
        self.assertIn("qcvss8380_pa.mbn", context)
        self.assertIn("firmware-target.txt", context)

    def test_ocr_confusable_identifier_retrieval_warns_without_correcting_source(self):
        self._add_passage(
            "rotated-register.pdf",
            "The scanned asset register lists identifier VP-10 with value 0.84 bar.",
            (0.0, 0.0, 1.0, 0.0),
        )
        rebuilt = retrieval_index.ensure_index(kb.database, kb.EMBED_MODEL)
        self.assertEqual(rebuilt["status"], "ready")

        result = retrieval_index.search_lexical_candidates(
            kb.database,
            kb.EMBED_MODEL,
            "Find asset VP-1O.",
            limit=5,
        )
        self.assertEqual(result["status"], "ready")
        fallback = next(
            candidate for candidate in result["candidates"]
            if candidate["ocr_confusable_match"]
        )
        context, generation = kb._format_ranked_candidates(
            [fallback],
            top_k=1,
            generation=None,
            ranking_name="test",
        )
        self.assertIsNone(generation)
        self.assertIn("Possible OCR-confusable identifier match", context)
        self.assertIn("VP-1O", context)
        self.assertIn("vp-10", context)
        self.assertIn("Verify the original source image", context)
        self.assertIn("VP-10", context)

        with kb.database() as db:
            stored = db.execute(
                "SELECT extracted_text FROM documents WHERE filename = ?",
                ("rotated-register.pdf",),
            ).fetchone()["extracted_text"]
        self.assertNotIn("VP-1O", stored)
        self.assertIn("VP-10", stored)

    def test_fts_failure_falls_back_to_original_semantic_search(self):
        query_vector = np.asarray((1.0, 0.0, 0.0, 0.0), dtype=np.float32)
        degraded = {
            "status": "degraded",
            "candidates": [],
            "error_category": "test_unavailable",
        }
        with patch.object(
            kb,
            "_search_cache",
            return_value=("existing semantic context", self.generation.generation),
        ) as semantic_search:
            context, generation = kb._search_hybrid_cache(
                "some technical query",
                query_vector,
                self.generation,
                top_k=5,
                min_score=0.42,
                lexical_result=degraded,
            )
        self.assertEqual(context, "existing semantic context")
        self.assertEqual(generation, self.generation.generation)
        semantic_search.assert_called_once()

    def test_embedding_failure_uses_healthy_lexical_index(self):
        query = "Find the firmware filename qcvss8380_pa.mbn."

        async def invoke():
            async with httpx.AsyncClient() as client:
                return await kb.retrieve_async(query, client, top_k=5)

        with patch.object(
            kb,
            "embed_text_async",
            new=AsyncMock(side_effect=RuntimeError("synthetic embedding outage")),
        ):
            context, generation = asyncio.run(invoke())

        self.assertIsNone(generation)
        self.assertIn("firmware-target.txt", context)
        self.assertIn("qcvss8380_pa.mbn", context)

    def test_chat_time_database_connection_is_read_only(self):
        with kb.read_only_database() as db:
            with self.assertRaises(sqlite3.OperationalError):
                db.execute(
                    """
                    INSERT INTO documents(content_hash, filename, extracted_text)
                    VALUES ('must-not-write', 'must-not-write.txt', 'not allowed')
                    """
                )
        with kb.database() as db:
            count = db.execute(
                "SELECT COUNT(*) FROM documents WHERE content_hash = 'must-not-write'"
            ).fetchone()[0]
        self.assertEqual(count, 0)

    def test_hybrid_flag_off_keeps_existing_semantic_path(self):
        kb.HYBRID_RETRIEVAL_ENABLED = False
        query = "A normal question about the knowledge store."
        vector = np.asarray((1.0, 0.0, 0.0, 0.0), dtype=np.float32)

        with (
            patch.object(kb, "embed_text", return_value=vector),
            patch.object(
                kb,
                "_search_cache",
                return_value=("semantic-only context", self.generation.generation),
            ) as semantic_search,
            patch.object(kb, "_safe_lexical_candidates") as lexical_search,
        ):
            context, generation = kb.retrieve(query, top_k=5)

        self.assertEqual(context, "semantic-only context")
        self.assertEqual(generation, self.generation.generation)
        semantic_search.assert_called_once()
        lexical_search.assert_not_called()


    def test_health_reports_index_state_without_revealing_database_path(self):
        payload = kb.health()

        self.assertTrue(payload["hybrid_retrieval_enabled"])
        self.assertEqual(payload["hybrid_retrieval_index_status"], "ready")
        self.assertEqual(payload["hybrid_retrieval_indexed_rows"], 3)
        self.assertEqual(payload["hybrid_retrieval_expected_rows"], 3)
        self.assertIsNone(payload["hybrid_retrieval_index_error"])
        self.assertNotIn(str(kb.DATABASE_FILE.resolve()), repr(payload))

    def test_lexical_candidates_remain_eligible_below_semantic_threshold(self):
        lexical = kb._safe_lexical_candidates(
            "Find the firmware filename qcvss8380_pa.mbn."
        )
        semantic = kb._rank_semantic_candidates(
            np.asarray((1.0, 0.0, 0.0, 0.0), dtype=np.float32),
            self.generation,
            limit=10,
            min_score=0.42,
        )
        fused = reciprocal_rank_fusion(
            semantic,
            lexical["candidates"],
            rrf_constant=60,
            limit=20,
        )
        identities = {item["passage_key"] for item in fused}
        with kb.database() as db:
            target = db.execute(
                "SELECT id FROM documents WHERE filename = ?",
                ("firmware-target.txt",),
            ).fetchone()
            chunk = db.execute(
                "SELECT start_offset, end_offset FROM chunks WHERE document_id = ?",
                (int(target["id"]),),
            ).fetchone()
        target_key = (
            int(target["id"]),
            1,
            int(chunk["start_offset"]),
            int(chunk["end_offset"]),
        )
        self.assertIn(target_key, identities)


if __name__ == "__main__":
    unittest.main()
