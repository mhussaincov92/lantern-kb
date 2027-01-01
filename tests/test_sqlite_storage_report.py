from __future__ import annotations

import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
TOOLS_DIR = REPOSITORY_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import sqlite_storage_report


class SQLiteStorageReportTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.database_path = Path(self.temporary.name) / "storage-report.sqlite3"
        with closing(sqlite3.connect(self.database_path)) as db:
            db.executescript(
                """
                CREATE TABLE documents (id INTEGER PRIMARY KEY, extracted_text TEXT NOT NULL);
                CREATE TABLE source_blocks (
                    source_path TEXT NOT NULL, block_index INTEGER NOT NULL,
                    block_type TEXT NOT NULL, block_json TEXT NOT NULL
                );
                CREATE TABLE image_assets (id INTEGER PRIMARY KEY, data BLOB NOT NULL, byte_size INTEGER NOT NULL);
                CREATE TABLE image_occurrences (
                    id INTEGER PRIMARY KEY,
                    context_text TEXT NOT NULL,
                    context_start_offset INTEGER,
                    context_end_offset INTEGER,
                    context_leading_whitespace TEXT NOT NULL DEFAULT '',
                    context_trailing_whitespace TEXT NOT NULL DEFAULT '',
                    context_compaction_attempted INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE chunks (id INTEGER PRIMARY KEY, embedding BLOB NOT NULL, chunk_context TEXT NOT NULL);
                CREATE INDEX idx_documents_text ON documents(extracted_text);
                INSERT INTO documents(extracted_text) VALUES ('canonical text');
                INSERT INTO source_blocks VALUES ('book.epub', 0, 'text', '{"kind":"text"}');
                INSERT INTO source_blocks VALUES ('book.epub', 1, 'image', '{"alt_text":"cover","context_text":"nearby words"}');
                INSERT INTO image_assets(data, byte_size) VALUES (X'01020304', 4);
                INSERT INTO image_occurrences(context_text, context_compaction_attempted)
                    VALUES ('nearby words', 1);
                INSERT INTO image_occurrences(
                    context_text, context_start_offset, context_end_offset,
                    context_leading_whitespace, context_trailing_whitespace,
                    context_compaction_attempted
                ) VALUES ('', 5, 17, ' ', ' ', 1);
                INSERT INTO chunks(embedding, chunk_context) VALUES (X'010203', 'chunk context');
                """
            )
            db.commit()

    def tearDown(self):
        self.temporary.cleanup()

    def test_reports_read_only_file_and_key_payload_categories(self):
        original_mtime = self.database_path.stat().st_mtime_ns
        report = sqlite_storage_report.inspect_database(self.database_path)

        self.assertEqual(report["connection_mode"], "read-only")
        self.assertEqual(report["key_payloads"]["canonical_extracted_text_bytes"], len("canonical text"))
        self.assertEqual(
            report["key_payloads"]["source_block_json_bytes"],
            len('{"kind":"text"}') + len('{"alt_text":"cover","context_text":"nearby words"}'),
        )
        self.assertEqual(report["key_payloads"]["unique_image_asset_blob_bytes"], 4)
        self.assertEqual(report["key_payloads"]["image_occurrence_context_text_bytes"], len("nearby words"))
        occurrence_context = report["key_payloads"]["image_occurrence_context_storage"]
        self.assertTrue(occurrence_context["schema_available"])
        self.assertEqual(occurrence_context["row_count"], 2)
        self.assertEqual(occurrence_context["compacted_rows"], 1)
        self.assertEqual(
            occurrence_context["canonical_range_characters"], len("nearby words")
        )
        self.assertEqual(occurrence_context["inline_rows"], 1)
        self.assertEqual(occurrence_context["pending_rows"], 0)
        self.assertEqual(occurrence_context["range_whitespace_bytes"], 2)
        self.assertEqual(report["key_payloads"]["chunk_embedding_blob_bytes"], 3)
        self.assertEqual(report["key_payloads"]["chunk_context_text_bytes"], len("chunk context"))
        self.assertEqual(
            {item["block_type"]: item["row_count"] for item in report["key_payloads"]["source_block_json_by_type"]},
            {"text": 1, "image": 1},
        )
        image_payload = report["key_payloads"]["image_block_text_payload"]
        self.assertEqual(image_payload["image_block_rows"], 1)
        self.assertEqual(image_payload["inline_text_bytes_by_field"]["alt_text"], len("cover"))
        self.assertEqual(image_payload["inline_text_bytes_by_field"]["context_text"], len("nearby words"))
        self.assertEqual(
            image_payload["inline_text_bytes_total"],
            len("cover") + len("nearby words"),
        )
        embedding = report["key_payloads"]["chunk_embedding_storage"]
        self.assertEqual(embedding["row_count"], 1)
        self.assertEqual(embedding["total_bytes"], 3)
        self.assertEqual(embedding["average_bytes"], 3.0)

        tables = {item["name"]: item for item in report["tables"]}
        self.assertEqual(tables["source_blocks"]["row_count"], 2)
        self.assertEqual(self.database_path.stat().st_mtime_ns, original_mtime)

        with closing(sqlite3.connect(self.database_path)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM documents").fetchone()[0], 1)
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 0)

    def test_dbstat_unavailable_falls_back_to_logical_payload_measurements(self):
        with patch.object(sqlite_storage_report, "_read_dbstat_sizes", return_value=None):
            report = sqlite_storage_report.inspect_database(self.database_path)
        self.assertFalse(report["dbstat_available"])
        self.assertIsNone(report["tables"][0]["allocated_bytes"])
        self.assertGreater(report["key_payloads"]["canonical_extracted_text_bytes"], 0)

    def test_nonexistent_database_is_not_created(self):
        missing = Path(self.temporary.name) / "missing.sqlite3"
        with self.assertRaises(FileNotFoundError):
            sqlite_storage_report.inspect_database(missing)
        self.assertFalse(missing.exists())

    def test_top_limit_is_validated(self):
        with self.assertRaises(ValueError):
            sqlite_storage_report.inspect_database(self.database_path, top=0)

    def test_wal_snapshot_can_be_read_without_mutating_the_database(self):
        wal_path = Path(str(self.database_path) + "-wal")
        with closing(sqlite3.connect(self.database_path)) as writer:
            writer.execute("PRAGMA journal_mode=WAL")
            writer.execute("INSERT INTO documents(extracted_text) VALUES ('wal-only row')")
            writer.commit()
            self.assertTrue(wal_path.exists())
            report = sqlite_storage_report.inspect_database(self.database_path)
            tables = {item["name"]: item for item in report["tables"]}
            self.assertEqual(tables["documents"]["row_count"], 2)
            self.assertGreaterEqual(report["database_wal_file_bytes"], 0)
            self.assertEqual(writer.execute("SELECT COUNT(*) FROM documents").fetchone()[0], 2)


if __name__ == "__main__":
    unittest.main()
