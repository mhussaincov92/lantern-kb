"""Offline migration and restart tests for the derived FTS5 index."""

import sqlite3
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path

import retrieval_index as ri
import lantern_kb as kb


class RetrievalIndexTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory(prefix="lantern-fts-tests-")
        self.database_path = Path(self.temp_dir.name) / "knowledge.sqlite3"
        with self.connection() as db:
            db.executescript(
                """
                CREATE TABLE documents (
                    id INTEGER PRIMARY KEY,
                    content_hash TEXT NOT NULL UNIQUE,
                    filename TEXT NOT NULL,
                    extracted_text TEXT NOT NULL
                );
                CREATE TABLE chunks (
                    id INTEGER PRIMARY KEY,
                    document_id INTEGER NOT NULL,
                    chunk_number INTEGER NOT NULL,
                    start_offset INTEGER NOT NULL,
                    end_offset INTEGER NOT NULL,
                    chunk_context TEXT NOT NULL DEFAULT '',
                    chunk_layout_version INTEGER NOT NULL DEFAULT 1,
                    embedding BLOB NOT NULL,
                    embedding_model TEXT NOT NULL,
                    UNIQUE(document_id, chunk_number, embedding_model)
                );
                """
            )
            ri.initialise_schema(db)

    def tearDown(self):
        self.temp_dir.cleanup()

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.database_path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout = 10000")
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    def add_document(self, filename, content, models=("model-a",)):
        with self.connection() as db:
            cursor = db.execute(
                "INSERT INTO documents(content_hash, filename, extracted_text) VALUES (?, ?, ?)",
                (filename + "-hash", filename, content),
            )
            document_id = int(cursor.lastrowid)
            for model in models:
                db.execute(
                    """
                    INSERT INTO chunks(
                        document_id, chunk_number, start_offset, end_offset,
                        embedding, embedding_model
                    ) VALUES (?, 1, 0, ?, ?, ?)
                    """,
                    (document_id, len(content), b"fake-vector", model),
                )
        return document_id

    def require_fts5(self):
        with self.connection() as db:
            if not ri._fts5_available(db):
                self.skipTest("The active SQLite runtime was built without FTS5.")

    def test_backfill_uses_sqlite_text_and_only_active_embedding_model(self):
        self.require_fts5()
        document_id = self.add_document(
            "device.txt",
            "Qualcomm WCN785x device identifier 17cb:1107.",
            models=("model-a", "model-b"),
        )
        second_id = self.add_document(
            "firmware.txt",
            "Diagnostic firmware qcvss8380_pa.mbn.",
            models=("model-a",),
        )

        result = ri.ensure_index(self.connection, "model-a", batch_size=1)

        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["indexed_rows"], 2)
        with self.connection() as db:
            fts_rows = db.execute(
                f"SELECT rowid, chunk_text, document_id FROM {ri.FTS_TABLE} ORDER BY rowid"
            ).fetchall()
            total_chunks = db.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
            documents = db.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
        self.assertEqual([int(row["rowid"]) for row in fts_rows], [1, 3])
        self.assertEqual([int(row["document_id"]) for row in fts_rows], [document_id, second_id])
        self.assertEqual(total_chunks, 3)
        self.assertEqual(documents, 2)
        self.assertIn("17cb:1107", fts_rows[0]["chunk_text"])
        self.assertIn("qcvss8380_pa.mbn", fts_rows[1]["chunk_text"])

    def test_backfill_is_idempotent_when_index_is_ready(self):
        self.require_fts5()
        self.add_document("one.txt", "One durable synthetic passage.")
        first = ri.ensure_index(self.connection, "model-a")
        second = ri.ensure_index(self.connection, "model-a")

        self.assertEqual(first["status"], "ready")
        self.assertEqual(second["status"], "ready")
        self.assertTrue(second["already_ready"])
        with self.connection() as db:
            self.assertEqual(db.execute(f"SELECT COUNT(*) FROM {ri.FTS_TABLE}").fetchone()[0], 1)

    def test_interrupted_bounded_backfill_resumes_without_duplicate_rows(self):
        self.require_fts5()
        for index in range(3):
            self.add_document(f"note-{index}.txt", f"Synthetic passage number {index}.")

        first = ri.ensure_index(
            self.connection,
            "model-a",
            batch_size=1,
            max_batches=1,
        )
        self.assertEqual(first["status"], "building")
        self.assertEqual(first["indexed_rows"], 1)

        resumed = ri.ensure_index(
            self.connection,
            "model-a",
            batch_size=1,
        )
        self.assertEqual(resumed["status"], "ready")
        self.assertTrue(resumed["resumed"])
        self.assertEqual(resumed["indexed_rows"], 3)
        with self.connection() as db:
            self.assertEqual(db.execute(f"SELECT COUNT(*) FROM {ri.FTS_TABLE}").fetchone()[0], 3)

    def test_model_switch_rebuilds_only_derived_index(self):
        self.require_fts5()
        document_id = self.add_document(
            "multi-model.txt",
            "This passage has multiple model-specific embeddings.",
            models=("model-a", "model-b"),
        )

        first = ri.ensure_index(self.connection, "model-a")
        second = ri.ensure_index(self.connection, "model-b")

        self.assertEqual(first["status"], "ready")
        self.assertEqual(second["status"], "ready")
        self.assertEqual(second["indexed_rows"], 1)
        with self.connection() as db:
            row = db.execute(
                f"SELECT rowid, document_id, chunk_text FROM {ri.FTS_TABLE}"
            ).fetchone()
            chunk_count = db.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        self.assertEqual(int(row["rowid"]), 2)
        self.assertEqual(int(row["document_id"]), document_id)
        self.assertEqual(chunk_count, 2)
        self.assertIn("multiple model-specific", row["chunk_text"])

    def test_mark_dirty_can_be_committed_or_rolled_back_with_chunk_mutation(self):
        self.require_fts5()
        self.add_document("one.txt", "Original chunk text.")
        built = ri.ensure_index(self.connection, "model-a")
        self.assertEqual(built["status"], "ready")

        with self.assertRaisesRegex(RuntimeError, "rollback marker"):
            with self.connection() as db:
                db.execute("BEGIN IMMEDIATE")
                self.assertTrue(ri.mark_dirty(db, "model-a"))
                db.execute(
                    "UPDATE chunks SET end_offset = end_offset - 1 WHERE embedding_model = ?",
                    ("model-a",),
                )
                raise RuntimeError("rollback marker")
        self.assertEqual(ri.get_status(self.connection)["status"], "ready")

        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            self.assertTrue(ri.mark_dirty(db, "model-a"))
            db.execute(
                "UPDATE chunks SET end_offset = end_offset - 1 WHERE embedding_model = ?",
                ("model-a",),
            )
        self.assertEqual(ri.get_status(self.connection)["status"], "dirty")

        rebuilt = ri.ensure_index(self.connection, "model-a")
        self.assertEqual(rebuilt["status"], "ready")
        self.assertEqual(rebuilt["indexed_rows"], 1)
        with self.connection() as db:
            row = db.execute(f"SELECT chunk_text FROM {ri.FTS_TABLE}").fetchone()
        self.assertEqual(row["chunk_text"], "Original chunk text")

    def test_dirtying_a_different_model_does_not_invalidate_active_index(self):
        self.require_fts5()
        self.add_document(
            "one.txt",
            "The active model is still searchable.",
            models=("model-a", "model-b"),
        )
        self.assertEqual(ri.ensure_index(self.connection, "model-a")["status"], "ready")
        with self.connection() as db:
            self.assertFalse(ri.mark_dirty(db, "model-b"))
        self.assertEqual(ri.get_status(self.connection)["status"], "ready")

    def test_fts5_unavailable_is_reported_without_mutating_knowledge(self):
        self.add_document("one.txt", "Existing knowledge must remain intact.")
        original_counts = self._authoritative_counts()
        real_probe = ri._fts5_available
        ri._fts5_available = lambda _db: False
        try:
            result = ri.ensure_index(self.connection, "model-a")
        finally:
            ri._fts5_available = real_probe

        self.assertEqual(result["status"], "unsupported")
        self.assertEqual(result["error_category"], "fts5_unavailable")
        self.assertEqual(self._authoritative_counts(), original_counts)

    def test_bad_offsets_degrade_index_without_losing_authoritative_rows(self):
        document_id = self.add_document("one.txt", "A short passage.")
        with self.connection() as db:
            db.execute(
                "UPDATE chunks SET end_offset = 1000 WHERE document_id = ?",
                (document_id,),
            )
        original_counts = self._authoritative_counts()

        result = ri.ensure_index(self.connection, "model-a")

        self.assertEqual(result["status"], "degraded")
        self.assertEqual(result["error_category"], "RuntimeError")
        self.assertEqual(self._authoritative_counts(), original_counts)
        self.assertEqual(ri.get_status(self.connection)["status"], "degraded")


    def test_lanternkb_initialises_state_and_chunk_upsert_marks_index_dirty(self):
        self.require_fts5()
        original_database = kb.DATABASE_FILE
        try:
            kb.DATABASE_FILE = self.database_path
            kb.initialise_database()
            with kb.database() as db:
                cursor = db.execute(
                    "INSERT INTO documents(content_hash, filename, extracted_text) VALUES (?, ?, ?)",
                    ("proxy-integration-hash", "proxy-integration.txt", "A fresh source passage."),
                )
                document_id = int(cursor.lastrowid)

            built = ri.ensure_index(kb.database, "model-a")
            self.assertEqual(built["status"], "ready")
            with kb.database() as db:
                kb._flush_chunk_batch(
                    db,
                    [(
                        document_id,
                        1,
                        0,
                        len("A fresh source passage."),
                        b"fake-vector",
                        "model-a",
                    )],
                )
            self.assertEqual(ri.get_status(kb.database)["status"], "dirty")
        finally:
            kb.DATABASE_FILE = original_database



    def test_punctuation_aware_tokenizer_preserves_technical_identifiers(self):
        self.require_fts5()
        identifiers = (
            "X1P42100",
            "qcvss8380_pa.mbn",
            "17cb:1107",
            "qcom_q6v5_pas",
            "/v1/chat/completions",
            "com.localchat.app",
        )
        for index, identifier in enumerate(identifiers):
            self.add_document(
                f"identifier-{index}.txt",
                f"Synthetic technical reference {identifier}.",
            )

        result = ri.ensure_index(self.connection, "model-a")
        self.assertEqual(result["status"], "ready")

        with self.connection() as db:
            for identifier in identifiers:
                match_count = db.execute(
                    f"SELECT COUNT(*) FROM {ri.FTS_TABLE} WHERE {ri.FTS_TABLE} MATCH ?",
                    (f'"{identifier}"',),
                ).fetchone()[0]
                self.assertEqual(
                    match_count,
                    1,
                    f"Tokenizer did not preserve exact identifier {identifier!r}",
                )

    def test_tokenizer_version_upgrade_rebuilds_only_the_derived_index(self):
        self.require_fts5()
        document_id = self.add_document(
            "firmware.txt",
            "Diagnostic firmware qcvss8380_pa.mbn is retained in this record.",
        )
        with self.connection() as db:
            chunk = db.execute(
                "SELECT id, start_offset, end_offset FROM chunks WHERE embedding_model = ?",
                ("model-a",),
            ).fetchone()
            # Simulate the earlier v1 virtual table that used default unicode61
            # token boundaries, plus its matching ready-state metadata.
            db.execute(
                """
                CREATE VIRTUAL TABLE chunks_fts USING fts5(
                    chunk_text,
                    document_id UNINDEXED,
                    chunk_number UNINDEXED,
                    start_offset UNINDEXED,
                    end_offset UNINDEXED,
                    tokenize = 'unicode61 remove_diacritics 2'
                )
                """
            )
            db.execute(
                """
                INSERT INTO chunks_fts(
                    rowid, chunk_text, document_id, chunk_number,
                    start_offset, end_offset
                ) VALUES (?, ?, ?, 1, ?, ?)
                """,
                (
                    int(chunk["id"]),
                    "Diagnostic firmware qcvss8380_pa.mbn is retained in this record.",
                    document_id,
                    int(chunk["start_offset"]),
                    int(chunk["end_offset"]),
                ),
            )
            db.execute(
                """
                INSERT INTO retrieval_index_state(
                    singleton_id, index_version, embedding_model, status,
                    last_chunk_id, indexed_rows, expected_rows,
                    started_at, ready_at, updated_at, error_category
                ) VALUES (1, 1, 'model-a', 'ready', ?, 1, 1, ?, ?, ?, NULL)
                """,
                (int(chunk["id"]), "old-start", "old-ready", "old-updated"),
            )

        original_counts = self._authoritative_counts()
        upgraded = ri.ensure_index(self.connection, "model-a")

        self.assertEqual(upgraded["status"], "ready")
        self.assertEqual(self._authoritative_counts(), original_counts)
        with self.connection() as db:
            state = db.execute(
                "SELECT index_version, status FROM retrieval_index_state WHERE singleton_id = 1"
            ).fetchone()
            exact_match = db.execute(
                "SELECT COUNT(*) FROM chunks_fts WHERE chunks_fts MATCH ?",
                ('"qcvss8380_pa.mbn"',),
            ).fetchone()[0]
        self.assertEqual(tuple(state), (ri.INDEX_VERSION, "ready"))
        self.assertEqual(exact_match, 1)


    def test_lexical_search_ranks_prose_and_exact_identifiers_with_bm25(self):
        self.require_fts5()
        passages = (
            (
                "retention.txt",
                "SQLite is the authoritative knowledge store. Imported document text remains available after an original source file is deleted.",
            ),
            (
                "wifi.txt",
                "The Qualcomm WCN785x adapter has the PCI device identifier 17cb:1107.",
            ),
            ("firmware.txt", "Diagnostic firmware image qcvss8380_pa.mbn."),
            ("dsp.txt", "The remote processor service is qcom_q6v5_pas."),
            ("platform.txt", "The processor platform identifier is X1P42100."),
            ("api.txt", "The compatible local proxy exposes POST /v1/chat/completions."),
            ("package.txt", "The package identifier is com.localchat.app."),
        )
        for filename, text in passages:
            self.add_document(filename, text)
        self.assertEqual(ri.ensure_index(self.connection, "model-a")["status"], "ready")

        cases = (
            (
                "Does deleting an original document remove knowledge already imported?",
                "retention.txt",
            ),
            ("Which WCN785x Wi-Fi PCI identifier is 17cb:1107?", "wifi.txt"),
            ("Find the firmware filename qcvss8380_pa.mbn.", "firmware.txt"),
            ("Where is the service qcom_q6v5_pas identified?", "dsp.txt"),
            ("Look up platform ID X1P42100.", "platform.txt"),
            ("Find the POST endpoint /v1/chat/completions.", "api.txt"),
            ("Find package com.localchat.app.", "package.txt"),
        )
        for query, expected_filename in cases:
            result = ri.search_lexical_candidates(
                self.connection,
                "model-a",
                query,
                limit=7,
            )
            self.assertEqual(result["status"], "ready", query)
            self.assertGreaterEqual(result["candidate_count"], 1, query)
            with self.connection() as db:
                filenames = {
                    int(row["id"]): row["filename"]
                    for row in db.execute("SELECT id, filename FROM documents")
                }
            first_document = result["candidates"][0]["document_id"]
            self.assertEqual(filenames[first_document], expected_filename, query)

    def test_lexical_match_expression_quotes_operator_like_input_and_enforces_bounds(self):
        expression, status, token_count = ri.build_match_expression(
            '" OR * :* --',
            max_query_chars=64,
            max_tokens=8,
        )
        self.assertEqual(status, "ready")
        self.assertEqual(expression, '"OR"')
        self.assertEqual(token_count, 1)

        expression, status, token_count = ri.build_match_expression(
            "   ",
        )
        self.assertIsNone(expression)
        self.assertEqual(status, "empty_query")
        self.assertEqual(token_count, 0)

        expression, status, token_count = ri.build_match_expression(
            "!!! ???",
        )
        self.assertIsNone(expression)
        self.assertEqual(status, "no_search_terms")

        expression, status, token_count = ri.build_match_expression(
            "a query that is too long",
            max_query_chars=5,
        )
        self.assertIsNone(expression)
        self.assertEqual(status, "query_too_long")

        expression, status, token_count = ri.build_match_expression(
            "one two three four",
            max_tokens=3,
        )
        self.assertIsNone(expression)
        self.assertEqual(status, "too_many_tokens")
        self.assertEqual(token_count, 4)

    def test_ocr_confusable_identifier_fallback_is_labelled_and_never_rewrites_source(self):
        self.require_fts5()
        self.add_document(
            "rotated-register.pdf",
            "The inspection register lists asset code VP-10 and value 0.84 bar.",
        )
        self.assertEqual(
            ri.ensure_index(self.connection, "model-a")["status"],
            "ready",
        )

        result = ri.search_lexical_candidates(
            self.connection,
            "model-a",
            "Find asset VP-1O.",
            limit=5,
        )
        self.assertEqual(result["status"], "ready")
        self.assertGreaterEqual(result["candidate_count"], 1)
        fallback = next(
            candidate for candidate in result["candidates"]
            if candidate["ocr_confusable_match"]
        )
        self.assertEqual(fallback["ocr_confusable_query"], "VP-1O")
        self.assertEqual(fallback["ocr_confusable_indexed_variant"], "vp-10")
        self.assertEqual(fallback["rank"], 1)

        with self.connection() as db:
            stored = db.execute(
                "SELECT extracted_text FROM documents WHERE filename = ?",
                ("rotated-register.pdf",),
            ).fetchone()["extracted_text"]
        self.assertIn("VP-10", stored)
        self.assertNotIn("VP-1O", stored)

    def test_short_ocr_confusable_identifier_fallback_covers_v_codes(self):
        self.require_fts5()
        self.add_document(
            "plant-register.pdf",
            "The boiler-room register identifies asset V-10.",
        )
        self.assertEqual(
            ri.ensure_index(self.connection, "model-a")["status"],
            "ready",
        )

        result = ri.search_lexical_candidates(
            self.connection,
            "model-a",
            "Find the boiler tag V-1O.",
            limit=5,
        )
        self.assertEqual(result["status"], "ready")
        fallback = next(
            candidate for candidate in result["candidates"]
            if candidate["ocr_confusable_match"]
        )
        self.assertEqual(fallback["ocr_confusable_query"], "V-1O")
        self.assertEqual(fallback["ocr_confusable_indexed_variant"], "v-10")

    def test_exact_identifier_match_prevents_confusable_fallback(self):
        self.require_fts5()
        self.add_document("exact.pdf", "The scanned record explicitly says VP-1O.")
        self.add_document("near-match.pdf", "A separate record says VP-10.")
        self.assertEqual(
            ri.ensure_index(self.connection, "model-a")["status"],
            "ready",
        )

        result = ri.search_lexical_candidates(
            self.connection,
            "model-a",
            "VP-1O",
            limit=5,
        )
        self.assertEqual(result["status"], "ready")
        self.assertTrue(result["candidates"])
        self.assertFalse(any(
            candidate["ocr_confusable_match"]
            for candidate in result["candidates"]
        ))
        with self.connection() as db:
            filenames = {
                int(row["id"]): row["filename"]
                for row in db.execute("SELECT id, filename FROM documents")
            }
        self.assertEqual(
            filenames[result["candidates"][0]["document_id"]],
            "exact.pdf",
        )

    def test_lexical_search_requires_ready_index_and_filters_embedding_model(self):
        self.require_fts5()
        self.add_document(
            "multi-model.txt",
            "The same passage has separate embeddings for two models.",
            models=("model-a", "model-b"),
        )

        not_ready = ri.search_lexical_candidates(
            self.connection,
            "model-a",
            "separate embeddings",
        )
        self.assertEqual(not_ready["status"], "not_ready")
        self.assertEqual(not_ready["candidates"], [])

        self.assertEqual(ri.ensure_index(self.connection, "model-b")["status"], "ready")
        result = ri.search_lexical_candidates(
            self.connection,
            "model-a",
            "separate embeddings",
        )
        self.assertEqual(result["status"], "not_ready")

        ready = ri.search_lexical_candidates(
            self.connection,
            "model-b",
            "separate embeddings",
        )
        self.assertEqual(ready["status"], "ready")
        self.assertEqual(ready["candidate_count"], 1)
        self.assertEqual(ready["candidates"][0]["rank"], 1)

        with self.assertRaises(ValueError):
            ri.search_lexical_candidates(
                self.connection, "model-b", "text", limit=ri.MAX_LEXICAL_CANDIDATES + 1
            )

    def test_lexical_search_degrades_safely_when_virtual_table_is_missing(self):
        self.require_fts5()
        self.add_document("one.txt", "A lexical index failure must not delete knowledge.")
        self.assertEqual(ri.ensure_index(self.connection, "model-a")["status"], "ready")
        with self.connection() as db:
            db.execute("DROP TABLE chunks_fts")

        result = ri.search_lexical_candidates(
            self.connection,
            "model-a",
            "lexical index failure",
        )
        self.assertEqual(result["status"], "degraded")
        self.assertEqual(result["error_category"], "lexical_query_failed")
        self.assertEqual(self._authoritative_counts()[0:2], (1, 1))


    def _authoritative_counts(self):
        with self.connection() as db:
            return (
                db.execute("SELECT COUNT(*) FROM documents").fetchone()[0],
                db.execute("SELECT COUNT(*) FROM chunks").fetchone()[0],
                db.execute("SELECT SUM(LENGTH(extracted_text)) FROM documents").fetchone()[0],
            )


if __name__ == "__main__":
    unittest.main()
