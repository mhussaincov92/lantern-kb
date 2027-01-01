"""Priority 3 tests for durable, source-specific SQLite extraction metadata."""

import hashlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

import lantern_kb as kb


class SQLiteStructuralMetadataTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.docs = self.root / "docs"
        self.docs.mkdir()
        self.database_path = self.root / "knowledge.sqlite3"
        self.original_database_file = kb.DATABASE_FILE
        self.original_docs_dir = kb.DOCS_DIR
        self.original_cache_state = kb._cache_state
        kb.DATABASE_FILE = self.database_path
        kb.DOCS_DIR = self.docs
        kb._cache_state = kb.CacheRuntimeState()
        kb._shutdown_event.clear()
        kb.initialise_database()
        self.vector = np.asarray([1.0, 0.0, 0.0], dtype=np.float32)

    def tearDown(self):
        kb.DATABASE_FILE = self.original_database_file
        kb.DOCS_DIR = self.original_docs_dir
        kb._cache_state = self.original_cache_state
        kb._shutdown_event.clear()
        self.temporary.cleanup()

    def import_documents(self, **kwargs):
        with (
            patch.object(kb, "_document_source_roots", return_value=(self.docs,)),
            patch.object(kb, "EMBED_MODEL", "priority3-offline-embedding"),
            patch.object(kb, "embed_text", return_value=self.vector),
            patch.object(kb, "FILE_STABILITY_CHECK_SECONDS", 0),
        ):
            return kb.import_documents(**kwargs)

    def source_record(self, path: Path):
        result = kb.load_source_extraction(str(path.resolve()))
        self.assertIsNotNone(result)
        return result

    def test_additive_migration_is_repeatable_and_preserves_legacy_records(self):
        legacy_path = self.root / "old-schema.sqlite3"
        image_bytes = b"legacy image bytes"
        image_hash = hashlib.sha256(image_bytes).hexdigest()
        legacy = sqlite3.connect(legacy_path)
        try:
            legacy.executescript(
                """
                CREATE TABLE documents (
                    id INTEGER PRIMARY KEY,
                    content_hash TEXT NOT NULL UNIQUE,
                    filename TEXT NOT NULL,
                    extracted_text TEXT NOT NULL,
                    imported_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE source_files (
                    path TEXT PRIMARY KEY,
                    document_id INTEGER NOT NULL,
                    file_mtime_ns INTEGER NOT NULL,
                    file_size INTEGER NOT NULL,
                    imported_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    extraction_version INTEGER NOT NULL DEFAULT 0,
                    FOREIGN KEY(document_id) REFERENCES documents(id)
                );
                CREATE TABLE chunks (
                    id INTEGER PRIMARY KEY,
                    document_id INTEGER NOT NULL,
                    chunk_number INTEGER NOT NULL,
                    start_offset INTEGER NOT NULL,
                    end_offset INTEGER NOT NULL,
                    embedding BLOB NOT NULL,
                    embedding_model TEXT NOT NULL,
                    FOREIGN KEY(document_id) REFERENCES documents(id) ON DELETE CASCADE,
                    UNIQUE(document_id, chunk_number, embedding_model)
                );
                CREATE TABLE image_assets (
                    id INTEGER PRIMARY KEY,
                    content_hash TEXT NOT NULL UNIQUE,
                    media_type TEXT NOT NULL,
                    byte_size INTEGER NOT NULL CHECK(byte_size > 0),
                    data BLOB NOT NULL,
                    imported_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    CHECK(length(content_hash) = 64)
                );
                CREATE TABLE image_occurrences (
                    id INTEGER PRIMARY KEY,
                    document_id INTEGER NOT NULL,
                    asset_id INTEGER NOT NULL,
                    source_path TEXT NOT NULL,
                    source_member TEXT NOT NULL DEFAULT '',
                    block_index INTEGER NOT NULL,
                    text_start_offset INTEGER NOT NULL,
                    text_end_offset INTEGER NOT NULL,
                    location TEXT NOT NULL DEFAULT '',
                    section TEXT NOT NULL DEFAULT '',
                    alt_text TEXT NOT NULL DEFAULT '',
                    caption TEXT NOT NULL DEFAULT '',
                    context_text TEXT NOT NULL DEFAULT '',
                    association_method TEXT NOT NULL DEFAULT 'source-order',
                    imported_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY(document_id) REFERENCES documents(id) ON DELETE CASCADE,
                    FOREIGN KEY(asset_id) REFERENCES image_assets(id) ON DELETE RESTRICT,
                    UNIQUE(document_id, source_path, block_index, asset_id),
                    CHECK(text_start_offset >= 0),
                    CHECK(text_end_offset >= text_start_offset)
                );
                """
            )
            legacy.execute(
                "INSERT INTO documents(id, content_hash, filename, extracted_text) VALUES (1, ?, ?, ?)",
                ("a" * 64, "old.txt", "Old imported knowledge remains available."),
            )
            legacy.execute(
                """
                INSERT INTO source_files(
                    path, document_id, file_mtime_ns, file_size, extraction_version
                ) VALUES (?, 1, 123, 44, 1)
                """,
                (str(self.root / "old.txt"),),
            )
            legacy.execute(
                """
                INSERT INTO chunks(
                    id, document_id, chunk_number, start_offset, end_offset,
                    embedding, embedding_model
                ) VALUES (7, 1, 0, 0, 44, ?, 'legacy-embedding')
                """,
                (sqlite3.Binary(b"legacy-vector"),),
            )
            legacy.execute(
                """
                INSERT INTO image_assets(content_hash, media_type, byte_size, data)
                VALUES (?, 'image/png', ?, ?)
                """,
                (image_hash, len(image_bytes), sqlite3.Binary(image_bytes)),
            )
            legacy.execute(
                """
                INSERT INTO image_occurrences(
                    document_id, asset_id, source_path, source_member, block_index,
                    text_start_offset, text_end_offset, location
                ) VALUES (1, 1, ?, 'legacy.png', 2, 10, 20, 'legacy location')
                """,
                (str(self.root / "old.txt"),),
            )
            legacy.execute("PRAGMA user_version = 2")
            legacy.commit()
        finally:
            legacy.close()

        kb.DATABASE_FILE = legacy_path
        kb.initialise_database()
        kb.initialise_database()

        with kb.database() as migrated:
            self.assertEqual(migrated.execute("PRAGMA user_version").fetchone()[0], 5)
            chunk_columns = {
                row["name"] for row in migrated.execute("PRAGMA table_info(chunks)")
            }
            self.assertIn("chunk_context", chunk_columns)
            self.assertIn("chunk_layout_version", chunk_columns)
            self.assertIsNotNone(
                migrated.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='chunk_rebuild_staging'"
                ).fetchone()
            )
            preserved_chunk = migrated.execute(
                "SELECT chunk_context, chunk_layout_version FROM chunks WHERE id = 7"
            ).fetchone()
            self.assertEqual(preserved_chunk["chunk_context"], "")
            self.assertEqual(preserved_chunk["chunk_layout_version"], 1)
            self.assertEqual(migrated.execute("SELECT COUNT(*) FROM documents").fetchone()[0], 1)
            self.assertEqual(migrated.execute("SELECT COUNT(*) FROM source_files").fetchone()[0], 1)
            self.assertEqual(migrated.execute("SELECT COUNT(*) FROM chunks").fetchone()[0], 1)
            self.assertEqual(migrated.execute("SELECT COUNT(*) FROM image_assets").fetchone()[0], 1)
            self.assertEqual(migrated.execute("SELECT COUNT(*) FROM image_occurrences").fetchone()[0], 1)
            source = migrated.execute(
                "SELECT extraction_version, extraction_profile FROM source_files"
            ).fetchone()
            self.assertEqual(source["extraction_version"], 1)
            self.assertEqual(source["extraction_profile"], "")
            self.assertEqual(migrated.execute("PRAGMA foreign_key_check").fetchall(), [])

        kb.initialise_database()
        with kb.database() as migrated:
            self.assertEqual(migrated.execute("SELECT COUNT(*) FROM documents").fetchone()[0], 1)
            self.assertEqual(migrated.execute("SELECT COUNT(*) FROM chunks").fetchone()[0], 1)
            self.assertEqual(migrated.execute("SELECT COUNT(*) FROM image_assets").fetchone()[0], 1)
            self.assertEqual(migrated.execute("SELECT COUNT(*) FROM image_occurrences").fetchone()[0], 1)
            self.assertEqual(
                bytes(migrated.execute("SELECT embedding FROM chunks WHERE id = 7").fetchone()[0]),
                b"legacy-vector",
            )
            self.assertEqual(
                bytes(migrated.execute("SELECT data FROM image_assets").fetchone()[0]),
                image_bytes,
            )

    def test_ordered_blocks_offsets_and_provenance_survive_restart_and_source_deletion(self):
        path = self.docs / "animals.md"
        source = (
            "# Animals\n\n"
            "This paragraph introduces the figures.\n\n"
            "| Animal | Count |\n"
            "| --- | ---: |\n"
            "| Cats | 2 |\n"
            "| Dogs | 3 |\n\n"
            "The table is followed by this sentence.\n"
        )
        path.write_text(source, encoding="utf-8")
        source_digest = hashlib.sha256(path.read_bytes()).hexdigest()

        imported = self.import_documents()
        self.assertEqual(imported["new_documents"], 1)
        stored = self.source_record(path)
        self.assertEqual(stored["source_sha256"], source_digest)
        self.assertEqual(stored["source_identity"], path.resolve().as_posix())
        self.assertEqual(stored["block_schema_version"], 1)
        self.assertEqual(stored["serializer_version"], 3)
        self.assertEqual(stored["storage_format_version"], 3)
        self.assertEqual([item["block_index"] for item in stored["blocks"]],
                         list(range(len(stored["blocks"]))))
        block_types = [item["block_type"] for item in stored["blocks"]]
        self.assertIn("table", block_types)
        self.assertEqual(block_types[0], "text")

        with kb.database() as db:
            document = db.execute(
                "SELECT extracted_text FROM documents WHERE id = ?",
                (stored["document_id"],),
            ).fetchone()
            canonical_text = document["extracted_text"]
            initial_specs = kb.build_document_chunk_specs(
                db, stored["document_id"], canonical_text
            )
            self.assertTrue(any(
                spec.chunk_layout_version == kb.ROW_AWARE_CHUNK_LAYOUT_VERSION
                for spec in initial_specs
            ))
            raw_blocks = db.execute(
                "SELECT block_type, block_json FROM source_blocks WHERE source_path = ? ORDER BY block_index",
                (str(path.resolve()),),
            ).fetchall()
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 5)
            self.assertEqual(
                db.execute(
                    "SELECT storage_format_version FROM source_extractions WHERE source_path = ?",
                    (str(path.resolve()),),
                ).fetchone()[0],
                3,
            )

        # Stored structure must not carry another copy of full prose or table
        # cell values. The compatibility loader reconstructs those values from
        # documents.extracted_text below.
        for raw_block in raw_blocks:
            payload = json.loads(raw_block["block_json"])
            self.assertEqual(payload["storage_format"], 3)
            if raw_block["block_type"] == "text":
                self.assertNotIn("text", payload)
            elif raw_block["block_type"] == "table":
                self.assertNotIn("rows", payload)
                self.assertNotIn("headers", payload)
                self.assertNotIn("header_rows", payload)

        prior_end = 0
        for block in stored["blocks"]:
            start = block["start_offset"]
            end = block["end_offset"]
            self.assertGreaterEqual(start, prior_end)
            self.assertGreater(end, start)
            self.assertTrue(canonical_text[start:end])
            prior_end = end

        table = next(item for item in stored["blocks"] if item["block_type"] == "table")
        self.assertEqual(table["data"]["headers"], ["Animal", "Count"])
        self.assertEqual(table["data"]["rows"][0], ["Cats", "2"])
        self.assertTrue(table["section_path"] == ["Animals"] or table["data"]["section_path"] == ["Animals"])

        path.unlink()
        kb.initialise_database()
        restored = self.source_record(path)
        self.assertEqual(restored["source_sha256"], source_digest)
        self.assertEqual(restored["blocks"], stored["blocks"])
        self.assertEqual(restored["warnings"], stored["warnings"])
        with kb.database() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM documents").fetchone()[0], 1)
            rebuilt_specs = kb.build_document_chunk_specs(
                db, stored["document_id"], canonical_text
            )
        self.assertTrue(any(
            spec.chunk_layout_version == kb.ROW_AWARE_CHUNK_LAYOUT_VERSION
            and "Animal" in spec.chunk_context
            for spec in rebuilt_specs
        ))



    def test_database_health_metrics_distinguish_main_file_from_sidecars(self):
        main_path = kb.DATABASE_FILE
        wal_path = Path(f"{main_path}-wal")
        shm_path = Path(f"{main_path}-shm")
        sizes = {
            main_path: 11_000_000_000,
            wal_path: 250_000_000,
            shm_path: 65_536,
        }

        def fake_size(path):
            return sizes.get(Path(path), 0)

        with patch.object(kb, "_file_size_or_zero", side_effect=fake_size):
            metrics = kb._database_storage_metrics()

        self.assertEqual(metrics["database_size_bytes"], 11_000_000_000)
        self.assertEqual(metrics["database_main_file_size_bytes"], 11_000_000_000)
        self.assertEqual(metrics["database_wal_size_bytes"], 250_000_000)
        self.assertEqual(metrics["database_shm_size_bytes"], 65_536)
        self.assertEqual(
            metrics["database_total_size_bytes"],
            11_250_065_536,
        )
        self.assertTrue(metrics["database_storage_measured_at"].endswith("+00:00"))

    def test_legacy_full_text_blocks_compact_after_source_disappears(self):
        path = self.docs / "legacy-source.md"
        source = (
            "# Retained chapter\n\n"
            "The chapter prose must remain available after the EPUB or source file disappears.\n\n"
            "| Item | Description |\n"
            "| --- | --- |\n"
            "| Lantern | A local knowledge store |\n"
            "| Archive | Preserved after source removal |\n"
        )
        path.write_text(source, encoding="utf-8")
        imported = self.import_documents()
        self.assertEqual(imported["new_documents"], 1)
        original = self.source_record(path)

        # Recreate the old storage format by putting the expanded compatibility
        # payloads back into SQLite and lowering only this source's format marker.
        with kb.database() as db:
            for block in original["blocks"]:
                db.execute(
                    """
                    UPDATE source_blocks SET block_json = ?
                    WHERE source_path = ? AND block_index = ?
                    """,
                    (
                        json.dumps(block["data"], ensure_ascii=False),
                        str(path.resolve()),
                        block["block_index"],
                    ),
                )
            db.execute(
                "UPDATE source_extractions SET storage_format_version = 1 WHERE source_path = ?",
                (str(path.resolve()),),
            )
            document_id = original["document_id"]
            canonical = db.execute(
                "SELECT extracted_text FROM documents WHERE id = ?",
                (document_id,),
            ).fetchone()["extracted_text"]

        path.unlink()
        # The source directory is now empty. Compaction must work exclusively
        # from the durable canonical SQLite text, not by reopening the source.
        # First simulate a nearly full drive: the legacy block rows must remain
        # untouched and can be retried once free space is available.
        with patch.object(
            kb, "AUTO_SCAN_ENABLED", False
        ), patch.object(
            kb.shutil,
            "disk_usage",
            return_value=SimpleNamespace(total=100, used=99, free=1),
        ):
            deferred = kb._run_startup_structural_compaction()
        self.assertEqual(deferred, (0, 1))
        self.assertEqual(
            self.source_record(path)["storage_format_version"],
            1,
        )

        with patch.object(
            kb, "AUTO_SCAN_ENABLED", False
        ), patch.object(
            kb.shutil,
            "disk_usage",
            return_value=SimpleNamespace(
                total=1_000_000_000,
                used=0,
                free=1_000_000_000,
            ),
        ):
            result = kb._run_startup_structural_compaction()
        self.assertEqual(result, (1, 0))
        restored = self.source_record(path)
        self.assertEqual(restored["storage_format_version"], 3)
        self.assertEqual(restored["document_id"], document_id)
        self.assertEqual(
            restored["blocks"],
            original["blocks"],
        )
        table = next(item for item in restored["blocks"] if item["block_type"] == "table")
        self.assertEqual(table["data"]["rows"][0], ["Lantern", "A local knowledge store"])
        self.assertIn(
            "The chapter prose must remain available",
            canonical,
        )
        with kb.database() as db:
            self.assertEqual(
                db.execute(
                    "SELECT storage_format_version FROM source_extractions WHERE source_path = ?",
                    (str(path.resolve()),),
                ).fetchone()[0],
                3,
            )
            self.assertEqual(
                db.execute(
                    "SELECT extracted_text FROM documents WHERE id = ?",
                    (document_id,),
                ).fetchone()["extracted_text"],
                canonical,
            )
            stored_payloads = [
                json.loads(row["block_json"])
                for row in db.execute(
                    "SELECT block_json FROM source_blocks WHERE source_path = ?",
                    (str(path.resolve()),),
                )
            ]
        self.assertTrue(stored_payloads)
        self.assertTrue(all(item["storage_format"] == 3 for item in stored_payloads))
        self.assertFalse(any("text" in item for item in stored_payloads if item["type"] == "text"))
        self.assertFalse(any("rows" in item for item in stored_payloads if item["type"] == "table"))

    def test_distinct_sources_keep_distinct_provenance_when_document_content_is_deduplicated(self):
        first = self.docs / "first.txt"
        second = self.docs / "second.txt"
        content = "Both files contain the same canonical knowledge."
        # The original bytes differ, but universal-newline text decoding gives
        # both sources the same canonical searchable text.
        first.write_bytes((content + "\n").encode("utf-8"))
        second.write_bytes((content + "\r\n").encode("utf-8"))

        result = self.import_documents()
        self.assertEqual(result["new_documents"], 1)
        with kb.database() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM documents").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM source_files").fetchone()[0], 2)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM source_extractions").fetchone()[0], 2)
            mappings = db.execute(
                "SELECT path, document_id FROM source_files ORDER BY path"
            ).fetchall()
        self.assertEqual(mappings[0]["document_id"], mappings[1]["document_id"])

        first_record = self.source_record(first)
        second_record = self.source_record(second)
        self.assertNotEqual(first_record["source_identity"], second_record["source_identity"])
        self.assertNotEqual(first_record["source_sha256"], second_record["source_sha256"])
        self.assertEqual(first_record["document_id"], second_record["document_id"])
        self.assertEqual(first_record["blocks"][0]["data"]["text"].rstrip("\r\n"), content)
        self.assertEqual(second_record["blocks"][0]["data"]["text"].rstrip("\r\n"), content)
        with kb.database() as db:
            canonical_text = db.execute(
                "SELECT extracted_text FROM documents WHERE id = ?",
                (first_record["document_id"],),
            ).fetchone()["extracted_text"]
        self.assertEqual(canonical_text, content)

    def test_profile_fingerprint_covers_all_docx_archive_safety_limits(self):
        baseline = kb.extraction_profile_fingerprint()
        for setting in (
            "DOCX_ARCHIVE_MAX_MEMBERS",
            "DOCX_ARCHIVE_MAX_TOTAL_BYTES",
            "DOCX_ARCHIVE_MAX_MEMBER_BYTES",
            "DOCX_ARCHIVE_MAX_COMPRESSION_RATIO",
        ):
            with self.subTest(setting=setting):
                value = getattr(kb, setting)
                with patch.object(kb, setting, value + 1):
                    self.assertNotEqual(kb.extraction_profile_fingerprint(), baseline)

    def test_serializer_version_change_reprocesses_unchanged_source_automatically(self):
        path = self.docs / "unchanged.txt"
        path.write_text(
            "The source bytes do not change when the serializer version changes.",
            encoding="utf-8",
        )
        before_stat = path.stat()
        first_result = self.import_documents()
        self.assertEqual(first_result["reprocessed_sources"], 1)
        current = self.source_record(path)
        self.assertEqual(current["serializer_version"], 3)
        current_profile = kb.extraction_profile_fingerprint()

        with patch.object(
            kb.structured_extraction,
            "CANONICAL_TEXT_SERIALIZER_VERSION",
            1,
        ):
            legacy_profile = kb.extraction_profile_fingerprint()
        self.assertNotEqual(legacy_profile, current_profile)
        self.assertEqual(kb.EXTRACTION_PROFILE_REVISION, 1)
        self.assertEqual(kb.structured_extraction.EXTRACTION_BLOCK_SCHEMA_VERSION, 1)

        # Model a database written by serializer v1 without altering the source.
        # A profile mismatch must defeat the automatic size/mtime fast path.
        with kb.database() as db:
            db.execute(
                "UPDATE source_files SET extraction_profile = ? WHERE path = ?",
                (legacy_profile, str(path.resolve())),
            )
            db.execute(
                """
                UPDATE source_extractions
                SET extraction_profile = ?, serializer_version = 1
                WHERE source_path = ?
                """,
                (legacy_profile, str(path.resolve())),
            )

        before = self.source_record(path)
        self.assertEqual(before["serializer_version"], 1)
        original_extract = kb.extract_file_result
        with patch.object(
            kb, "extract_file_result", wraps=original_extract
        ) as extractor:
            second_result = self.import_documents(
                automatic=True,
                verify_unchanged_content=False,
            )
        after = self.source_record(path)
        after_stat = path.stat()

        self.assertEqual(extractor.call_count, 1)
        self.assertEqual(second_result["reprocessed_sources"], 1)
        self.assertEqual(before_stat.st_size, after_stat.st_size)
        self.assertEqual(before_stat.st_mtime_ns, after_stat.st_mtime_ns)
        self.assertEqual(before["source_sha256"], after["source_sha256"])
        self.assertNotEqual(before["extraction_profile"], after["extraction_profile"])
        self.assertEqual(after["extraction_profile"], current_profile)
        self.assertEqual(after["serializer_version"], 3)
        self.assertEqual(before["document_id"], after["document_id"])

    def test_failed_extraction_and_failed_structural_write_keep_previous_knowledge(self):
        path = self.docs / "stable.txt"
        path.write_text("The original source and structure are safely imported.", encoding="utf-8")
        self.import_documents()
        original = self.source_record(path)
        with kb.database() as db:
            original_document_count = db.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
            original_chunk_count = db.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
            original_documents = [
                tuple(row) for row in db.execute(
                    "SELECT id, content_hash, filename, extracted_text FROM documents ORDER BY id"
                )
            ]
            original_chunks = [
                tuple(row) for row in db.execute(
                    """
                    SELECT id, document_id, chunk_number, start_offset, end_offset,
                           embedding, embedding_model
                    FROM chunks ORDER BY id
                    """
                )
            ]

        path.write_text("A replacement version that must not erase the original record.", encoding="utf-8")
        with patch.object(kb, "extract_file_result", side_effect=ValueError("injected extraction failure")):
            extraction_failure = self.import_documents()
        self.assertEqual(extraction_failure["failed_sources"], 1)
        self.assertEqual(self.source_record(path)["source_sha256"], original["source_sha256"])

        store_original = kb._store_structural_extraction

        def store_then_fail(*args, **kwargs):
            store_original(*args, **kwargs)
            raise sqlite3.OperationalError("injected structural metadata write failure")

        with patch.object(kb, "_store_structural_extraction", side_effect=store_then_fail):
            database_failure = self.import_documents()
        self.assertEqual(database_failure["failed_sources"], 1)
        restored = self.source_record(path)
        self.assertEqual(restored["source_sha256"], original["source_sha256"])
        self.assertEqual(restored["blocks"], original["blocks"])
        with kb.database() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM documents").fetchone()[0], original_document_count)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM chunks").fetchone()[0], original_chunk_count)
            self.assertEqual(
                [tuple(row) for row in db.execute(
                    "SELECT id, content_hash, filename, extracted_text FROM documents ORDER BY id"
                )],
                original_documents,
            )
            self.assertEqual(
                [tuple(row) for row in db.execute(
                    """
                    SELECT id, document_id, chunk_number, start_offset, end_offset,
                           embedding, embedding_model
                    FROM chunks ORDER BY id
                    """
                )],
                original_chunks,
            )
            self.assertEqual(
                db.execute("SELECT document_id FROM source_files WHERE path = ?", (str(path.resolve()),)).fetchone()[0],
                original["document_id"],
            )

    def test_embedding_failure_keeps_previously_indexed_document_and_chunks(self):
        path = self.docs / "revision.txt"
        original_text = "This original knowledge already has a searchable embedding."
        path.write_text(original_text, encoding="utf-8")
        self.import_documents()
        with kb.database() as db:
            original_document = db.execute(
                "SELECT id FROM documents WHERE extracted_text = ?", (original_text,)
            ).fetchone()
            original_id = int(original_document["id"])
            original_chunks = db.execute(
                "SELECT COUNT(*) FROM chunks WHERE document_id = ?", (original_id,)
            ).fetchone()[0]
            original_chunk_rows = [
                tuple(row) for row in db.execute(
                    """
                    SELECT id, chunk_number, start_offset, end_offset, embedding,
                           embedding_model
                    FROM chunks WHERE document_id = ? ORDER BY chunk_number
                    """,
                    (original_id,),
                )
            ]
        self.assertGreater(original_chunks, 0)

        replacement_text = "This replacement content cannot erase the old searchable knowledge."
        path.write_text(replacement_text, encoding="utf-8")
        with (
            patch.object(kb, "_document_source_roots", return_value=(self.docs,)),
            patch.object(kb, "EMBED_MODEL", "priority3-offline-embedding"),
            patch.object(kb, "embed_text", side_effect=RuntimeError("injected embedding failure")),
            patch.object(kb, "FILE_STABILITY_CHECK_SECONDS", 0),
        ):
            failed = kb.import_documents()
        self.assertGreater(failed["indexing_failures"], 0)

        with kb.database() as db:
            old_document = db.execute(
                "SELECT id, extracted_text FROM documents WHERE id = ?", (original_id,)
            ).fetchone()
            old_chunks = db.execute(
                "SELECT COUNT(*) FROM chunks WHERE document_id = ?", (original_id,)
            ).fetchone()[0]
        self.assertEqual(old_document["extracted_text"], original_text)
        self.assertEqual(old_chunks, original_chunks)
        with kb.database() as db:
            self.assertEqual(
                [tuple(row) for row in db.execute(
                    """
                    SELECT id, chunk_number, start_offset, end_offset, embedding,
                           embedding_model
                    FROM chunks WHERE document_id = ? ORDER BY chunk_number
                    """,
                    (original_id,),
                )],
                original_chunk_rows,
            )
        self.assertIsNotNone(kb.load_source_extraction(str(path.resolve())))


if __name__ == "__main__":
    unittest.main()
