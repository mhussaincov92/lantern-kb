"""Offline regression tests for the SQLite-backed cache lifecycle."""

import asyncio
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import AsyncMock, patch

import numpy as np

import lantern_kb as kb


class CacheGenerationTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.original_database_file = kb.DATABASE_FILE
        kb.DATABASE_FILE = Path(self.temp_dir.name) / "test.sqlite3"
        kb._cache_state = kb.CacheRuntimeState()
        kb.initialise_database()

    def tearDown(self):
        kb.DATABASE_FILE = self.original_database_file
        self.temp_dir.cleanup()

    def add_document(self, text, vector=None):
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        with kb.database() as db:
            cursor = db.execute(
                "INSERT INTO documents (content_hash, filename, extracted_text) "
                "VALUES (?, ?, ?)",
                (digest, "test.txt", text),
            )
            document_id = int(cursor.lastrowid)
            if vector is not None:
                pieces = kb.split_into_chunks(text)
                self.assertEqual(len(pieces), 1)
                start, end, _piece = pieces[0]
                db.execute(
                    """
                    INSERT INTO chunks
                        (document_id, chunk_number, start_offset, end_offset,
                         embedding, embedding_model)
                    VALUES (?, 1, ?, ?, ?, ?)
                    """,
                    (
                        document_id,
                        start,
                        end,
                        np.asarray(vector, dtype="<f4").tobytes(),
                        "test-embed",
                    ),
                )
        return document_id

    def test_valid_vectors_publish_read_only_aligned_generation(self):
        self.add_document("A single searchable test passage.", [3.0, 4.0, 0.0])

        generation = kb.rebuild_and_publish_cache("test-embed")

        self.assertEqual(generation.row_count, 1)
        self.assertEqual(generation.dimension, 3)
        self.assertEqual(len(generation.chunk_ids), 1)
        self.assertEqual(len(generation.document_ids), 1)
        self.assertFalse(generation.matrix.flags.writeable)
        self.assertTrue(np.allclose(np.linalg.norm(generation.matrix, axis=1), 1.0))
        self.assertIs(kb.get_active_cache()[0], generation)

    def test_chunk_offset_iterator_matches_text_chunks_without_building_text_list(self):
        text = "  alpha 😀 beta  gamma café delta  " * 40
        pieces = kb.split_into_chunks(text)
        offsets = list(kb.iter_chunk_offsets(text))
        self.assertEqual(offsets, [(start, end) for start, end, _piece in pieces])

    def test_cache_layout_validation_streams_offsets_and_metadata(self):
        text = ("A searchable passage with Unicode café and emoji 😀. " * 45)
        document_id = self.add_document(text)
        pieces = kb.split_into_chunks(text)
        vector_blob = np.asarray([1.0, 0.0, 0.0], dtype="<f4").tobytes()
        with kb.database() as db:
            for number, (start, end, _piece) in enumerate(pieces, start=1):
                db.execute(
                    """
                    INSERT INTO chunks
                        (document_id, chunk_number, start_offset, end_offset,
                         embedding, embedding_model)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (document_id, number, start, end, vector_blob, "test-embed"),
                )

        real_connect_db = kb.connect_db
        observed = {"metadata_rows": 0, "metadata_queries": 0}

        class IterationOnlyCursor:
            def __init__(self, cursor):
                self.cursor = cursor

            def __iter__(self):
                for row in self.cursor:
                    observed["metadata_rows"] += 1
                    yield row

            def fetchone(self):
                row = self.cursor.fetchone()
                if row is not None:
                    observed["metadata_rows"] += 1
                return row

            def fetchall(self):
                raise AssertionError("cache metadata must not use fetchall")

            def close(self):
                self.cursor.close()

        class GuardedConnection:
            def __init__(self, connection):
                self.connection = connection

            def execute(self, sql, parameters=()):
                cursor = self.connection.execute(sql, parameters)
                normalized = " ".join(sql.split()).lower()
                if normalized.startswith(
                    "select chunk_number, start_offset, end_offset, chunk_context, chunk_layout_version from chunks "
                ):
                    observed["metadata_queries"] += 1
                    return IterationOnlyCursor(cursor)
                return cursor

            def __getattr__(self, name):
                return getattr(self.connection, name)

        def guarded_connect_db(read_only=False):
            return GuardedConnection(real_connect_db(read_only=read_only))

        with patch.object(
            kb, "connect_db", side_effect=guarded_connect_db
        ), patch.object(
            kb, "split_into_chunks",
            side_effect=AssertionError("cache layout validation must not build chunk text"),
        ):
            generation = kb.rebuild_and_publish_cache("test-embed")

        self.assertEqual(generation.row_count, len(pieces))
        self.assertEqual(observed["metadata_queries"], 1)
        self.assertEqual(observed["metadata_rows"], len(pieces))

    def test_search_query_content_is_not_written_to_proxy_logs(self):
        self.add_document("A stored passage for the privacy logging test.", [1.0, 0.0, 0.0])
        generation = kb.rebuild_and_publish_cache("test-embed")
        private_query = "private-query-marker should never appear in logs"

        with self.assertLogs(kb.log, level="INFO") as captured:
            context, used_generation = kb._search_cache(
                private_query,
                np.asarray([1.0, 0.0, 0.0], dtype=np.float32),
                generation,
                top_k=1,
                min_score=0.1,
            )

        combined_logs = "\n".join(captured.output)
        self.assertIn("A stored passage for the privacy logging test.", context)
        self.assertEqual(used_generation, generation.generation)
        self.assertIn("Knowledge search (gen=", combined_logs)
        self.assertNotIn(private_query, combined_logs)
        self.assertNotIn("private-query-marker", combined_logs)

    def test_retrieval_reads_only_the_selected_excerpt_from_large_documents(self):
        prefix = "😀 café — " * 100_000
        excerpt = "This is the one passage the model needs."
        suffix = "unused document content 🙂 " * 100_000
        document_text = prefix + excerpt + suffix
        document_id = self.add_document(document_text)

        matrix = np.asarray([[1.0, 0.0, 0.0]], dtype=np.float32)
        matrix.flags.writeable = False
        generation = kb.CacheGeneration(
            generation=99,
            embedding_model="test-embed",
            matrix=matrix,
            chunk_ids=(1,),
            document_ids=(document_id,),
            chunk_numbers=(1,),
            start_offsets=(len(prefix),),
            end_offsets=(len(prefix) + len(excerpt),),
            dimension=3,
            row_count=1,
            skipped_corrupt_rows=0,
            built_at="test",
        )

        statements = []
        real_database = kb.database

        from contextlib import contextmanager

        @contextmanager
        def recording_database():
            with real_database() as connection:
                class RecordingConnection:
                    def execute(self, sql, parameters=()):
                        statements.append(" ".join(sql.split()).lower())
                        return connection.execute(sql, parameters)

                yield RecordingConnection()

        with patch.object(kb, "database", recording_database):
            context, used_generation = kb._search_cache(
                "retrieve the selected passage",
                np.asarray([1.0, 0.0, 0.0], dtype=np.float32),
                generation,
                top_k=1,
                min_score=0.1,
            )

        self.assertEqual(used_generation, generation.generation)
        self.assertIn(excerpt, context)
        self.assertNotIn("unused document content", context)
        self.assertTrue(any("substr(extracted_text, ?, ?)" in sql for sql in statements))
        self.assertFalse(any(
            "select id, filename, extracted_text from documents" in sql
            for sql in statements
        ))

    def test_partial_document_chunks_fail_without_replacing_active_generation(self):
        with patch.object(kb, "CHUNK_SIZE", 10), patch.object(kb, "CHUNK_STEP", 10):
            existing_id = self.add_document("Old data.", [1.0, 0.0, 0.0])
            active = kb.rebuild_and_publish_cache("test-embed")

            pending_text = (
                "A second document has several expected chunks but only its "
                "first candidate chunk was committed before the failure."
            )
            pending_id = self.add_document(pending_text)
            vector_blob = np.asarray([0.0, 1.0, 0.0], dtype="<f4").tobytes()

            with kb.database() as db:
                first_spec = kb.build_document_chunk_specs(
                    db, pending_id, pending_text
                )[0]
                db.execute(
                    """
                    INSERT INTO chunks (
                        document_id, chunk_number, start_offset, end_offset,
                        chunk_context, chunk_layout_version, embedding,
                        embedding_model
                    )
                    VALUES (?, 1, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        pending_id,
                        first_spec.start_offset,
                        first_spec.end_offset,
                        first_spec.chunk_context,
                        first_spec.chunk_layout_version,
                        vector_blob,
                        "test-embed",
                    ),
                )

            with self.assertRaisesRegex(ValueError, "missing stored chunk 2"):
                kb.rebuild_and_publish_cache("test-embed")

            self.assertIs(kb.get_active_cache()[0], active)
            self.assertEqual(active.document_ids, (existing_id,))

    def test_import_source_guard_rejects_windows_reparse_points(self):
        from types import SimpleNamespace

        directory_junction = SimpleNamespace(
            st_mode=kb.stat_module.S_IFDIR | 0o755,
            st_file_attributes=0x400,
        )
        regular_file = SimpleNamespace(
            st_mode=kb.stat_module.S_IFREG | 0o644,
            st_file_attributes=0,
        )
        symbolic_link = SimpleNamespace(
            st_mode=kb.stat_module.S_IFLNK | 0o777,
            st_file_attributes=0,
        )

        self.assertTrue(kb._is_link_or_reparse_point(directory_junction))
        self.assertTrue(kb._is_link_or_reparse_point(symbolic_link))
        self.assertFalse(kb._is_link_or_reparse_point(regular_file))

    def test_chunking_rejects_excessive_chunk_count_before_allocating_pieces(self):
        text = "x" * (kb.MAX_CHUNKS_PER_DOCUMENT + kb.CHUNK_SIZE + 1)
        with patch.object(kb, "CHUNK_STEP", 1):
            with self.assertRaisesRegex(ValueError, "per-document limit"):
                kb.split_into_chunks(text)

    def test_chunking_rejects_excessive_text_expansion_before_allocating_pieces(self):
        text = "x" * 20_000
        with patch.object(kb, "CHUNK_SIZE", 8192), patch.object(
            kb, "CHUNK_STEP", 1
        ):
            with self.assertRaisesRegex(ValueError, "maximum expansion ratio"):
                kb.split_into_chunks(text)

    def test_document_backfill_iterates_rows_without_fetching_all_text_at_once(self):
        vector = [1.0, 0.0, 0.0]
        for index in range(3):
            self.add_document(f"Small existing document number {index}.", vector)

        docs_dir = Path(self.temp_dir.name) / "empty-docs"
        docs_dir.mkdir()
        real_connect_db = kb.connect_db
        observed = {"document_cursor": 0, "rows_iterated": 0}

        class IterationOnlyCursor:
            def __init__(self, cursor):
                self.cursor = cursor

            def __iter__(self):
                for row in self.cursor:
                    observed["rows_iterated"] += 1
                    yield row

            def fetchall(self):
                raise AssertionError(
                    "document backfill must not materialise all extracted text"
                )

        class GuardedConnection:
            def __init__(self, connection):
                self.connection = connection

            def execute(self, sql, parameters=()):
                cursor = self.connection.execute(sql, parameters)
                normalized = " ".join(sql.split()).lower()
                if normalized == (
                    "select id, filename, extracted_text from documents order by id"
                ):
                    observed["document_cursor"] += 1
                    return IterationOnlyCursor(cursor)
                return cursor

            def __getattr__(self, name):
                return getattr(self.connection, name)

        def guarded_connect_db(read_only=False):
            return GuardedConnection(real_connect_db(read_only=read_only))

        with patch.object(kb, "DOCS_DIR", docs_dir), patch.object(
            kb, "EMBED_MODEL", "test-embed"
        ), patch.object(kb, "connect_db", side_effect=guarded_connect_db):
            result = kb.import_documents()

        self.assertEqual(result["status"], "unchanged")
        self.assertEqual(result["documents_in_database"], 3)
        self.assertEqual(observed["document_cursor"], 1)
        self.assertEqual(observed["rows_iterated"], 3)

    def test_existing_embedding_blobs_are_streamed_into_staging_without_fetchall(self):
        text = "An existing indexed passage remains valid."
        vector = [1.0, 0.0, 0.0]
        document_id = self.add_document(text, vector)
        expected_queries = {
            "select chunk_number, start_offset, end_offset, chunk_context, chunk_layout_version, embedding from chunks where document_id = ? and embedding_model = ? order by chunk_number": "existing",
        }
        observed = {
            "existing_queries": 0,
            "existing_rows": 0,
        }

        class IterationOnlyCursor:
            def __init__(self, cursor, phase):
                self.cursor = cursor
                self.phase = phase

            def __iter__(self):
                for row in self.cursor:
                    observed[f"{self.phase}_rows"] += 1
                    yield row

            def fetchall(self):
                raise AssertionError(
                    "per-document embedding BLOBs must not be materialised with fetchall"
                )

            def close(self):
                self.cursor.close()

        class GuardedConnection:
            def __init__(self, connection):
                self.connection = connection

            def execute(self, sql, parameters=()):
                cursor = self.connection.execute(sql, parameters)
                normalized = " ".join(sql.split()).lower()
                phase = expected_queries.get(normalized)
                if phase is not None:
                    observed[f"{phase}_queries"] += 1
                    return IterationOnlyCursor(cursor, phase)
                return cursor

        with kb.database() as connection, patch.object(kb, "EMBED_MODEL", "test-embed"):
            result = kb._ensure_document_chunks(
                GuardedConnection(connection),
                document_id,
                "test.txt",
                text,
                "test-embed",
            )

        self.assertEqual(result, (False, 0, 0, 3))
        self.assertEqual(observed["existing_queries"], 1)
        self.assertEqual(observed["existing_rows"], 1)

    def test_import_skips_files_above_the_configured_size_limit(self):
        docs_dir = Path(self.temp_dir.name) / "docs"
        docs_dir.mkdir()
        (docs_dir / "too-large.txt").write_text("x" * 64, encoding="utf-8")

        with patch.object(kb, "DOCS_DIR", docs_dir), patch.object(
            kb, "MAX_DOCUMENT_BYTES", 32
        ), patch.object(kb, "EMBED_MODEL", "test-embed"), patch.object(
            kb, "embed_text", side_effect=AssertionError("oversized files must not be embedded")
        ):
            result = kb.import_documents()

        self.assertEqual(result["skipped_sources"], 1)
        self.assertEqual(result["new_documents"], 0)
        self.assertEqual(result["failed_sources"], 0)
        with kb.database() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM documents").fetchone()[0], 0)

    def test_import_skips_symlink_files_and_directories_outside_source_root(self):
        docs_dir = Path(self.temp_dir.name) / "docs"
        outside_dir = Path(self.temp_dir.name) / "outside"
        docs_dir.mkdir()
        outside_dir.mkdir()
        (outside_dir / "secret.txt").write_text(
            "This content is outside the configured import root.", encoding="utf-8"
        )
        (docs_dir / "local.txt").write_text(
            "This regular file is inside the configured import root.", encoding="utf-8"
        )

        try:
            (docs_dir / "linked-file.txt").symlink_to(outside_dir / "secret.txt")
            (docs_dir / "linked-directory").symlink_to(
                outside_dir, target_is_directory=True
            )
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"Symbolic links are unavailable in this test environment: {exc}")

        vector = np.asarray([1.0, 0.0, 0.0], dtype=np.float32)
        with patch.object(kb, "DOCS_DIR", docs_dir), patch.object(
            kb, "EMBED_MODEL", "test-embed"
        ), patch.object(kb, "embed_text", return_value=vector):
            result = kb.import_documents()

        self.assertEqual(result["new_documents"], 1)
        self.assertEqual(result["skipped_sources"], 2)
        self.assertEqual(result["database"], kb.DATABASE_FILE.name)
        self.assertNotIn(str(kb.DATABASE_FILE.parent), result["database"])
        with kb.database() as db:
            stored_texts = {
                row["extracted_text"]
                for row in db.execute("SELECT extracted_text FROM documents")
            }
        self.assertEqual(
            stored_texts,
            {"This regular file is inside the configured import root."},
        )

    def test_reindex_detects_changed_content_with_same_size_and_timestamp(self):
        docs_dir = Path(self.temp_dir.name) / "docs"
        docs_dir.mkdir()
        source = docs_dir / "same.txt"
        original_text = "First version of a small knowledge note."
        changed_text = "Other version of a small knowledge note."
        self.assertEqual(len(original_text), len(changed_text))
        source.write_text(original_text, encoding="utf-8")
        original_stat = source.stat()

        from unittest.mock import patch

        vector = np.asarray([1.0, 0.0, 0.0], dtype=np.float32)
        with patch.object(kb, "DOCS_DIR", docs_dir), patch.object(
            kb, "EMBED_MODEL", "test-embed"
        ), patch.object(kb, "embed_text", return_value=vector):
            first = kb.import_documents()
            self.assertEqual(first["new_documents"], 1)

            source.write_text(changed_text, encoding="utf-8")
            os.utime(
                source,
                ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns),
            )
            second = kb.import_documents()

        self.assertEqual(second["new_documents"], 1)
        self.assertEqual(second["documents_in_database"], 2)
        self.assertEqual(second["searchable_chunks"], 2)

        with kb.database() as db:
            stored_texts = {
                row["extracted_text"]
                for row in db.execute("SELECT extracted_text FROM documents")
            }
        self.assertEqual(stored_texts, {original_text, changed_text})

    def test_mixed_embedding_dimensions_fail_cache_generation(self):
        self.add_document("First passage with a three-value vector.", [1.0, 0.0, 0.0])
        self.add_document("Second passage with a four-value vector.", [1.0, 0.0, 0.0, 0.0])

        with self.assertRaisesRegex(ValueError, "Mixed embedding dimensions"):
            kb.rebuild_and_publish_cache("test-embed")

        self.assertIsNone(kb.get_active_cache()[0])

    def test_missing_source_file_never_deletes_imported_knowledge(self):
        docs_dir = Path(self.temp_dir.name) / "docs"
        docs_dir.mkdir()
        source = docs_dir / "retained.txt"
        source.write_text("This knowledge must survive source removal.", encoding="utf-8")

        from unittest.mock import patch

        vector = np.asarray([1.0, 0.0, 0.0], dtype=np.float32)
        with patch.object(kb, "DOCS_DIR", docs_dir), patch.object(
            kb, "EMBED_MODEL", "test-embed"
        ), patch.object(kb, "embed_text", return_value=vector):
            imported = kb.import_documents()
            self.assertEqual(imported["new_documents"], 1)
            source.unlink()
            after_removal = kb.import_documents()

        self.assertEqual(after_removal["documents_in_database"], 1)
        self.assertEqual(after_removal["searchable_chunks"], 1)
        with kb.database() as db:
            row = db.execute(
                "SELECT extracted_text FROM documents"
            ).fetchone()
        self.assertEqual(row["extracted_text"], "This knowledge must survive source removal.")

    def test_embedding_model_switch_backfills_sqlite_without_sources_and_preserves_old_vectors(self):
        docs_dir = Path(self.temp_dir.name) / "docs"
        docs_dir.mkdir()
        source = docs_dir / "model-switch.txt"
        source.write_text(
            "Knowledge must survive an embedding model change and source removal.",
            encoding="utf-8",
        )

        first_vector = np.asarray([1.0, 0.0, 0.0], dtype=np.float32)
        second_vector = np.asarray([0.0, 1.0, 0.0], dtype=np.float32)

        with patch.object(kb, "DOCS_DIR", docs_dir), patch.object(
            kb, "EMBED_MODEL", "embedding-model-a"
        ), patch.object(kb, "embed_text", return_value=first_vector):
            first = kb.import_documents()

        self.assertEqual(first["new_documents"], 1)
        self.assertEqual(first["searchable_chunks"], 1)
        source.unlink()

        with patch.object(kb, "DOCS_DIR", docs_dir), patch.object(
            kb, "EMBED_MODEL", "embedding-model-b"
        ), patch.object(kb, "embed_text", return_value=second_vector):
            switched = kb.import_documents()
            self.assertEqual(switched["new_documents"], 0)
            self.assertEqual(switched["backfilled_documents"], 1)
            self.assertEqual(switched["backfilled_chunks"], 1)
            self.assertEqual(switched["documents_in_database"], 1)
            self.assertEqual(switched["searchable_chunks"], 1)
            generation = kb.rebuild_and_publish_cache("embedding-model-b")

        self.assertEqual(generation.embedding_model, "embedding-model-b")
        self.assertEqual(generation.row_count, 1)
        with kb.database() as db:
            counts = {
                row["embedding_model"]: int(row["count"])
                for row in db.execute(
                    "SELECT embedding_model, COUNT(*) AS count "
                    "FROM chunks GROUP BY embedding_model"
                )
            }
            document = db.execute(
                "SELECT extracted_text FROM documents"
            ).fetchone()

        self.assertEqual(counts, {"embedding-model-a": 1, "embedding-model-b": 1})
        self.assertEqual(
            document["extracted_text"],
            "Knowledge must survive an embedding model change and source removal.",
        )

    def test_embedding_provider_switch_with_same_model_uses_distinct_persistent_identity(self):
        docs_dir = Path(self.temp_dir.name) / "docs"
        docs_dir.mkdir()
        source = docs_dir / "provider-switch.txt"
        source.write_text(
            "Provider identity must prevent reuse of another service's vectors.",
            encoding="utf-8",
        )

        first_vector = np.asarray([1.0, 0.0, 0.0], dtype=np.float32)
        second_vector = np.asarray([0.0, 1.0, 0.0], dtype=np.float32)
        legacy_adapter = kb.embedding_adapters.get_adapter("ollama_legacy")
        openai_adapter = kb.embedding_adapters.get_adapter("openai_compatible")

        with (
            patch.object(kb, "DOCS_DIR", docs_dir),
            patch.object(kb, "EMBEDDING_ADAPTER", legacy_adapter),
            patch.object(kb, "EMBEDDING_BASE_URL", kb.OLLAMA_URL),
            patch.object(kb, "EMBED_MODEL", "shared-model"),
            patch.object(kb, "embed_text", return_value=first_vector),
        ):
            legacy_identity = kb._current_embedding_identity()
            first = kb.import_documents()

        self.assertEqual(first["new_documents"], 1)
        self.assertEqual(first["searchable_chunks"], 1)
        source.unlink()

        with (
            patch.object(kb, "DOCS_DIR", docs_dir),
            patch.object(kb, "EMBEDDING_ADAPTER", openai_adapter),
            patch.object(kb, "EMBEDDING_BASE_URL", "https://embeddings.example/v1"),
            patch.object(kb, "EMBED_MODEL", "shared-model"),
            patch.object(kb, "embed_text", return_value=second_vector),
        ):
            openai_identity = kb._current_embedding_identity()
            self.assertNotEqual(legacy_identity, openai_identity)
            switched = kb.import_documents()
            self.assertEqual(switched["new_documents"], 0)
            self.assertEqual(switched["backfilled_documents"], 1)
            self.assertEqual(switched["backfilled_chunks"], 1)
            self.assertEqual(switched["searchable_chunks"], 1)

            generation = kb.rebuild_and_publish_cache()
            health = kb.health()

        self.assertEqual(generation.embedding_model, openai_identity)
        self.assertEqual(generation.embedding_identity, openai_identity)
        self.assertEqual(generation.row_count, 1)
        self.assertEqual(health["configured_embed_model"], "shared-model")
        self.assertEqual(health["configured_embedding_identity"], openai_identity)
        self.assertEqual(health["cache_embedding_identity"], openai_identity)
        with kb.database() as db:
            counts = {
                row["embedding_model"]: int(row["count"])
                for row in db.execute(
                    "SELECT embedding_model, COUNT(*) AS count "
                    "FROM chunks GROUP BY embedding_model"
                )
            }
            document = db.execute(
                "SELECT extracted_text FROM documents"
            ).fetchone()

        self.assertEqual(counts, {legacy_identity: 1, openai_identity: 1})
        self.assertEqual(
            document["extracted_text"],
            "Provider identity must prevent reuse of another service's vectors.",
        )

    def test_orphaned_chunk_fails_cache_generation(self):
        # sqlite3.Connection's context manager commits/rolls back but does
        # not close the connection. Explicitly close it so Windows can remove
        # the temporary database during tearDown.
        db = sqlite3.connect(kb.DATABASE_FILE)
        try:
            db.execute(
                """
                INSERT INTO chunks
                    (document_id, chunk_number, start_offset, end_offset,
                     embedding, embedding_model)
                VALUES (999, 1, 0, 10, ?, ?)
                """,
                (np.asarray([1.0, 0.0, 0.0], dtype="<f4").tobytes(), "test-embed"),
            )
            db.commit()
        finally:
            db.close()

        with self.assertRaisesRegex(ValueError, "orphaned chunk"):
            kb.rebuild_and_publish_cache("test-embed")

        self.assertIsNone(kb.get_active_cache()[0])

    def test_wrong_chunk_offsets_fail_without_replacing_active_generation(self):
        document_id = self.add_document(
            "A passage with valid embedding metadata.", [1.0, 0.0, 0.0]
        )
        active = kb.rebuild_and_publish_cache("test-embed")

        with kb.database() as db:
            db.execute(
                """
                UPDATE chunks
                SET start_offset = start_offset + 1
                WHERE document_id = ? AND embedding_model = ?
                """,
                (document_id, "test-embed"),
            )

        with self.assertRaisesRegex(ValueError, "chunk metadata mismatch"):
            kb.rebuild_and_publish_cache("test-embed")

        self.assertIs(kb.get_active_cache()[0], active)

    def test_partial_reindex_keeps_old_cache_and_reports_degraded(self):
        self.add_document("A passage already searchable before reindex.", [1.0, 0.0, 0.0])
        active = kb.rebuild_and_publish_cache("test-embed")
        partial_result = {
            "status": "partial",
            "new_documents": 0,
            "backfilled_documents": 0,
            "backfilled_chunks": 0,
            "duplicate_contents": 0,
            "unchanged_sources": 0,
            "skipped_sources": 0,
            "failed_sources": 1,
            "source_failures": 0,
            "indexing_failures": 1,
            "documents_in_database": 1,
            "searchable_chunks": 1,
            "database": str(kb.DATABASE_FILE),
        }

        from unittest.mock import patch

        with patch.object(kb, "import_documents", return_value=partial_result):
            response = kb.reindex()

        payload = json.loads(response.body)
        self.assertIs(kb.get_active_cache()[0], active)
        self.assertTrue(payload["cache_dirty"])
        self.assertFalse(payload["cache_ready"])
        self.assertEqual(payload["cache_readiness"], "degraded")

    def test_source_extraction_failure_does_not_dirty_valid_cache(self):
        self.add_document("Existing indexed knowledge remains valid.", [1.0, 0.0, 0.0])
        active = kb.rebuild_and_publish_cache("test-embed")
        docs_dir = Path(self.temp_dir.name) / "docs"
        docs_dir.mkdir()
        (docs_dir / "unreadable.txt").write_text(
            "This source will fail extraction.", encoding="utf-8"
        )

        from unittest.mock import patch

        with patch.object(kb, "DOCS_DIR", docs_dir), patch.object(
            kb, "EMBED_MODEL", "test-embed"
        ), patch.object(
            kb, "extract_file_result", side_effect=OSError("simulated read failure")
        ):
            response = kb.reindex()

        payload = json.loads(response.body)
        self.assertEqual(payload["status"], "error")
        self.assertEqual(payload["source_failures"], 1)
        self.assertEqual(payload["indexing_failures"], 0)
        self.assertIs(kb.get_active_cache()[0], active)
        self.assertFalse(payload["cache_dirty"])
        self.assertTrue(payload["cache_ready"])
        self.assertEqual(payload["cache_readiness"], "ready")

    def test_valid_import_is_published_despite_unrelated_source_failure(self):
        self.add_document("Existing searchable knowledge.", [1.0, 0.0, 0.0])
        active = kb.rebuild_and_publish_cache("test-embed")
        docs_dir = Path(self.temp_dir.name) / "docs"
        docs_dir.mkdir()
        (docs_dir / "good.txt").write_text(
            "A valid new document should become searchable.", encoding="utf-8"
        )
        (docs_dir / "bad.txt").write_text(
            "This source will fail extraction.", encoding="utf-8"
        )

        from unittest.mock import patch

        original_extract = kb.extract_file_result

        def extract_with_one_failure(path):
            if path.name == "bad.txt":
                raise OSError("simulated read failure")
            return original_extract(path)

        vector = np.asarray([0.0, 1.0, 0.0], dtype=np.float32)
        with patch.object(kb, "DOCS_DIR", docs_dir), patch.object(
            kb, "EMBED_MODEL", "test-embed"
        ), patch.object(
            kb, "extract_file_result", side_effect=extract_with_one_failure
        ), patch.object(kb, "embed_text", return_value=vector):
            response = kb.reindex()

        payload = json.loads(response.body)
        self.assertEqual(payload["status"], "partial")
        self.assertEqual(payload["source_failures"], 1)
        self.assertEqual(payload["indexing_failures"], 0)
        self.assertTrue(payload["cache_published"])
        self.assertTrue(payload["cache_ready"])
        self.assertFalse(payload["cache_dirty"])
        self.assertEqual(payload["cache_readiness"], "ready")
        self.assertIsNot(kb.get_active_cache()[0], active)
        self.assertEqual(kb.get_active_cache()[0].row_count, 2)

    def test_partial_embedding_failure_keeps_cache_degraded_until_repaired(self):
        self.add_document("Previously searchable knowledge remains available.", [1.0, 0.0, 0.0])
        active = kb.rebuild_and_publish_cache("test-embed")
        docs_dir = Path(self.temp_dir.name) / "docs"
        docs_dir.mkdir()
        (docs_dir / "new-note.txt").write_text(
            "A newly registered document whose embedding will fail.", encoding="utf-8"
        )

        from unittest.mock import patch

        with patch.object(kb, "DOCS_DIR", docs_dir), patch.object(
            kb, "EMBED_MODEL", "test-embed"
        ), patch.object(
            kb, "embed_text", side_effect=RuntimeError("simulated embedding failure")
        ):
            response = kb.reindex()

        payload = json.loads(response.body)
        self.assertEqual(payload["status"], "partial")
        self.assertEqual(payload["source_failures"], 0)
        self.assertGreater(payload["indexing_failures"], 0)
        self.assertIs(kb.get_active_cache()[0], active)
        self.assertTrue(payload["cache_dirty"])
        self.assertFalse(payload["cache_ready"])
        self.assertEqual(payload["cache_readiness"], "degraded")

    def test_concurrent_reindex_is_rejected_without_waiting(self):
        self.assertTrue(kb._ingest_lock.acquire(blocking=False))
        try:
            response = kb.reindex()
        finally:
            kb._ingest_lock.release()

        self.assertEqual(response.status_code, 409)
        payload = json.loads(response.body)
        self.assertEqual(payload["status"], "busy")
        self.assertIsNone(payload["cache_generation"])

    def test_cache_build_stays_degraded_if_database_changes_during_snapshot(self):
        self.add_document("The first searchable passage.", [1.0, 0.0, 0.0])

        snapshot_started = threading.Event()
        allow_build_to_continue = threading.Event()
        original_decode = kb.decode_and_normalize_blob
        decode_calls = 0
        decode_lock = threading.Lock()
        build_errors = []

        def pause_after_snapshot_is_established(*args, **kwargs):
            nonlocal decode_calls
            with decode_lock:
                decode_calls += 1
                should_pause = decode_calls == 1
            if should_pause:
                snapshot_started.set()
                if not allow_build_to_continue.wait(timeout=5.0):
                    raise TimeoutError("test did not release cache builder")
            return original_decode(*args, **kwargs)

        def build_cache():
            try:
                kb.rebuild_and_publish_cache("test-embed")
            except Exception as exc:
                build_errors.append(exc)

        with patch.object(
            kb, "decode_and_normalize_blob", side_effect=pause_after_snapshot_is_established
        ):
            worker = threading.Thread(target=build_cache, daemon=True)
            worker.start()
            try:
                self.assertTrue(snapshot_started.wait(timeout=2.0))
                # This committed write happens after the builder established its
                # WAL read snapshot. It must not be hidden by the old publication.
                concurrent_text = "A second passage committed during cache construction."
                concurrent_digest = hashlib.sha256(
                    concurrent_text.encode("utf-8")
                ).hexdigest()
                db = kb.connect_db()
                try:
                    cursor = db.execute(
                        "INSERT INTO documents (content_hash, filename, extracted_text) "
                        "VALUES (?, ?, ?)",
                        (concurrent_digest, "concurrent.txt", concurrent_text),
                    )
                    concurrent_document_id = int(cursor.lastrowid)
                    start, end, _piece = kb.split_into_chunks(concurrent_text)[0]
                    db.execute(
                        """
                        INSERT INTO chunks
                            (document_id, chunk_number, start_offset, end_offset,
                             embedding, embedding_model)
                        VALUES (?, 1, ?, ?, ?, ?)
                        """,
                        (
                            concurrent_document_id,
                            start,
                            end,
                            np.asarray([0.0, 1.0, 0.0], dtype="<f4").tobytes(),
                            "test-embed",
                        ),
                    )
                    kb.commit_database_change(db, "Concurrent test write committed.")
                finally:
                    db.close()
            finally:
                allow_build_to_continue.set()
                worker.join(timeout=5.0)

        self.assertFalse(worker.is_alive(), "cache builder did not finish")
        self.assertEqual(build_errors, [])
        active, dirty, error = kb.get_active_cache()
        self.assertIsNotNone(active)
        self.assertEqual(active.row_count, 1)
        self.assertTrue(dirty)
        self.assertIn("changed while the cache was being built", error)

        rebuilt = kb.rebuild_and_publish_cache("test-embed")
        self.assertEqual(rebuilt.row_count, 2)
        self.assertFalse(kb.get_active_cache()[1])

    def test_shutdown_during_cache_build_prevents_generation_publication(self):
        self.add_document("A stable passage during shutdown.", [1.0, 0.0, 0.0])
        original_generation = kb.rebuild_and_publish_cache("test-embed")

        snapshot_started = threading.Event()
        allow_build_to_continue = threading.Event()
        original_decode = kb.decode_and_normalize_blob
        errors = []

        def pause_builder(*args, **kwargs):
            snapshot_started.set()
            if not allow_build_to_continue.wait(timeout=5.0):
                raise TimeoutError("test did not release cache builder")
            return original_decode(*args, **kwargs)

        def build_cache():
            try:
                kb.rebuild_and_publish_cache("test-embed")
            except Exception as exc:
                errors.append(exc)

        kb._shutdown_event.clear()
        try:
            with patch.object(kb, "decode_and_normalize_blob", side_effect=pause_builder):
                worker = threading.Thread(target=build_cache, daemon=True)
                worker.start()
                try:
                    self.assertTrue(snapshot_started.wait(timeout=2.0))
                    kb._shutdown_event.set()
                finally:
                    allow_build_to_continue.set()
                    worker.join(timeout=5.0)

            self.assertFalse(worker.is_alive(), "cache builder did not stop")
            self.assertEqual(len(errors), 1)
            self.assertIsInstance(errors[0], kb.ServiceShuttingDown)
            active, dirty, _error = kb.get_active_cache()
            self.assertIs(active, original_generation)
            self.assertFalse(dirty)
        finally:
            kb._shutdown_event.clear()

    def test_reindex_cache_rebuild_error_is_sanitized_in_json_response(self):
        private_error = r"Cache rebuild failed for C:\Users\private-user\secret.sqlite3"

        with patch.object(
            kb,
            "import_documents",
            return_value={"status": "unchanged", "indexing_failures": 0},
        ), patch.object(
            kb,
            "get_active_cache",
            side_effect=[
                (None, False, None),
                (None, True, private_error),
            ],
        ), patch.object(
            kb,
            "rebuild_and_publish_cache",
            side_effect=RuntimeError(private_error),
        ):
            response = kb.reindex()

        payload = json.loads(response.body)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            payload["cache_error"],
            "Cache is not ready; see local LanternKB logs for details.",
        )
        self.assertNotIn(private_error, str(payload))
        self.assertNotIn("private-user", str(payload))

    def test_reindex_unhandled_import_error_is_sanitized_and_keeps_502(self):
        private_error = r"Permission denied: C:\Users\private-user\secret.txt"

        with patch.object(
            kb, "import_documents", side_effect=OSError(private_error)
        ):
            with self.assertRaises(kb.HTTPException) as raised:
                kb.reindex()

        self.assertEqual(raised.exception.status_code, 502)
        self.assertEqual(
            raised.exception.detail,
            "Import failed; see local LanternKB logs for details.",
        )
        self.assertNotIn(private_error, raised.exception.detail)
        self.assertNotIn("private-user", raised.exception.detail)

    def test_health_hides_absolute_database_path_and_raw_cache_error(self):
        private_path = r"C:\Users\private-user\private-folder\secret.sqlite3"
        private_error = r"Could not load source C:\Users\private-user\private-folder\secret.txt"

        with patch.object(
            kb, "get_active_cache", return_value=(None, True, private_error)
        ):
            health = kb.health()

        self.assertEqual(health["database"], kb.DATABASE_FILE.name)
        self.assertNotIn("private-user", health["database"])
        self.assertEqual(
            health["cache_error"],
            "Cache is not ready; see local LanternKB logs for details.",
        )
        self.assertNotIn(private_path, str(health))
        self.assertNotIn(private_error, str(health))
        self.assertEqual(health["status"], "ok")
        self.assertEqual(health["readiness"], "degraded")
        self.assertFalse(health["cache_ready"])

    def test_health_reports_vector_cache_memory_estimate(self):
        self.add_document("A passage used for the cache memory estimate.", [1.0, 0.0, 0.0])
        generation = kb.rebuild_and_publish_cache("test-embed")

        with patch.object(kb, "EMBED_MODEL", "test-embed"):
            health = kb.health()

        self.assertEqual(health["cache_matrix_bytes"], generation.matrix.nbytes)
        self.assertEqual(
            health["cache_estimated_bytes"],
            generation.matrix.nbytes
            + generation.row_count * kb.CACHE_METADATA_ESTIMATE_BYTES_PER_ROW,
        )
        self.assertEqual(health["cache_memory_limit_bytes"], kb.CACHE_MEMORY_LIMIT_BYTES)

    def test_cache_budget_rejects_before_matrix_allocation_and_keeps_active_generation(self):
        self.add_document("A passage for the cache budget check.", [1.0, 0.0, 0.0])
        active = kb.rebuild_and_publish_cache("test-embed")
        estimate = (
            active.matrix.nbytes
            + active.row_count * kb.CACHE_METADATA_ESTIMATE_BYTES_PER_ROW
        )

        with patch.object(kb, "CACHE_MEMORY_LIMIT_BYTES", estimate - 1), patch.object(
            kb.np, "empty", side_effect=AssertionError("matrix allocation must be rejected")
        ):
            with self.assertRaisesRegex(ValueError, "exceeds retrieval.max_cache_mb"):
                kb.rebuild_and_publish_cache("test-embed")

        self.assertIs(kb.get_active_cache()[0], active)
        self.assertFalse(kb.get_active_cache()[1])

    def test_cache_rebuild_respects_live_available_system_ram_before_allocation(self):
        self.add_document("A passage for the live memory headroom guard.", [1.0, 0.0, 0.0])
        active = kb.rebuild_and_publish_cache("test-embed")
        estimated_new_bytes = (
            active.matrix.nbytes
            + active.row_count * kb.CACHE_METADATA_ESTIMATE_BYTES_PER_ROW
        )
        insufficient_available = (
            estimated_new_bytes + kb.CACHE_BUILD_MIN_FREE_RAM_BYTES - 1
        )
        fake_metrics = {
            "system_memory_available": True,
            "system_ram_available_bytes": insufficient_available,
        }

        with patch.object(
            kb, "_get_process_memory_metrics", return_value=fake_metrics
        ), patch.object(
            kb.np, "empty",
            side_effect=AssertionError("cache allocation must be blocked by RAM headroom"),
        ):
            with self.assertRaisesRegex(ValueError, "Not enough available system RAM"):
                kb.rebuild_and_publish_cache("test-embed")

        self.assertIs(kb.get_active_cache()[0], active)
        self.assertFalse(kb.get_active_cache()[1])

    def test_cache_rebuild_continues_when_system_memory_metrics_are_unavailable(self):
        self.add_document("A passage for unavailable system memory telemetry.", [1.0, 0.0, 0.0])
        with patch.object(
            kb, "_get_process_memory_metrics",
            return_value={"system_memory_available": False, "system_ram_available_bytes": None},
        ):
            generation = kb.rebuild_and_publish_cache("test-embed")

        self.assertEqual(generation.row_count, 1)
        self.assertEqual(generation.embedding_model, "test-embed")

    def test_health_reports_degraded_when_cache_is_dirty(self):
        self.add_document("A searchable health-check passage.", [1.0, 0.0, 0.0])
        kb.rebuild_and_publish_cache("test-embed")
        kb.mark_cache_dirty("test-only stale state")

        from unittest.mock import patch

        with patch.object(kb, "EMBED_MODEL", "test-embed"):
            health = kb.health()

        self.assertEqual(health["status"], "ok")
        self.assertEqual(health["readiness"], "degraded")
        self.assertFalse(health["cache_ready"])
        self.assertTrue(health["cache_dirty"])

    def test_oversized_stored_embedding_blob_is_rejected_before_numpy_copy(self):
        blob = b"\0" * (kb.MAX_EMBEDDING_DIMENSION * 4 + 4)
        with patch.object(
            kb.np,
            "frombuffer",
            side_effect=AssertionError("oversized embedding must be rejected before copying"),
        ):
            result = kb.decode_and_normalize_blob(
                blob, None, "oversized", document_id=1
            )

        self.assertIsNone(result)

    def test_corrupt_vector_fails_generation(self):
        text = "A document with a corrupt vector."
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        with kb.database() as db:
            cursor = db.execute(
                "INSERT INTO documents (content_hash, filename, extracted_text) "
                "VALUES (?, ?, ?)",
                (digest, "corrupt.txt", text),
            )
            document_id = int(cursor.lastrowid)
            start, end, _piece = kb.split_into_chunks(text)[0]
            db.execute(
                """
                INSERT INTO chunks
                    (document_id, chunk_number, start_offset, end_offset,
                     embedding, embedding_model)
                VALUES (?, 1, ?, ?, ?, ?)
                """,
                (document_id, start, end, b"bad", "test-embed"),
            )

        with self.assertRaisesRegex(ValueError, "No valid embeddings"):
            kb.rebuild_and_publish_cache("test-embed")


    def test_retrieval_uses_cache_without_running_ingestion(self):
        self.add_document("The answer is stored in this local passage.", [1.0, 0.0, 0.0])
        generation = kb.rebuild_and_publish_cache("test-embed")

        from unittest.mock import patch

        with patch.object(kb, "EMBED_MODEL", "test-embed"), patch.object(
            kb, "embed_text", return_value=np.asarray([1.0, 0.0, 0.0], dtype=np.float32)
        ), patch.object(
            kb, "import_documents", side_effect=AssertionError("chat must not ingest")
        ):
            context, generation_used = kb.retrieve(
                "where is the answer stored", top_k=1, min_score=0.1
            )

        self.assertIn("The answer is stored in this local passage.", context)
        self.assertEqual(generation_used, generation.generation)

    def test_async_retrieval_uses_cancellable_query_embedding(self):
        self.add_document(
            "The async retrieval path must return this stored answer.",
            [1.0, 0.0, 0.0],
        )
        generation = kb.rebuild_and_publish_cache("test-embed")

        async def run():
            with patch.object(kb, "EMBED_MODEL", "test-embed"), patch.object(
                kb,
                "embed_text_async",
                new=AsyncMock(return_value=np.asarray([1.0, 0.0, 0.0], dtype=np.float32)),
            ) as async_embed, patch.object(
                kb,
                "embed_text",
                side_effect=AssertionError("async chat retrieval must not use Requests"),
            ):
                context, used_generation = await kb.retrieve_async(
                    "where is the async retrieval answer", client=object()
                )
            async_embed.assert_awaited_once()
            self.assertIn("The async retrieval path must return this stored answer.", context)
            self.assertEqual(used_generation, generation.generation)

        asyncio.run(run())

    def test_reindex_prunes_obsolete_chunks_after_chunking_config_change(self):
        docs_dir = Path(self.temp_dir.name) / "docs"
        docs_dir.mkdir()
        source = docs_dir / "chunked.txt"
        source.write_text("0123456789abcdefghijKLMNO", encoding="utf-8")
        vector = np.asarray([1.0, 0.0, 0.0], dtype=np.float32)

        with patch.object(kb, "DOCS_DIR", docs_dir), patch.object(
            kb, "EMBED_MODEL", "test-embed"
        ), patch.object(kb, "embed_text", return_value=vector), patch.object(
            kb, "CHUNK_SIZE", 10
        ), patch.object(kb, "CHUNK_STEP", 10):
            first = kb.import_documents()
            self.assertEqual(first["searchable_chunks"], 3)

        with patch.object(kb, "DOCS_DIR", docs_dir), patch.object(
            kb, "EMBED_MODEL", "test-embed"
        ), patch.object(kb, "embed_text", return_value=vector), patch.object(
            kb, "CHUNK_SIZE", 15
        ), patch.object(kb, "CHUNK_STEP", 15):
            second = kb.import_documents()
            self.assertEqual(second["searchable_chunks"], 2)
            generation = kb.rebuild_and_publish_cache("test-embed")

        self.assertEqual(generation.row_count, 2)
        with kb.database() as db:
            rows = db.execute(
                "SELECT chunk_number FROM chunks WHERE embedding_model = ? "
                "ORDER BY chunk_number",
                ("test-embed",),
            ).fetchall()
        self.assertEqual([int(row["chunk_number"]) for row in rows], [1, 2])

        with kb.database() as db:
            document = db.execute(
                "SELECT extracted_text FROM documents"
            ).fetchone()
        self.assertEqual(document["extracted_text"], "0123456789abcdefghijKLMNO")

    def test_failed_rechunk_keeps_obsolete_rows_until_replacement_is_complete(self):
        docs_dir = Path(self.temp_dir.name) / "docs"
        docs_dir.mkdir()
        source = docs_dir / "chunked.txt"
        source.write_text("0123456789abcdefghijKLMNO", encoding="utf-8")
        vector = np.asarray([1.0, 0.0, 0.0], dtype=np.float32)

        with patch.object(kb, "DOCS_DIR", docs_dir), patch.object(
            kb, "EMBED_MODEL", "test-embed"
        ), patch.object(kb, "embed_text", return_value=vector), patch.object(
            kb, "CHUNK_SIZE", 10
        ), patch.object(kb, "CHUNK_STEP", 10):
            kb.import_documents()

        with patch.object(kb, "DOCS_DIR", docs_dir), patch.object(
            kb, "EMBED_MODEL", "test-embed"
        ), patch.object(
            kb, "embed_text", side_effect=[RuntimeError("temporary embedding failure"), vector]
        ), patch.object(kb, "CHUNK_SIZE", 15), patch.object(kb, "CHUNK_STEP", 15):
            result = kb.import_documents()

        self.assertGreater(result["failed_sources"], 0)
        with kb.database() as db:
            rows = db.execute(
                "SELECT chunk_number FROM chunks WHERE embedding_model = ? "
                "ORDER BY chunk_number",
                ("test-embed",),
            ).fetchall()
        self.assertEqual([int(row["chunk_number"]) for row in rows], [1, 2, 3])

    def test_empty_database_publishes_explicit_empty_generation(self):
        generation = kb.rebuild_and_publish_cache("test-embed")

        self.assertEqual(generation.row_count, 0)
        self.assertEqual(generation.dimension, 0)
        self.assertEqual(generation.matrix.shape, (0, 0))
        self.assertFalse(generation.matrix.flags.writeable)

    def test_unindexed_new_document_does_not_hide_existing_searchable_cache(self):
        existing_id = self.add_document(
            "Previously imported knowledge remains searchable during recovery.",
            [1.0, 0.0, 0.0],
        )
        pending_text = (
            "This newly imported document has canonical text in SQLite but has "
            "not yet committed its first complete chunk generation. "
        ) * 5
        pending_id = self.add_document(pending_text)

        with patch.object(kb, "EMBED_MODEL", "test-embed"), patch.object(
            kb, "CHUNK_SIZE", 100
        ), patch.object(kb, "CHUNK_STEP", 100):
            generation = kb.rebuild_and_publish_cache("test-embed")
            self.assertEqual(generation.row_count, 1)
            self.assertEqual(generation.document_ids, (existing_id,))
            health_before_repair = kb.health()
            self.assertTrue(health_before_repair["cache_ready"])
            self.assertEqual(health_before_repair["cached_rows"], 1)
            self.assertEqual(health_before_repair["documents_without_chunks"], 1)
            self.assertEqual(health_before_repair["readiness"], "degraded")

            with patch.object(
                kb, "embed_text",
                return_value=np.asarray([0.0, 1.0, 0.0], dtype=np.float32),
            ), patch.object(kb, "EMBED_COMMIT_BATCH_SIZE", 1):
                with kb.database() as db:
                    row = db.execute(
                        "SELECT filename, extracted_text FROM documents WHERE id = ?",
                        (pending_id,),
                    ).fetchone()
                    kb._ensure_document_chunks(
                        db,
                        pending_id,
                        str(row["filename"]),
                        str(row["extracted_text"]),
                        "test-embed",
                    )

            repaired_generation = kb.rebuild_and_publish_cache("test-embed")
            self.assertGreater(repaired_generation.row_count, generation.row_count)
            health_after_repair = kb.health()
            self.assertTrue(health_after_repair["cache_ready"])
            self.assertEqual(health_after_repair["documents_without_chunks"], 0)
            self.assertEqual(health_after_repair["readiness"], "ready")


    def test_restart_discards_incomplete_staging_and_preserves_active_chunk_set(self):
        docs_dir = Path(self.temp_dir.name) / "docs"
        docs_dir.mkdir()
        source = docs_dir / "interrupted.txt"
        source.write_text("0123456789abcdefghijKLMNO", encoding="utf-8")
        vector = np.asarray([1.0, 0.0, 0.0], dtype=np.float32)

        with patch.object(kb, "DOCS_DIR", docs_dir), patch.object(
            kb, "EMBED_MODEL", "test-embed"
        ), patch.object(kb, "CHUNK_SIZE", 10), patch.object(
            kb, "CHUNK_STEP", 10
        ), patch.object(kb, "EMBED_COMMIT_BATCH_SIZE", 1), patch.object(
            kb, "embed_text",
            side_effect=[vector, RuntimeError("simulated interruption"), RuntimeError("simulated interruption")],
        ):
            interrupted = kb.reindex()

        interrupted_payload = json.loads(interrupted.body)
        self.assertEqual(interrupted_payload["status"], "partial")
        self.assertGreater(interrupted_payload["indexing_failures"], 0)
        self.assertTrue(interrupted_payload["cache_dirty"])
        with kb.database() as db:
            live_chunks = db.execute(
                "SELECT COUNT(*) FROM chunks WHERE embedding_model = ?",
                ("test-embed",),
            ).fetchone()[0]
            staged_chunks = db.execute(
                "SELECT COUNT(*) FROM chunk_rebuild_staging"
            ).fetchone()[0]
        self.assertEqual(live_chunks, 0)
        self.assertEqual(staged_chunks, 0)

        # The source may disappear immediately after a failed rebuild. SQLite
        # still retains the document text; the next process can repair indexing.
        source.unlink()
        kb._cache_state = kb.CacheRuntimeState()
        kb.initialise_database()
        with self.assertRaisesRegex(ValueError, "missing stored chunk 1"):
            kb.rebuild_and_publish_cache("test-embed")
        self.assertIsNone(kb.get_active_cache()[0])

        # A later reindex rebuilds every chunk from the canonical text in SQLite.
        with patch.object(kb, "DOCS_DIR", docs_dir), patch.object(
            kb, "EMBED_MODEL", "test-embed"
        ), patch.object(kb, "CHUNK_SIZE", 10), patch.object(
            kb, "CHUNK_STEP", 10
        ), patch.object(kb, "EMBED_COMMIT_BATCH_SIZE", 1), patch.object(
            kb, "embed_text", return_value=vector
        ) as embed:
            repaired = kb.reindex()

        repaired_payload = json.loads(repaired.body)
        self.assertEqual(repaired_payload["indexing_failures"], 0)
        self.assertTrue(repaired_payload["cache_published"])
        self.assertTrue(repaired_payload["cache_ready"])
        self.assertFalse(repaired_payload["cache_dirty"])
        self.assertEqual(embed.call_count, 3)
        generation = kb.get_active_cache()[0]
        self.assertIsNotNone(generation)
        self.assertEqual(generation.row_count, 3)



    def test_database_context_rolls_back_all_uncommitted_changes(self):
        with self.assertRaisesRegex(RuntimeError, "simulated failure"):
            with kb.database() as db:
                db.execute(
                    "INSERT INTO documents (content_hash, filename, extracted_text) "
                    "VALUES (?, ?, ?)",
                    ("rollback-test", "rollback.txt", "must not persist"),
                )
                raise RuntimeError("simulated failure")

        with kb.database() as db:
            count = db.execute(
                "SELECT COUNT(*) FROM documents WHERE content_hash = ?",
                ("rollback-test",),
            ).fetchone()[0]
        self.assertEqual(count, 0)

    def test_wal_recovers_committed_data_and_discards_uncommitted_data_after_process_exit(self):
        database_path = Path(self.temp_dir.name) / "abrupt-exit.sqlite3"
        child_script = """
import os
import sqlite3
import sys

connection = sqlite3.connect(sys.argv[1])
connection.execute("PRAGMA journal_mode = WAL")
connection.execute("CREATE TABLE recovery_probe (value TEXT NOT NULL)")
connection.commit()
connection.execute("INSERT INTO recovery_probe VALUES ('committed-before-exit')")
connection.commit()
connection.execute("INSERT INTO recovery_probe VALUES ('never-committed')")
os._exit(0)
"""
        completed = subprocess.run(
            [sys.executable, "-c", child_script, str(database_path)],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertTrue(database_path.is_file())

        with closing(sqlite3.connect(database_path, timeout=10)) as recovered:
            integrity = recovered.execute("PRAGMA integrity_check").fetchone()[0]
            values = [
                row[0]
                for row in recovered.execute(
                    "SELECT value FROM recovery_probe ORDER BY value"
                )
            ]

        self.assertEqual(integrity, "ok")
        self.assertEqual(values, ["committed-before-exit"])

    def test_hard_process_exit_during_chunk_rebuild_recovers_previous_generation(self):
        text = (
            "The existing knowledge must remain searchable while a replacement "
            "chunk generation is being prepared. Recovery must use the canonical "
            "text retained in SQLite even when the original source is missing."
        )
        document_id = self.add_document(text, [1.0, 0.0, 0.0])
        original_generation = kb.rebuild_and_publish_cache("test-embed")

        with kb.database() as db:
            original_chunks = [
                tuple(row)
                for row in db.execute(
                    """
                    SELECT chunk_number, start_offset, end_offset, embedding,
                           embedding_model
                    FROM chunks
                    WHERE document_id = ? AND embedding_model = ?
                    ORDER BY chunk_number
                    """,
                    (document_id, "test-embed"),
                )
            ]
        self.assertEqual(len(original_chunks), 1)

        # The child runs the real chunk-rebuild coordinator in a separate
        # process. Its first embedding is committed to candidate staging; the
        # second call terminates the process without Python cleanup handlers.
        child_script = """
import os
import sys
from pathlib import Path

import numpy as np
import lantern_kb as kb

kb.DATABASE_FILE = Path(sys.argv[1])
kb._cache_state = kb.CacheRuntimeState()
kb.initialise_database()
kb._shutdown_event.clear()
kb.CHUNK_SIZE = 96
kb.CHUNK_STEP = 96
kb.EMBED_COMMIT_BATCH_SIZE = 1
kb.EMBED_MODEL = "test-embed"

calls = {"count": 0}
def terminate_after_one_committed_candidate(*_args, **_kwargs):
    calls["count"] += 1
    if calls["count"] == 2:
        with kb.database() as check:
            staged = check.execute(
                "SELECT COUNT(*) FROM chunk_rebuild_staging"
            ).fetchone()[0]
        if staged < 1:
            os._exit(78)
        os._exit(77)
    return np.asarray([0.0, 1.0, 0.0], dtype=np.float32)

kb.embed_text = terminate_after_one_committed_candidate
with kb.database() as db:
    row = db.execute(
        "SELECT id, filename, extracted_text FROM documents WHERE id = ?",
        (int(sys.argv[2]),),
    ).fetchone()
    if row is None:
        os._exit(79)
    kb._ensure_document_chunks(
        db, int(row["id"]), str(row["filename"]),
        str(row["extracted_text"]), "test-embed"
    )
os._exit(80)
"""
        completed = subprocess.run(
            [sys.executable, "-c", child_script, str(kb.DATABASE_FILE), str(document_id)],
            cwd=str(Path(__file__).resolve().parents[1]),
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(
            completed.returncode,
            77,
            f"Child did not stop after its first committed candidate row: {completed.stderr}",
        )

        # A hard exit must leave SQLite recoverable. Before restart, the
        # committed old chunk remains authoritative and the incomplete
        # candidate is visible only in the disposable staging table.
        with closing(sqlite3.connect(kb.DATABASE_FILE, timeout=10)) as crashed_db:
            integrity = crashed_db.execute("PRAGMA integrity_check").fetchone()[0]
            staged_count = crashed_db.execute(
                "SELECT COUNT(*) FROM chunk_rebuild_staging"
            ).fetchone()[0]
            live_chunks = [
                tuple(row)
                for row in crashed_db.execute(
                    """
                    SELECT chunk_number, start_offset, end_offset, embedding,
                           embedding_model
                    FROM chunks
                    WHERE document_id = ? AND embedding_model = ?
                    ORDER BY chunk_number
                    """,
                    (document_id, "test-embed"),
                )
            ]
        self.assertEqual(integrity, "ok")
        self.assertGreaterEqual(staged_count, 1)
        self.assertEqual(live_chunks, original_chunks)

        # Recreate application startup. Its migration/recovery pass must
        # discard only abandoned staging rows, not the last committed chunks.
        kb._cache_state = kb.CacheRuntimeState()
        kb.initialise_database()
        with kb.database() as db:
            self.assertEqual(
                db.execute(
                    "SELECT COUNT(*) FROM chunk_rebuild_staging"
                ).fetchone()[0],
                0,
            )
            recovered_chunks = [
                tuple(row)
                for row in db.execute(
                    """
                    SELECT chunk_number, start_offset, end_offset, embedding,
                           embedding_model
                    FROM chunks
                    WHERE document_id = ? AND embedding_model = ?
                    ORDER BY chunk_number
                    """,
                    (document_id, "test-embed"),
                )
            ]
        self.assertEqual(recovered_chunks, original_chunks)

        recovered_generation = kb.rebuild_and_publish_cache("test-embed")
        self.assertEqual(recovered_generation.row_count, 1)
        self.assertIsNot(recovered_generation, original_generation)

        # The source file is deliberately absent during repair: the canonical
        # extracted text in SQLite must be enough to rebuild all chunks.
        with patch.object(kb, "DOCS_DIR", Path(self.temp_dir.name) / "missing-source-folder"), patch.object(
            kb, "EMBED_MODEL", "test-embed"
        ), patch.object(kb, "CHUNK_SIZE", 96), patch.object(
            kb, "CHUNK_STEP", 96
        ), patch.object(kb, "EMBED_COMMIT_BATCH_SIZE", 1), patch.object(
            kb, "embed_text", return_value=np.asarray([0.0, 1.0, 0.0], dtype=np.float32)
        ):
            repaired = kb.reindex()
            repaired_payload = json.loads(repaired.body)
            expected_chunk_count = len(kb.split_into_chunks(text))

        self.assertEqual(repaired_payload["indexing_failures"], 0)
        self.assertTrue(repaired_payload["cache_published"])
        self.assertTrue(repaired_payload["cache_ready"])
        self.assertFalse(repaired_payload["cache_dirty"])
        with kb.database() as db:
            final_chunks = db.execute(
                """
                SELECT COUNT(*) FROM chunks
                WHERE document_id = ? AND embedding_model = ?
                """,
                (document_id, "test-embed"),
            ).fetchone()[0]
            remaining_staging = db.execute(
                "SELECT COUNT(*) FROM chunk_rebuild_staging"
            ).fetchone()[0]
        self.assertEqual(final_chunks, expected_chunk_count)
        self.assertGreater(final_chunks, len(original_chunks))
        self.assertEqual(remaining_staging, 0)
        final_generation = kb.get_active_cache()[0]
        self.assertIsNotNone(final_generation)
        self.assertEqual(final_generation.row_count, expected_chunk_count)

    def test_hard_process_exit_inside_atomic_chunk_and_fts_swap_rolls_back(self):
        text = (
            "The previous searchable generation must survive a forced process exit "
            "during atomic replacement. SQLite must restore the original live chunks "
            "and matching full text search rows after restart. "
        ) * 3
        document_id = self.add_document(text, [1.0, 0.0, 0.0])
        original_generation = kb.rebuild_and_publish_cache("test-embed")

        indexed = kb.retrieval_index.ensure_index(kb.database, "test-embed")
        self.assertEqual(indexed["status"], "ready")
        self.assertTrue(indexed["indexed_rows"] > 0)

        def read_live_state(connection):
            chunks = [
                tuple(row)
                for row in connection.execute(
                    """
                    SELECT id, chunk_number, start_offset, end_offset,
                           chunk_context, chunk_layout_version, embedding,
                           embedding_model
                    FROM chunks
                    WHERE document_id = ? AND embedding_model = ?
                    ORDER BY chunk_number
                    """,
                    (document_id, "test-embed"),
                )
            ]
            fts = [
                tuple(row)
                for row in connection.execute(
                    f"""
                    SELECT rowid, chunk_text, document_id, chunk_number,
                           start_offset, end_offset
                    FROM {kb.retrieval_index.FTS_TABLE}
                    ORDER BY rowid
                    """
                )
            ]
            state = tuple(
                connection.execute(
                    f"""
                    SELECT status, embedding_model, indexed_rows, expected_rows,
                           last_chunk_id
                    FROM {kb.retrieval_index.STATE_TABLE}
                    WHERE singleton_id = 1
                    """
                ).fetchone()
            )
            return chunks, fts, state

        with kb.database() as db:
            original_chunks, original_fts, original_index_state = read_live_state(db)
        self.assertEqual(len(original_chunks), 1)
        self.assertEqual(len(original_fts), 1)
        self.assertEqual(original_index_state[0], "ready")
        self.assertEqual(original_index_state[2], 1)
        self.assertEqual(original_index_state[3], 1)

        # This child enters the real final replacement transaction. The wrapper
        # allows the production FTS updater to delete old entries, insert the
        # candidate passages and validate the index, then kills the process
        # before _ensure_document_chunks can commit the transaction.
        child_script = """
import os
import sys
from pathlib import Path

import numpy as np
import lantern_kb as kb

kb.DATABASE_FILE = Path(sys.argv[1])
kb._cache_state = kb.CacheRuntimeState()
kb.initialise_database()
kb._shutdown_event.clear()
kb.CHUNK_SIZE = 96
kb.CHUNK_STEP = 96
kb.EMBED_COMMIT_BATCH_SIZE = 1
kb.EMBED_MODEL = "test-embed"

kb.embed_text = lambda *_args, **_kwargs: np.asarray(
    [0.0, 1.0, 0.0], dtype=np.float32
)

original_index_update = kb.retrieval_index.index_document_chunks_in_transaction
def kill_after_uncommitted_fts_update(db, document_id, model_name):
    original_index_update(db, document_id, model_name)
    chunk_count = db.execute(
        "SELECT COUNT(*) FROM chunks WHERE document_id = ? AND embedding_model = ?",
        (document_id, model_name),
    ).fetchone()[0]
    fts_count = db.execute(
        f"SELECT COUNT(*) FROM {kb.retrieval_index.FTS_TABLE}"
    ).fetchone()[0]
    if chunk_count <= 1 or fts_count != chunk_count:
        os._exit(87)
    os._exit(88)

kb.retrieval_index.index_document_chunks_in_transaction = kill_after_uncommitted_fts_update
with kb.database() as db:
    row = db.execute(
        "SELECT id, filename, extracted_text FROM documents WHERE id = ?",
        (int(sys.argv[2]),),
    ).fetchone()
    if row is None:
        os._exit(86)
    kb._ensure_document_chunks(
        db=db,
        document_id=int(row["id"]),
        filename=str(row["filename"]),
        extracted_text=str(row["extracted_text"]),
        model_name="test-embed",
    )
os._exit(89)
"""
        completed = subprocess.run(
            [sys.executable, "-c", child_script, str(kb.DATABASE_FILE), str(document_id)],
            cwd=str(Path(__file__).resolve().parents[1]),
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(
            completed.returncode,
            88,
            "Child did not terminate inside the uncommitted live-chunk/FTS "
            f"replacement transaction: {completed.stderr}",
        )

        # A hard stop in the middle of the atomic transaction must leave the
        # previous chunks, FTS rows, and ready-index state exactly as before.
        with closing(sqlite3.connect(kb.DATABASE_FILE, timeout=10)) as crashed_db:
            crashed_db.row_factory = sqlite3.Row
            integrity = crashed_db.execute("PRAGMA integrity_check").fetchone()[0]
            staged_count = crashed_db.execute(
                "SELECT COUNT(*) FROM chunk_rebuild_staging"
            ).fetchone()[0]
            crashed_chunks, crashed_fts, crashed_state = read_live_state(crashed_db)

        self.assertEqual(integrity, "ok")
        self.assertGreater(staged_count, 1)
        self.assertEqual(crashed_chunks, original_chunks)
        self.assertEqual(crashed_fts, original_fts)
        self.assertEqual(crashed_state, original_index_state)

        # Reinitialisation performs only the documented staging cleanup. The
        # old cache can be rebuilt from the recovered authoritative database.
        kb._cache_state = kb.CacheRuntimeState()
        kb.initialise_database()
        with kb.database() as db:
            self.assertEqual(
                db.execute(
                    "SELECT COUNT(*) FROM chunk_rebuild_staging"
                ).fetchone()[0],
                0,
            )
            recovered_chunks, recovered_fts, recovered_state = read_live_state(db)
        self.assertEqual(recovered_chunks, original_chunks)
        self.assertEqual(recovered_fts, original_fts)
        self.assertEqual(recovered_state, original_index_state)

        recovered_cache = kb.rebuild_and_publish_cache("test-embed")
        self.assertEqual(recovered_cache.row_count, 1)
        self.assertIsNot(recovered_cache, original_generation)
        recovered_index = kb.retrieval_index.ensure_index(kb.database, "test-embed")
        self.assertEqual(recovered_index["status"], "ready")
        self.assertTrue(recovered_index.get("already_ready"))

    def test_online_backup_includes_committed_wal_data_without_copying_sidecars(self):
        source_path = kb.DATABASE_FILE
        backup_path = Path(self.temp_dir.name) / "online-backup.sqlite3"
        source = sqlite3.connect(source_path, timeout=10)
        backup = sqlite3.connect(backup_path, timeout=10)
        try:
            with kb.database() as db:
                db.execute(
                    "INSERT INTO documents (content_hash, filename, extracted_text) "
                    "VALUES (?, ?, ?)",
                    ("wal-backup-test", "wal-backup.txt", "committed WAL content"),
                )

            # Keep a source connection open so the committed WAL remains part
            # of the live database while the online backup takes its snapshot.
            source.backup(backup)
        finally:
            backup.close()
            source.close()

        with closing(sqlite3.connect(backup_path)) as restored:
            integrity = restored.execute("PRAGMA integrity_check").fetchone()[0]
            row = restored.execute(
                "SELECT extracted_text FROM documents WHERE content_hash = ?",
                ("wal-backup-test",),
            ).fetchone()
            journal_mode = restored.execute("PRAGMA journal_mode").fetchone()[0]

        self.assertEqual(integrity, "ok")
        self.assertIsNotNone(row)
        self.assertEqual(row[0], "committed WAL content")
        self.assertEqual(journal_mode.lower(), "wal")
        self.assertFalse(Path(str(backup_path) + "-wal").exists())
        self.assertFalse(Path(str(backup_path) + "-shm").exists())


    def test_database_initialisation_is_idempotent_and_preserves_knowledge(self):
        self.add_document("Existing knowledge must survive application restart.")

        kb.initialise_database()

        with kb.database() as db:
            row = db.execute(
                "SELECT extracted_text FROM documents WHERE content_hash = ?",
                (
                    hashlib.sha256(
                        b"Existing knowledge must survive application restart."
                    ).hexdigest(),
                ),
            ).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(
            row["extracted_text"],
            "Existing knowledge must survive application restart.",
        )

    def test_initialisation_refuses_to_overwrite_a_corrupt_database(self):
        corrupt_path = Path(self.temp_dir.name) / "corrupt.sqlite3"
        original_bytes = b"this is deliberately not a SQLite database"
        corrupt_path.write_bytes(original_bytes)

        with patch.object(kb, "DATABASE_FILE", corrupt_path):
            with self.assertRaises(sqlite3.DatabaseError):
                kb.initialise_database()

        self.assertEqual(corrupt_path.read_bytes(), original_bytes)


if __name__ == "__main__":
    unittest.main()
