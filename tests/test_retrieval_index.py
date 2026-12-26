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

    def connection_factory(self):
        return self.connection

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

        result = ri.ensure_index(self.connection_factory, "model-a", batch_size=1)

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
        first = ri.ensure_index(self.connection_factory, "model-a")
        second = ri.ensure_index(self.connection_factory, "model-a")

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
            self.connection_factory,
            "model-a",
            batch_size=1,
            max_batches=1,
        )
        self.assertEqual(first["status"], "building")
        self.assertEqual(first["indexed_rows"], 1)

        resumed = ri.ensure_index(
            self.connection_factory,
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

        first = ri.ensure_index(self.connection_factory, "model-a")
        second = ri.ensure_index(self.connection_factory, "model-b")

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
        built = ri.ensure_index(self.connection_factory, "model-a")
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
        self.assertEqual(ri.get_status(self.connection_factory)["status"], "ready")

        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            self.assertTrue(ri.mark_dirty(db, "model-a"))
            db.execute(
                "UPDATE chunks SET end_offset = end_offset - 1 WHERE embedding_model = ?",
                ("model-a",),
            )
        self.assertEqual(ri.get_status(self.connection_factory)["status"], "dirty")

        rebuilt = ri.ensure_index(self.connection_factory, "model-a")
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
        self.assertEqual(ri.ensure_index(self.connection_factory, "model-a")["status"], "ready")
        with self.connection() as db:
            self.assertFalse(ri.mark_dirty(db, "model-b"))
        self.assertEqual(ri.get_status(self.connection_factory)["status"], "ready")

    def test_fts5_unavailable_is_reported_without_mutating_knowledge(self):
        self.add_document("one.txt", "Existing knowledge must remain intact.")
        original_counts = self._authoritative_counts()
        real_probe = ri._fts5_available
        ri._fts5_available = lambda _db: False
        try:
            result = ri.ensure_index(self.connection_factory, "model-a")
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

        result = ri.ensure_index(self.connection_factory, "model-a")

        self.assertEqual(result["status"], "degraded")
        self.assertEqual(result["error_category"], "RuntimeError")
        self.assertEqual(self._authoritative_counts(), original_counts)
        self.assertEqual(ri.get_status(self.connection_factory)["status"], "degraded")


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


    def _authoritative_counts(self):
        with self.connection() as db:
            return (
                db.execute("SELECT COUNT(*) FROM documents").fetchone()[0],
                db.execute("SELECT COUNT(*) FROM chunks").fetchone()[0],
                db.execute("SELECT SUM(LENGTH(extracted_text)) FROM documents").fetchone()[0],
            )


if __name__ == "__main__":
    unittest.main()
