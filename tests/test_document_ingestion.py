"""Offline end-to-end tests for document extraction and SQLite knowledge retention."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from docx import Document as DocxDocument
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

import lantern_kb as kb


class DocumentIngestionTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.docs_dir = self.root / "documents"
        self.docs_dir.mkdir()
        self.original_database_file = kb.DATABASE_FILE
        self.original_docs_dir = kb.DOCS_DIR
        kb.DATABASE_FILE = self.root / "knowledge.sqlite3"
        kb.DOCS_DIR = self.docs_dir
        kb._cache_state = kb.CacheRuntimeState()
        kb._shutdown_event.clear()
        kb.initialise_database()
        self.vector = np.asarray([1.0, 0.0, 0.0], dtype=np.float32)

    def tearDown(self):
        kb.DATABASE_FILE = self.original_database_file
        kb.DOCS_DIR = self.original_docs_dir
        kb._shutdown_event.clear()
        self.temp_dir.cleanup()

    def create_searchable_pdf(self, path: Path, text: str) -> None:
        writer = PdfWriter()
        page = writer.add_blank_page(width=300, height=300)

        font = DictionaryObject()
        font.update({
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        })
        fonts = DictionaryObject()
        fonts[NameObject("/F1")] = writer._add_object(font)
        resources = DictionaryObject()
        resources[NameObject("/Font")] = fonts
        page[NameObject("/Resources")] = resources

        stream = DecodedStreamObject()
        escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        stream.set_data(f"BT /F1 12 Tf 30 200 Td ({escaped}) Tj ET".encode("ascii"))
        page[NameObject("/Contents")] = writer._add_object(stream)
        with path.open("wb") as handle:
            writer.write(handle)


    def test_filename_diagnostics_warn_without_mutating_source_names(self):
        self.assertEqual(kb._source_filename_warnings("Manual.PDF"), ())
        self.assertIn("has no file extension", kb._source_filename_warnings("README"))
        self.assertIn("uses a reserved Windows device name", kb._source_filename_warnings("CON.txt"))
        self.assertIn("contains control characters", kb._source_filename_warnings("note" + chr(1) + ".txt"))
        self.assertIn(
            "contains characters that are invalid in Windows filenames",
            kb._source_filename_warnings("notes?.txt"),
        )
        self.assertIn(
            "has leading or trailing whitespace",
            kb._source_filename_warnings(" notes.txt "),
        )
        self.assertIn(
            "uses unsupported file extension '.bin'",
            kb._source_filename_warnings("archive.bin"),
        )
        self.assertIn(
            "ends with a dot or space, which is not portable to Windows",
            kb._source_filename_warnings("trailing."),
        )

    def test_case_only_filename_collisions_are_reported_for_both_names(self):
        warnings = kb._directory_filename_warnings(["Manual.txt", "manual.TXT"])
        self.assertIn("Manual.txt", warnings)
        self.assertIn("manual.TXT", warnings)
        self.assertTrue(any("differs only by case" in item for item in warnings["Manual.txt"]))
        self.assertTrue(any("differs only by case" in item for item in warnings["manual.TXT"]))

    def test_filename_warning_display_escapes_control_characters(self):
        self.assertEqual(
            kb._safe_source_display_name("note" + chr(1) + ".txt"),
            "note\\\\x01.txt",
        )

    def test_pdf_layout_revision_changes_only_pdf_extraction_profiles(self):
        original_pdf = kb.extraction_profile_fingerprint(".pdf")
        original_txt = kb.extraction_profile_fingerprint(".txt")
        original_docx = kb.extraction_profile_fingerprint(".docx")

        with patch.object(
            kb,
            "PDF_LAYOUT_PROFILE_REVISION",
            kb.PDF_LAYOUT_PROFILE_REVISION + 1,
        ):
            self.assertNotEqual(
                original_pdf,
                kb.extraction_profile_fingerprint(".pdf"),
            )
            self.assertEqual(original_txt, kb.extraction_profile_fingerprint(".txt"))
            self.assertEqual(original_docx, kb.extraction_profile_fingerprint(".docx"))

        original_pdf = kb.extraction_profile_fingerprint(".pdf")
        with patch.object(
            kb,
            "PDF_OCR_PROFILE_REVISION",
            kb.PDF_OCR_PROFILE_REVISION + 1,
        ):
            self.assertNotEqual(
                original_pdf,
                kb.extraction_profile_fingerprint(".pdf"),
            )
            self.assertEqual(original_txt, kb.extraction_profile_fingerprint(".txt"))
            self.assertEqual(original_docx, kb.extraction_profile_fingerprint(".docx"))

    def test_pdf_and_docx_are_extracted_and_imported(self):
        pdf_path = self.docs_dir / "reference.pdf"
        docx_path = self.docs_dir / "reference.docx"
        pdf_text = "PDF ingestion preserves this searchable sentence."
        docx_text = "DOCX ingestion preserves this searchable sentence."

        self.create_searchable_pdf(pdf_path, pdf_text)
        document = DocxDocument()
        document.add_paragraph(docx_text)
        table = document.add_table(rows=1, cols=2)
        table.cell(0, 0).text = "Table content"
        table.cell(0, 1).text = "also extracted"
        document.save(docx_path)

        self.assertIn(pdf_text, PdfReader(str(pdf_path)).pages[0].extract_text())
        self.assertIn(docx_text, kb.extract_file_text(docx_path))
        self.assertIn('"Column 1"="Table content" | "Column 2"="also extracted"', kb.extract_file_text(docx_path))

        with patch.object(kb, "EMBED_MODEL", "offline-test-embedding"), patch.object(
            kb, "embed_text", return_value=self.vector
        ):
            result = kb.import_documents()

        self.assertEqual(result["new_documents"], 2)
        with kb.database() as db:
            stored = {
                row["filename"]: row["extracted_text"]
                for row in db.execute("SELECT filename, extracted_text FROM documents")
            }
            chunk_layouts: dict[str, list[int]] = {}
            for row in db.execute(
                """
                SELECT documents.filename, chunks.chunk_layout_version
                FROM documents
                JOIN chunks ON chunks.document_id = documents.id
                ORDER BY documents.filename, chunks.chunk_number
                """
            ):
                chunk_layouts.setdefault(row["filename"], []).append(
                    int(row["chunk_layout_version"])
                )

        # The PDF is one prose chunk. The DOCX contains a prose paragraph and
        # a separate row-aware table chunk, so its total is now two chunks.
        self.assertEqual(
            chunk_layouts,
            {
                "reference.docx": [1, kb.ROW_AWARE_CHUNK_LAYOUT_VERSION],
                "reference.pdf": [1],
            },
        )
        expected_chunk_count = sum(len(layouts) for layouts in chunk_layouts.values())
        self.assertEqual(result["searchable_chunks"], expected_chunk_count)
        self.assertEqual(expected_chunk_count, 3)

        self.assertIn(pdf_text, stored["reference.pdf"])
        self.assertIn(docx_text, stored["reference.docx"])
        self.assertIn('"Column 1"="Table content" | "Column 2"="also extracted"', stored["reference.docx"])

    def test_malformed_sources_are_isolated_and_valid_text_still_imports(self):
        (self.docs_dir / "broken.epub").write_bytes(b"not a ZIP archive")
        (self.docs_dir / "broken.pdf").write_bytes(
            b"%PDF-1.7" + bytes([0x0A]) + b"not a valid PDF body"
        )
        (self.docs_dir / "broken.docx").write_bytes(b"not an OOXML ZIP archive")
        valid_text = (
            "Valid text still imports when neighbouring files are damaged."
            + chr(0xFFFD)
        )
        (self.docs_dir / "valid.txt").write_bytes(
            b"Valid text still imports when neighbouring files are damaged."
            + bytes([0xFF])
        )

        with (
            patch.object(kb, "EMBEDDING_INDEXING_ENABLED", False),
            patch.object(kb, "FILE_STABILITY_CHECK_SECONDS", 0),
        ):
            result = kb.import_documents()

        self.assertEqual(result["new_documents"], 1)
        self.assertEqual(result["failed_sources"], 3)
        self.assertEqual(result["source_failures"], 3)
        self.assertEqual(result["documents_in_database"], 1)
        with kb.database() as db:
            rows = db.execute("SELECT filename, extracted_text FROM documents").fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["filename"], "valid.txt")
        self.assertEqual(rows[0]["extracted_text"], valid_text)

    def test_multiple_document_roots_are_recursively_imported(self):
        second_root = self.root / "second-source"
        nested = second_root / "nested" / "reference"
        nested.mkdir(parents=True)
        first_file = self.docs_dir / "first.txt"
        second_file = nested / "second.md"
        first_file.write_text("Knowledge from the first configured folder.", encoding="utf-8")
        second_file.write_text("Knowledge from a nested second configured folder.", encoding="utf-8")

        with patch.object(kb, "DOCS_DIRS", (self.docs_dir, second_root)), patch.object(
            kb, "DOCS_DIR", self.docs_dir
        ), patch.object(kb, "EMBED_MODEL", "offline-test-embedding"), patch.object(
            kb, "embed_text", return_value=self.vector
        ):
            result = kb.import_documents()

        self.assertEqual(result["new_documents"], 2)
        self.assertEqual(result["documents_in_database"], 2)
        self.assertEqual(result["searchable_chunks"], 2)
        with kb.database() as db:
            source_paths = {
                row["path"]
                for row in db.execute("SELECT path FROM source_files")
            }
        self.assertEqual(source_paths, {str(first_file.resolve()), str(second_file.resolve())})

    def test_unavailable_source_root_does_not_block_other_roots(self):
        available_file = self.docs_dir / "available.txt"
        available_file.write_text("This source remains available.", encoding="utf-8")
        unavailable_root = self.root / "not-a-directory"
        unavailable_root.write_text("A file occupies this path.", encoding="utf-8")

        with patch.object(kb, "DOCS_DIRS", (self.docs_dir, unavailable_root)), patch.object(
            kb, "DOCS_DIR", self.docs_dir
        ), patch.object(kb, "EMBED_MODEL", "offline-test-embedding"), patch.object(
            kb, "embed_text", return_value=self.vector
        ):
            result = kb.import_documents()

        self.assertEqual(result["new_documents"], 1)
        self.assertEqual(result["documents_in_database"], 1)
        self.assertEqual(result["failed_sources"], 0)
        self.assertGreaterEqual(result["skipped_sources"], 1)

    def test_missing_additional_source_is_not_created_and_healthy_roots_still_import(self):
        available_file = self.docs_dir / "available.txt"
        available_file.write_text("Healthy source data must still be imported.", encoding="utf-8")
        missing_root = self.root / "typo-or-disconnected-source"

        with patch.object(kb, "DOCS_DIRS", (self.docs_dir, missing_root)), patch.object(
            kb, "DOCS_DIR", self.docs_dir
        ), patch.object(kb, "EMBED_MODEL", "offline-test-embedding"), patch.object(
            kb, "embed_text", return_value=self.vector
        ):
            result = kb.import_documents()

        self.assertEqual(result["new_documents"], 1)
        self.assertEqual(result["available_source_directories"], 1)
        self.assertEqual(result["configured_source_directories"], 2)
        self.assertGreaterEqual(result["skipped_sources"], 1)
        self.assertFalse(missing_root.exists())

    def test_deleted_sources_do_not_prevent_cache_rebuild_or_retrieval(self):
        source = self.docs_dir / "durable.txt"
        expected = "SQLite retains this imported knowledge after the original file is deleted."
        source.write_text(expected, encoding="utf-8")

        with patch.object(kb, "EMBED_MODEL", "offline-test-embedding"), patch.object(
            kb, "embed_text", return_value=self.vector
        ):
            imported = kb.import_documents()
            self.assertEqual(imported["new_documents"], 1)
            source.unlink()

            # Simulate a fresh process: discard the in-memory cache and rebuild
            # exclusively from SQLite, with no original source file available.
            kb._cache_state = kb.CacheRuntimeState()
            generation = kb.rebuild_and_publish_cache("offline-test-embedding")

            with patch.object(kb, "embed_text", return_value=self.vector):
                context, used_generation = kb.retrieve(
                    "where is the durable imported knowledge", top_k=1, min_score=0.1
                )

        self.assertEqual(generation.row_count, 1)
        self.assertEqual(used_generation, generation.generation)
        self.assertIn(expected, context)

    def test_missing_documents_directory_never_erases_database_knowledge(self):
        source = self.docs_dir / "keep.txt"
        expected = "The database remains authoritative when the source directory disappears."
        source.write_text(expected, encoding="utf-8")

        with patch.object(kb, "EMBED_MODEL", "offline-test-embedding"), patch.object(
            kb, "embed_text", return_value=self.vector
        ):
            first = kb.import_documents()
            self.assertEqual(first["new_documents"], 1)

            missing_dir = self.root / "moved-or-removed-documents"
            kb.DOCS_DIR = missing_dir
            second = kb.import_documents()

            self.assertFalse(missing_dir.exists())
            self.assertEqual(second["documents_in_database"], 1)
            self.assertEqual(second["searchable_chunks"], 1)
            generation = kb.rebuild_and_publish_cache("offline-test-embedding")

        with kb.database() as db:
            row = db.execute("SELECT extracted_text FROM documents").fetchone()
        self.assertEqual(row["extracted_text"], expected)
        self.assertEqual(generation.row_count, 1)


if __name__ == "__main__":
    unittest.main()
