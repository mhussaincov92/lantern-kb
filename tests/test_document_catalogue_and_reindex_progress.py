"""Tests for the read-only document catalogue and live reindex progress API."""

from __future__ import annotations

import asyncio
import hashlib
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

import lantern_kb as kb


class DocumentCatalogueAndProgressTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.original_database = kb.DATABASE_FILE
        self.original_docs_dir = kb.DOCS_DIR
        self.original_scan_state = kb._scan_state
        self.original_cache_state = kb._cache_state
        kb.DATABASE_FILE = self.root / "catalogue.sqlite3"
        kb.DOCS_DIR = self.root / "docs"
        kb.DOCS_DIR.mkdir()
        kb._scan_state = kb.ScanRuntimeState()
        kb._cache_state = kb.CacheRuntimeState()
        kb._shutdown_event.clear()
        kb.initialise_database()
        self.document_id = self._insert_document(
            "report.docx",
            "CONFIDENTIAL_SOURCE_TEXT must never be returned by the catalogue.",
            r"C:\Users\Private\SecretFolder\report.docx",
        )

    def tearDown(self):
        kb.DATABASE_FILE = self.original_database
        kb.DOCS_DIR = self.original_docs_dir
        kb._scan_state = self.original_scan_state
        kb._cache_state = self.original_cache_state
        kb._shutdown_event.clear()
        self.temporary.cleanup()

    def _insert_document(self, filename: str, text: str, source_path: str) -> int:
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        now_ns = 1_800_000_000_000_000_000
        with kb.database() as db:
            cursor = db.execute(
                "INSERT INTO documents(content_hash, filename, extracted_text) VALUES (?, ?, ?)",
                (digest, filename, text),
            )
            document_id = int(cursor.lastrowid)
            db.execute(
                """
                INSERT INTO source_files(
                    path, document_id, file_mtime_ns, file_size,
                    extraction_version, extraction_profile
                ) VALUES (?, ?, ?, ?, 0, ?)
                """,
                (source_path, document_id, now_ns, 4096, "test-profile"),
            )
            db.execute(
                """
                INSERT INTO source_extractions(
                    source_path, document_id, source_identity, source_sha256,
                    extraction_profile, block_schema_version, serializer_version,
                    page_spans_json, warnings_json
                ) VALUES (?, ?, ?, ?, ?, 1, 1, ?, ?)
                """,
                (
                    source_path,
                    document_id,
                    source_path,
                    "a" * 64,
                    "test-profile",
                    json.dumps([{"page_number": 1, "start_offset": 0, "end_offset": len(text)}]),
                    json.dumps([{
                        "code": "pdf.layout_fallback",
                        "severity": "warning",
                        "message": "PRIVATE_WARNING_TEXT and " + source_path,
                    }]),
                ),
            )
            db.execute(
                """
                INSERT INTO source_blocks(
                    source_path, block_index, block_type, start_offset, end_offset,
                    page_number, section_path_json, location, block_json
                ) VALUES (?, 0, 'text', 0, ?, 1, ?, ?, ?)
                """,
                (
                    source_path,
                    len(text),
                    json.dumps(["Report", "Summary"]),
                    "page 1 paragraph 1",
                    json.dumps({"text": text}),
                ),
            )
            db.execute(
                """
                INSERT INTO chunks(
                    document_id, chunk_number, start_offset, end_offset,
                    embedding, embedding_model
                ) VALUES (?, 0, 0, ?, ?, ?)
                """,
                (document_id, len(text), b"test-vector", "test-space"),
            )
        return document_id

    def request(self, method: str, path: str, **kwargs):
        async def perform():
            transport = httpx.ASGITransport(app=kb.app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://lantern-kb.test"
            ) as client:
                return await client.request(method, path, **kwargs)

        headers = dict(kwargs.pop("headers", {}) or {})
        headers.setdefault("Authorization", "Bearer catalogue-test-key")
        kwargs["headers"] = headers
        with (
            patch.object(kb, "PROXY_API_KEY", "catalogue-test-key"),
            patch.object(kb, "_current_embedding_identity", return_value="test-space"),
        ):
            return asyncio.run(perform())

    def test_document_catalogue_is_paginated_searchable_and_path_safe(self):
        second_id = self._insert_document(
            "notes.txt", "Second document text.", r"D:\Research\notes.txt"
        )

        page = self.request("GET", "/v1/documents?limit=1&offset=0")
        found = self.request("GET", "/v1/documents?q=report")
        literal_percent = self.request("GET", "/v1/documents?q=%25")

        self.assertEqual(page.status_code, 200)
        listing = page.json()
        self.assertEqual(listing["object"], "list")
        self.assertEqual(listing["total"], 2)
        self.assertEqual(listing["limit"], 1)
        self.assertEqual(len(listing["data"]), 1)
        self.assertTrue(listing["has_more"])
        self.assertIn(listing["data"][0]["id"], {self.document_id, second_id})

        self.assertEqual(found.status_code, 200)
        self.assertEqual(found.json()["total"], 1)
        self.assertEqual(found.json()["data"][0]["filename"], "report.docx")
        self.assertEqual(literal_percent.json()["total"], 0)

        self.assertNotIn("C:\\Users", page.text)
        self.assertNotIn("SecretFolder", page.text)
        self.assertNotIn("CONFIDENTIAL_SOURCE_TEXT", page.text)
        self.assertNotIn("source_path", page.text)
        self.assertNotIn("content_hash", page.text)

    def test_document_catalogue_rejects_unbounded_pagination_and_search(self):
        too_many = self.request("GET", "/v1/documents?limit=201")
        negative = self.request("GET", "/v1/documents?offset=-1")
        long_query = self.request("GET", "/v1/documents?q=" + ("x" * 129))

        self.assertEqual(too_many.status_code, 422)
        self.assertEqual(negative.status_code, 422)
        self.assertEqual(long_query.status_code, 422)

    def test_document_detail_exposes_structure_and_warning_codes_not_content_or_paths(self):
        response = self.request("GET", f"/v1/documents/{self.document_id}")

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["object"], "document")
        self.assertEqual(payload["id"], self.document_id)
        self.assertEqual(payload["filename"], "report.docx")
        self.assertEqual(payload["source_count"], 1)
        self.assertEqual(payload["chunk_count"], 1)
        self.assertTrue(payload["indexed"])
        self.assertEqual(len(payload["sources"]), 1)

        source = payload["sources"][0]
        self.assertEqual(source["filename"], "report.docx")
        self.assertEqual(source["extension"], ".docx")
        self.assertEqual(source["page_count"], 1)
        self.assertEqual(source["block_count"], 1)
        self.assertEqual(source["warnings"], [{
            "code": "pdf.layout_fallback",
            "severity": "warning",
        }])
        self.assertEqual(source["blocks"][0]["section_path"], ["Report", "Summary"])
        self.assertEqual(source["blocks"][0]["type"], "text")

        for private_value in (
            r"C:\Users\Private\SecretFolder",
            "source_path",
            "source_identity",
            "source_sha256",
            "CONFIDENTIAL_SOURCE_TEXT",
            "PRIVATE_WARNING_TEXT",
        ):
            self.assertNotIn(private_value, response.text)

    def test_missing_document_detail_returns_404(self):
        response = self.request("GET", "/v1/documents/999999")
        self.assertEqual(response.status_code, 404)

    def test_reindex_status_returns_progress_and_only_a_source_basename(self):
        with kb._scan_state_lock:
            kb._scan_state.in_progress = True
            kb._scan_state.started_at = "2027-01-01T12:00:00+00:00"
            kb._scan_state.last_trigger = "manual"
            kb._scan_state.last_status = "running"
            kb._scan_state.phase = "processing_sources"
            kb._scan_state.source_roots_total = 2
            kb._scan_state.source_roots_processed = 1
            kb._scan_state.total_sources = 4
            kb._scan_state.processed_sources = 2
            kb._scan_state.current_source = r"C:\Users\Private\secret-report.pdf"
            kb._scan_state.total_documents = 3
            kb._scan_state.processed_documents = 1
            kb._scan_state.current_document = "report.docx"
            kb._scan_state.last_result = {
                "status": "partial",
                "failed_sources": 1,
                "private_path": r"C:\Users\Private\secret-report.pdf",
            }

        response = self.request("GET", "/reindex/status")

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["object"], "reindex.status")
        self.assertTrue(payload["in_progress"])
        self.assertEqual(payload["phase"], "processing_sources")
        self.assertEqual(payload["progress"]["sources_total"], 4)
        self.assertEqual(payload["progress"]["sources_processed"], 2)
        self.assertEqual(payload["progress"]["documents_total"], 3)
        self.assertEqual(payload["progress"]["documents_processed"], 1)
        self.assertNotIn("current_source", payload)
        self.assertNotIn("current_document", payload)
        self.assertEqual(payload["last_result"], {
            "status": "partial",
            "failed_sources": 1,
        })
        self.assertNotIn("C:\\Users", response.text)
        self.assertNotIn("secret-report.pdf", response.text)
        self.assertNotIn("private_path", response.text)

    def test_live_reindex_status_tracks_a_source_being_processed(self):
        source = kb.DOCS_DIR / "live-progress.txt"
        source.write_text("A small disposable live progress fixture.", encoding="utf-8")
        entered = threading.Event()
        release = threading.Event()
        original_extract = kb.extract_file_result
        outcome = {}

        def blocked_extract(path):
            entered.set()
            if not release.wait(timeout=5):
                raise TimeoutError("Test did not release its extraction gate.")
            return original_extract(path)

        def run_reindex():
            try:
                outcome["result"] = kb._execute_reindex(force=False, automatic=False)
            except Exception as exc:  # surfaced to the parent test below
                outcome["error"] = exc

        with (
            patch.object(kb, "extract_file_result", side_effect=blocked_extract),
            patch.object(kb, "EMBEDDING_INDEXING_ENABLED", False),
            patch.object(kb, "RETRIEVAL_ENABLED", False),
            patch.object(kb, "HYBRID_RETRIEVAL_ENABLED", False),
            patch.object(kb, "_run_database_maintenance", return_value={"status": "complete"}),
        ):
            worker = threading.Thread(target=run_reindex, daemon=True)
            worker.start()
            try:
                self.assertTrue(entered.wait(timeout=3), "reindex did not reach source extraction")
                status = self.request("GET", "/reindex/status").json()
                self.assertTrue(status["in_progress"])
                self.assertEqual(status["phase"], "processing_sources")
                self.assertEqual(status["progress"]["sources_total"], 1)
                self.assertEqual(status["progress"]["sources_processed"], 0)
                self.assertNotIn("current_source", status["progress"])
                self.assertNotIn("live-progress.txt", str(status))
            finally:
                release.set()
                worker.join(timeout=5)

        self.assertFalse(worker.is_alive(), "reindex worker did not finish")
        self.assertNotIn("error", outcome, repr(outcome.get("error")))
        self.assertEqual(outcome["result"]["new_documents"], 1)
        final_status = self.request("GET", "/reindex/status").json()
        self.assertFalse(final_status["in_progress"])
        self.assertEqual(final_status["phase"], "complete")
        self.assertEqual(final_status["progress"]["sources_processed"], 1)

    def test_document_catalogue_is_closed_on_an_unauthenticated_listener(self):
        async def run():
            transport = httpx.ASGITransport(app=kb.app)
            with patch.object(kb, "PROXY_API_KEY", ""):
                async with httpx.AsyncClient(
                    transport=transport, base_url="http://proxy.test"
                ) as client:
                    catalogue = await client.get("/v1/documents")
                    status = await client.get("/reindex/status")
            return catalogue, status

        catalogue, status = asyncio.run(run())
        self.assertEqual(catalogue.status_code, 404)
        self.assertIn("LANTERN_KB_API_KEY", catalogue.text)
        self.assertEqual(status.status_code, 200)
        self.assertNotIn("current_source", status.json())
        self.assertNotIn("current_document", status.json())

    def test_new_catalogue_and_status_routes_remain_behind_proxy_authentication(self):
        async def run():
            transport = httpx.ASGITransport(app=kb.app)
            with patch.object(kb, "PROXY_API_KEY", "catalogue-test-key"):
                async with httpx.AsyncClient(
                    transport=transport, base_url="http://proxy.test"
                ) as client:
                    denied_documents = await client.get("/v1/documents")
                    denied_status = await client.get("/reindex/status")
                    allowed_documents = await client.get(
                        "/v1/documents",
                        headers={"Authorization": "Bearer catalogue-test-key"},
                    )
            return denied_documents, denied_status, allowed_documents

        denied_documents, denied_status, allowed_documents = asyncio.run(run())
        self.assertEqual(denied_documents.status_code, 401)
        self.assertEqual(denied_status.status_code, 401)
        self.assertEqual(allowed_documents.status_code, 200)


if __name__ == "__main__":
    unittest.main()
