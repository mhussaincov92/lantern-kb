"""Native embedding batch transport and atomic chunk-staging regressions."""

from __future__ import annotations

import hashlib
import json
import tempfile
import threading
import unittest
from unittest.mock import patch

import numpy as np

import embedding_adapters
import lantern_kb as kb


class NativeOllamaBatchContractTests(unittest.TestCase):
    def setUp(self):
        self.adapter = embedding_adapters.get_adapter("ollama_native")

    def test_native_adapter_advertises_and_builds_bounded_batch_requests(self):
        self.assertTrue(self.adapter.supports_batch)
        self.assertEqual(
            self.adapter.build_batch_payload(
                "nomic-embed-text", ["first chunk", "second chunk"]
            ),
            {
                "model": "nomic-embed-text",
                "input": ["first chunk", "second chunk"],
            },
        )

    def test_native_adapter_rejects_empty_non_string_and_oversized_batches(self):
        for inputs in ([], ["valid", 7], ["x"] * 9):
            with self.subTest(inputs=inputs):
                with self.assertRaises(ValueError):
                    self.adapter.build_batch_payload("model", inputs)

    def test_native_adapter_extracts_vectors_in_input_order(self):
        expected = [[1.0, 0.0], [0.0, 1.0], [0.5, 0.5]]
        self.assertEqual(
            self.adapter.extract_embeddings({"embeddings": expected}, 3),
            expected,
        )
        self.assertEqual(
            self.adapter.extract_embedding({"embeddings": [[1.0, 0.0]]}),
            [1.0, 0.0],
        )

    def test_native_adapter_rejects_wrong_count_and_malformed_vectors(self):
        cases = (
            ({"embeddings": [[1.0, 0.0]]}, 2),
            ({"embeddings": [[1.0, 0.0], [0.0, 1.0], [1.0, 1.0]]}, 2),
            ({"embeddings": [[1.0, 0.0], "invalid"]}, 2),
            ({}, 2),
        )
        for payload, expected_count in cases:
            with self.subTest(payload=payload):
                with self.assertRaises(ValueError):
                    self.adapter.extract_embeddings(payload, expected_count)

    def test_common_vector_parser_rejects_invalid_batch_member(self):
        with self.assertRaisesRegex(ValueError, "expected 2"):
            kb._embedding_vectors_from_payload(
                {"embeddings": [[1.0, 0.0]]}, 2, self.adapter
            )
        with self.assertRaisesRegex(ValueError, "JSON numbers"):
            kb._embedding_vectors_from_payload(
                {"embeddings": [[1.0, 0.0], [True, 0.0]]}, 2, self.adapter
            )
        with self.assertRaisesRegex(ValueError, "zero or non-finite"):
            kb._embedding_vectors_from_payload(
                {"embeddings": [[1.0, 0.0], [0.0, 0.0]]}, 2, self.adapter
            )

    def test_existing_single_input_adapters_do_not_claim_batch_support(self):
        for adapter_id in ("ollama_legacy", "openai_compatible"):
            with self.subTest(adapter_id=adapter_id):
                self.assertFalse(embedding_adapters.get_adapter(adapter_id).supports_batch)


class NativeOllamaBatchTransportTests(unittest.TestCase):
    def test_batch_uses_one_api_embed_request_and_separate_embedding_key(self):
        vectors = [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]]
        body = json.dumps({"embeddings": vectors}).encode("utf-8")

        class FakeResponse:
            headers = {
                "Content-Length": str(len(body)),
                "Content-Encoding": "identity",
            }

            def __init__(self):
                self.closed = False

            def iter_content(self, chunk_size=65536):
                yield body

            def raise_for_status(self):
                return None

            def close(self):
                self.closed = True

        class FakeSession:
            _lantern_kb_closed = False

            def __init__(self):
                self.calls = []
                self.response = FakeResponse()

            def post(self, url, **kwargs):
                self.calls.append((url, kwargs))
                return self.response

            def close(self):
                return None

        session = FakeSession()
        with (
            patch.object(kb, "get_http_session", return_value=session),
            patch.object(kb, "EMBEDDINGS_ENABLED", True),
            patch.object(kb, "EMBEDDING_INDEXING_ENABLED", True),
            patch.object(kb, "EMBEDDING_ADAPTER", self_native()),
            patch.object(kb, "EMBEDDING_BASE_URL", "http://embed.test"),
            patch.object(kb, "EMBEDDING_API_KEY", "embedding-secret"),
            patch.object(kb, "EMBED_MODEL", "nomic-embed-text"),
            patch.object(kb, "EMBEDDING_REQUEST_BATCH_SIZE", 4),
            patch.object(kb, "_shutdown_event", threading.Event()),
        ):
            result = kb.embed_text_batch(["first text", "second text"])

        self.assertEqual(len(session.calls), 1)
        url, request = session.calls[0]
        self.assertEqual(url, "http://embed.test/api/embed")
        self.assertEqual(
            request["json"],
            {"model": "nomic-embed-text", "input": ["first text", "second text"]},
        )
        self.assertEqual(
            request["headers"]["Authorization"], "Bearer embedding-secret"
        )
        self.assertEqual(len(result), 2)
        np.testing.assert_array_equal(result[0], np.asarray(vectors[0], dtype=np.float32))
        np.testing.assert_array_equal(result[1], np.asarray(vectors[1], dtype=np.float32))
        self.assertTrue(session.response.closed)

    def test_non_batch_adapter_falls_back_to_single_requests(self):
        expected = [
            np.asarray([1.0, 0.0], dtype=np.float32),
            np.asarray([0.0, 1.0], dtype=np.float32),
        ]
        with (
            patch.object(
                kb, "EMBEDDING_ADAPTER",
                embedding_adapters.get_adapter("ollama_legacy"),
            ),
            patch.object(kb, "EMBEDDING_REQUEST_BATCH_SIZE", 4),
            patch.object(kb, "embed_text", side_effect=expected) as single_call,
        ):
            result = kb.embed_text_batch(["first text", "second text"])
        self.assertEqual(single_call.call_count, 2)
        np.testing.assert_array_equal(result[0], expected[0])
        np.testing.assert_array_equal(result[1], expected[1])

    def test_batch_input_and_config_limits_are_enforced(self):
        with patch.object(kb, "EMBEDDING_REQUEST_BATCH_SIZE", 2):
            with self.assertRaisesRegex(ValueError, "at least one text"):
                kb.embed_text_batch([])
            with self.assertRaisesRegex(ValueError, "more texts"):
                kb.embed_text_batch(["one", "two", "three"])
        for value in (0, 9, True, 1.5):
            with self.subTest(value=value):
                with self.assertRaises(RuntimeError):
                    kb._validated_embedding_request_batch_size(value)
        for value in (1, 4, 8):
            self.assertEqual(kb._validated_embedding_request_batch_size(value), value)


def self_native():
    return embedding_adapters.get_adapter("ollama_native")


class AtomicChunkBatchingTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory(prefix="lantern-embedding-batch-")
        self.root = __import__("pathlib").Path(self.temp_dir.name)
        self.original_database = kb.DATABASE_FILE
        self.original_docs_dir = kb.DOCS_DIR
        self.original_chunk_size = kb.CHUNK_SIZE
        self.original_chunk_step = kb.CHUNK_STEP
        self.original_cache_state = kb._cache_state

        kb.DATABASE_FILE = self.root / "knowledge.sqlite3"
        kb.DOCS_DIR = self.root / "docs"
        kb.DOCS_DIR.mkdir()
        kb.CHUNK_SIZE = 112
        kb.CHUNK_STEP = 88
        kb._cache_state = kb.CacheRuntimeState()
        kb._shutdown_event.clear()
        kb.initialise_database()

        self.filename = "batch-fixture.txt"
        self.text = "\n\n".join(
            f"Section {index:03d} contains a distinct searchable marker SECTION-{index:03d}. "
            + ("The same supporting sentence keeps the chunk long enough. " * 2)
            for index in range(1, 16)
        )
        source = kb.DOCS_DIR / self.filename
        source.write_text(self.text, encoding="utf-8")
        digest = hashlib.sha256(self.text.encode("utf-8")).hexdigest()
        with kb.database() as db:
            cursor = db.execute(
                "INSERT INTO documents(content_hash, filename, extracted_text) VALUES (?, ?, ?)",
                (digest, self.filename, self.text),
            )
            self.document_id = int(cursor.lastrowid)
            self.specs = kb.build_document_chunk_specs(db, self.document_id, self.text)
        self.assertGreaterEqual(len(self.specs), 5)

    def tearDown(self):
        kb.DATABASE_FILE = self.original_database
        kb.DOCS_DIR = self.original_docs_dir
        kb.CHUNK_SIZE = self.original_chunk_size
        kb.CHUNK_STEP = self.original_chunk_step
        kb._cache_state = self.original_cache_state
        kb._shutdown_event.clear()
        self.temp_dir.cleanup()

    def _seed_active_chunks(self):
        with (
            patch.object(
                kb, "EMBEDDING_ADAPTER",
                embedding_adapters.get_adapter("ollama_legacy"),
            ),
            patch.object(
                kb, "embed_text",
                return_value=np.asarray([1.0, 0.0, 0.0]),
            ),
        ):
            with kb.database() as db:
                result = kb._ensure_document_chunks(
                    db, self.document_id, self.filename, self.text,
                    "test-embedding-space", force=True,
                )
        self.assertTrue(result[0])
        self.assertEqual(result[2], 0)

    def test_batch_coordinator_preserves_chunk_order_and_independent_sqlite_batch_size(self):
        calls = []
        vectors_by_text = {}

        def fake_batch(texts):
            batch = list(texts)
            calls.append(batch)
            vectors = []
            for text in batch:
                digest = hashlib.sha256(text.encode("utf-8")).digest()
                vector = np.asarray(
                    [digest[0] + 1.0, digest[1] + 1.0, digest[2] + 1.0],
                    dtype="<f4",
                )
                vectors_by_text[text] = vector
                vectors.append(vector)
            return vectors

        expected_texts = [spec.materialize(self.text) for spec in self.specs]
        with (
            patch.object(
                kb, "EMBEDDING_ADAPTER",
                embedding_adapters.get_adapter("ollama_native"),
            ),
            patch.object(kb, "EMBEDDING_REQUEST_BATCH_SIZE", 3),
            patch.object(kb, "EMBED_COMMIT_BATCH_SIZE", 2),
            patch.object(kb, "embed_text_batch", side_effect=fake_batch),
        ):
            with kb.database() as db:
                result = kb._ensure_document_chunks(
                    db, self.document_id, self.filename, self.text,
                    "test-embedding-space", force=True,
                )

        self.assertTrue(result[0])
        self.assertEqual(result[1], len(self.specs))
        self.assertEqual(result[2], 0)
        self.assertEqual([v for batch in calls for v in batch], expected_texts)
        self.assertEqual(
            [len(batch) for batch in calls],
            [3] * (len(expected_texts) // 3)
            + ([len(expected_texts) % 3] if len(expected_texts) % 3 else []),
        )

        with kb.database() as db:
            rows = db.execute(
                """
                SELECT chunk_number, start_offset, end_offset, embedding
                FROM chunks WHERE document_id = ? AND embedding_model = ?
                ORDER BY chunk_number
                """,
                (self.document_id, "test-embedding-space"),
            ).fetchall()
            staging_count = db.execute(
                "SELECT COUNT(*) FROM chunk_rebuild_staging"
            ).fetchone()[0]
        self.assertEqual(len(rows), len(self.specs))
        self.assertEqual(staging_count, 0)
        for number, (row, spec, passage) in enumerate(
            zip(rows, self.specs, expected_texts), start=1
        ):
            self.assertEqual(int(row["chunk_number"]), number)
            self.assertEqual(int(row["start_offset"]), spec.start_offset)
            self.assertEqual(int(row["end_offset"]), spec.end_offset)
            np.testing.assert_array_equal(
                np.frombuffer(row["embedding"], dtype="<f4"),
                vectors_by_text[passage],
            )

    def test_failure_in_later_batch_preserves_previous_live_embeddings(self):
        self._seed_active_chunks()
        with kb.database() as db:
            before = [
                (
                    int(row["id"]), int(row["chunk_number"]),
                    int(row["start_offset"]), int(row["end_offset"]),
                    bytes(row["embedding"]),
                )
                for row in db.execute(
                    """
                    SELECT id, chunk_number, start_offset, end_offset, embedding
                    FROM chunks WHERE document_id = ? AND embedding_model = ?
                    ORDER BY chunk_number
                    """,
                    (self.document_id, "test-embedding-space"),
                )
            ]
        calls = 0

        def fail_after_first_batch(_texts):
            nonlocal calls
            calls += 1
            if calls == 1:
                return [
                    np.asarray([2.0, 1.0, 0.5], dtype=np.float32),
                    np.asarray([3.0, 1.0, 0.5], dtype=np.float32),
                ]
            raise RuntimeError("injected second batch failure")

        with (
            patch.object(
                kb, "EMBEDDING_ADAPTER",
                embedding_adapters.get_adapter("ollama_native"),
            ),
            patch.object(kb, "EMBEDDING_REQUEST_BATCH_SIZE", 2),
            patch.object(kb, "EMBED_COMMIT_BATCH_SIZE", 2),
            patch.object(kb, "embed_text_batch", side_effect=fail_after_first_batch),
        ):
            with kb.database() as db:
                result = kb._ensure_document_chunks(
                    db, self.document_id, self.filename, self.text,
                    "test-embedding-space", force=True,
                )

        self.assertFalse(result[0])
        self.assertEqual(result[2], 1)
        self.assertEqual(calls, 2)
        with kb.database() as db:
            after = [
                (
                    int(row["id"]), int(row["chunk_number"]),
                    int(row["start_offset"]), int(row["end_offset"]),
                    bytes(row["embedding"]),
                )
                for row in db.execute(
                    """
                    SELECT id, chunk_number, start_offset, end_offset, embedding
                    FROM chunks WHERE document_id = ? AND embedding_model = ?
                    ORDER BY chunk_number
                    """,
                    (self.document_id, "test-embedding-space"),
                )
            ]
            staging_count = db.execute(
                "SELECT COUNT(*) FROM chunk_rebuild_staging"
            ).fetchone()[0]
        self.assertEqual(after, before)
        self.assertEqual(staging_count, 0)


if __name__ == "__main__":
    unittest.main()
