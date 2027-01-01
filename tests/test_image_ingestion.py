"""Durable image extraction, provenance, and SQLite retention tests."""

import base64
import hashlib
import io
import json
import sqlite3
from contextlib import closing
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from docx import Document as DocxDocument

import lantern_kb as kb
import structured_extraction


PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+nmN8AAAAASUVORK5CYII="
)


def write_epub(path: Path, *, include_images: bool = True, context_text: str = "") -> None:
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as book:
        book.writestr(
            "META-INF/container.xml",
            """<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
            <rootfiles><rootfile full-path="OPS/package.opf"/></rootfiles></container>""",
        )
        book.writestr(
            "OPS/package.opf",
            """<package xmlns="http://www.idpf.org/2007/opf" version="3.0">
            <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
              <dc:title>Illustrated Handbook</dc:title>
              <dc:creator>Example Author</dc:creator>
            </metadata>
            <manifest>
              <item id="chapter1" href="text/chapter1.xhtml" media-type="application/xhtml+xml"/>
              <item id="chapter2" href="text/chapter2.xhtml" media-type="application/xhtml+xml"/>
            </manifest>
            <spine><itemref idref="chapter1"/><itemref idref="chapter2"/></spine>
            </package>""",
        )
        chapter_one_image = (
            """<figure><img src="../images/heart.png" alt="Heart diagram"/>
            <figcaption>Four chambers of the human heart.</figcaption></figure>"""
            if include_images else ""
        )
        chapter_two_image = (
            """<figure><img src="../images/heart.png" alt="Heart diagram"/>
            <figcaption>The same heart illustration is reused here.</figcaption></figure>"""
            if include_images else ""
        )
        book.writestr(
            "OPS/text/chapter1.xhtml",
            f"""<html xmlns="http://www.w3.org/1999/xhtml"><body>
            <h1>The Heart</h1>
            <p>The heart moves blood through the circulatory system. {context_text}</p>
            {chapter_one_image}
            </body></html>""",
        )
        book.writestr(
            "OPS/text/chapter2.xhtml",
            f"""<html xmlns="http://www.w3.org/1999/xhtml"><body>
            <h1>Blood Flow</h1>
            <p>Blood enters the right atrium before reaching the ventricle.</p>
            {chapter_two_image}
            </body></html>""",
        )
        if include_images:
            book.writestr("OPS/images/heart.png", PNG_BYTES)


class DurableImageIngestionTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.docs = self.root / "docs"
        self.docs.mkdir()
        self.original_database = kb.DATABASE_FILE
        self.original_docs = kb.DOCS_DIR
        kb.DATABASE_FILE = self.root / "knowledge.sqlite3"
        kb.DOCS_DIR = self.docs
        kb._cache_state = kb.CacheRuntimeState()
        kb._shutdown_event.clear()
        kb.initialise_database()
        self.vector = np.asarray([1.0, 0.0, 0.0], dtype=np.float32)

    def tearDown(self):
        kb.DATABASE_FILE = self.original_database
        kb.DOCS_DIR = self.original_docs
        kb._shutdown_event.clear()
        self.temporary.cleanup()

    def import_offline(self):
        return patch.multiple(
            kb,
            EMBED_MODEL="image-offline-test",
            embed_text=lambda _text: self.vector,
            FILE_STABILITY_CHECK_SECONDS=0,
        )

    def test_image_bytes_are_content_addressed_and_media_type_is_signature_checked(self):
        asset = structured_extraction.make_image_asset(PNG_BYTES)
        self.assertEqual(asset.media_type, "image/png")
        self.assertEqual(
            asset.asset_id,
            structured_extraction.hashlib.sha256(PNG_BYTES).hexdigest(),
        )
        self.assertEqual(
            structured_extraction.detect_image_media_type(b"not an image", "text/plain"),
            "",
        )
        with self.assertRaisesRegex(ValueError, "supported image format"):
            structured_extraction.make_image_asset(b"not an image")

    def test_standalone_image_ocr_is_opt_in_and_persisted_with_image_provenance(self):
        import image_ocr

        path = self.docs / "meeting_notice.png"
        path.write_bytes(PNG_BYTES)
        fake_result = image_ocr.ImageOcrResult(
            text="School meeting begins at six thirty.",
            mean_confidence=0.93,
            engine="Fake RapidOCR",
            frames_processed=1,
            frames_total=1,
        )

        with patch.multiple(
            kb,
            IMAGE_OCR_ENABLED=True,
            IMAGE_OCR_LANGUAGE="en",
            IMAGE_OCR_MAX_IMAGE_PIXELS=12_000_000,
            IMAGE_OCR_MAX_FRAMES=10,
        ), patch(
            "image_ocr.recognize_image_file", return_value=fake_result
        ) as recognise:
            result = kb.extract_file_result(path)

        recognise.assert_called_once_with(
            path,
            language="en",
            max_image_pixels=12_000_000,
            max_frames=10,
        )
        image = next(
            block for block in result.blocks
            if isinstance(block, structured_extraction.ImageBlock)
        )
        self.assertEqual(image.ocr_text, fake_result.text)
        self.assertEqual(image.ocr_engine, "Fake RapidOCR")
        self.assertAlmostEqual(image.ocr_confidence, 0.93)
        self.assertIn("OCR language en", image.location)
        self.assertIn("frames 1/1", image.location)
        self.assertIn(
            fake_result.text,
            structured_extraction.serialize_extraction(result),
        )
        self.assertEqual(len(result.assets), 1)
        self.assertEqual(result.assets[0].data, PNG_BYTES)

    def test_disabled_standalone_image_ocr_never_calls_the_engine(self):
        import image_ocr

        path = self.docs / "ordinary.png"
        path.write_bytes(PNG_BYTES)
        with patch.object(kb, "IMAGE_OCR_ENABLED", False), patch(
            "image_ocr.recognize_image_file",
            side_effect=AssertionError("OCR must remain idle while disabled"),
        ) as recognise:
            result = kb.extract_file_result(path)

        recognise.assert_not_called()
        image = next(
            block for block in result.blocks
            if isinstance(block, structured_extraction.ImageBlock)
        )
        self.assertEqual(image.ocr_text, "")
        self.assertEqual(len(result.assets), 1)

    def test_standalone_image_ocr_failure_keeps_original_asset_and_warning(self):
        path = self.docs / "broken-ocr.png"
        path.write_bytes(PNG_BYTES)

        with patch.multiple(
            kb,
            IMAGE_OCR_ENABLED=True,
            IMAGE_OCR_LANGUAGE="en",
            IMAGE_OCR_MAX_IMAGE_PIXELS=12_000_000,
            IMAGE_OCR_MAX_FRAMES=10,
        ), patch(
            "image_ocr.recognize_image_file",
            side_effect=RuntimeError("injected failure"),
        ):
            result = kb.extract_file_result(path)

        self.assertEqual(len(result.assets), 1)
        self.assertEqual(result.assets[0].data, PNG_BYTES)
        image = next(
            block for block in result.blocks
            if isinstance(block, structured_extraction.ImageBlock)
        )
        self.assertTrue(image.asset_id)
        self.assertEqual(image.ocr_text, "")
        self.assertTrue(any(
            warning.code == "image.ocr_failed"
            and warning.location == path.name
            for warning in result.warnings
        ))

    def test_image_ocr_profile_changes_only_standalone_image_sources(self):
        with patch.object(kb, "IMAGE_OCR_ENABLED", False):
            image_off = kb.extraction_profile_fingerprint(".png")
            pdf_before = kb.extraction_profile_fingerprint(".pdf")
            docx_before = kb.extraction_profile_fingerprint(".docx")
        with patch.object(kb, "IMAGE_OCR_ENABLED", True):
            image_on = kb.extraction_profile_fingerprint(".png")
            pdf_after = kb.extraction_profile_fingerprint(".pdf")
            docx_after = kb.extraction_profile_fingerprint(".docx")

        self.assertNotEqual(image_off, image_on)
        self.assertEqual(pdf_before, pdf_after)
        self.assertEqual(docx_before, docx_after)

    def test_docx_embedded_picture_keeps_heading_paragraph_and_caption_context(self):
        path = self.docs / "illustrated.docx"
        document = DocxDocument()
        document.add_heading("Anatomy", level=1)
        document.add_paragraph("The heart contains four chambers.")
        picture_paragraph = document.add_paragraph()
        picture = picture_paragraph.add_run().add_picture(io.BytesIO(PNG_BYTES))
        picture._inline.docPr.set("descr", "A labelled heart diagram")
        document.add_paragraph("Figure 1. The heart chambers.", style="Caption")
        document.save(path)

        result = kb.extract_file_result(path)
        images = [
            block for block in result.blocks
            if isinstance(block, structured_extraction.ImageBlock)
        ]
        self.assertEqual(len(images), 1)
        image = images[0]
        self.assertEqual(image.media_type, "image/png")
        self.assertEqual(image.alt_text, "A labelled heart diagram")
        self.assertEqual(image.section, "Anatomy")
        self.assertEqual(image.section_path, ("Anatomy",))
        self.assertEqual(image.context_text, "The heart contains four chambers.")
        self.assertEqual(image.caption, "Figure 1. The heart chambers.")
        self.assertEqual(len(result.assets), 1)
        self.assertEqual(result.assets[0].data, PNG_BYTES)

    def test_epub_preserves_two_occurrences_of_one_shared_image_and_chapter_context(self):
        path = self.docs / "illustrated.epub"
        write_epub(path)

        result = kb.extract_file_result(path)
        images = [
            block for block in result.blocks
            if isinstance(block, structured_extraction.ImageBlock)
        ]
        self.assertEqual(len(images), 2)
        self.assertEqual(len(result.assets), 1)
        self.assertEqual({image.asset_id for image in images}, {result.assets[0].asset_id})
        self.assertEqual(images[0].section, "The Heart")
        self.assertEqual(images[1].section, "Blood Flow")
        self.assertEqual(images[0].section_path, ("The Heart",))
        self.assertEqual(images[1].section_path, ("Blood Flow",))
        self.assertEqual(images[0].caption, "Four chambers of the human heart.")
        self.assertEqual(images[1].caption, "The same heart illustration is reused here.")
        self.assertIn("The heart moves blood", images[0].context_text)
        self.assertIn("right atrium", images[1].context_text)
        self.assertIn("OPS/text/chapter1.xhtml", images[0].location)
        self.assertIn("OPS/text/chapter2.xhtml", images[1].location)

        text, occurrences = structured_extraction.serialize_extraction_with_occurrences(result)
        self.assertEqual(len(occurrences), 2)
        for occurrence in occurrences:
            marker = text[occurrence.start_offset:occurrence.end_offset]
            self.assertIn(occurrence.block.asset_id, marker)
            self.assertIn(occurrence.block.section, marker)

    def test_pdf_image_resource_is_retained_with_page_and_surrounding_text(self):
        class FakeImage:
            data = PNG_BYTES
            name = "figure.png"

        page = SimpleNamespace(
            extract_text=lambda: "A page explains the heart and its chambers.",
            images={"/Im0": FakeImage()},
        )
        reader = SimpleNamespace(pages=[page])
        result = structured_extraction.extract_pdf(
            self.root / "synthetic.pdf",
            reader_factory=lambda _path: reader,
        )
        images = [
            block for block in result.blocks
            if isinstance(block, structured_extraction.ImageBlock)
        ]
        self.assertEqual(len(images), 1)
        self.assertEqual(images[0].media_type, "image/png")
        self.assertIn("PDF page 1", images[0].location)
        self.assertEqual(images[0].page_number, 1)
        self.assertIn("heart and its chambers", images[0].context_text)
        self.assertEqual(result.assets[0].data, PNG_BYTES)

    def test_over_limit_standalone_image_keeps_metadata_and_warns_without_failing(self):
        path = self.docs / "oversized.png"
        path.write_bytes(PNG_BYTES)

        result = structured_extraction.extract_standalone_image(path, max_bytes=8)
        self.assertEqual(result.assets, ())
        self.assertEqual(len(result.blocks), 1)
        self.assertIsInstance(result.blocks[0], structured_extraction.ImageBlock)
        self.assertEqual(result.blocks[0].alt_text, "oversized")
        self.assertEqual(result.blocks[0].source_member, path.name)
        self.assertTrue(any("asset limit" in warning.message for warning in result.warnings))

        with patch.object(kb, "MAX_IMAGE_ASSET_BYTES", 8):
            imported = kb.extract_file_result(path)
        self.assertEqual(imported.assets, ())
        self.assertEqual(len(imported.blocks), 1)
        self.assertTrue(imported.warnings)



    def test_import_entry_point_attaches_source_identity_hash_and_versions_in_memory(self):
        path = self.docs / "source-provenance.txt"
        raw = "Imported source – café".encode("utf-8")
        path.write_bytes(raw)

        result = kb.extract_file_result(path)

        self.assertEqual(result.source_identity, path.resolve().as_posix())
        self.assertEqual(result.source_sha256, hashlib.sha256(raw).hexdigest())
        self.assertEqual(
            result.block_schema_version,
            structured_extraction.EXTRACTION_BLOCK_SCHEMA_VERSION,
        )
        self.assertEqual(
            result.serializer_version,
            structured_extraction.CANONICAL_TEXT_SERIALIZER_VERSION,
        )
        self.assertEqual(
            structured_extraction.serialize_extraction(result),
            "Imported source – café",
        )

    def test_page_spans_survive_the_importer_image_limit_pass(self):
        result = structured_extraction.ExtractionResult(
            blocks=(structured_extraction.TextBlock("Page content"),),
            page_spans=(
                structured_extraction.PageSpan(
                    page_number=1,
                    start_offset=0,
                    end_offset=len("Page content"),
                    location="PDF page 1",
                ),
            ),
            source_identity="C:/temporary/source.pdf",
            source_sha256="a" * 64,
            block_schema_version=structured_extraction.EXTRACTION_BLOCK_SCHEMA_VERSION,
            serializer_version=structured_extraction.CANONICAL_TEXT_SERIALIZER_VERSION,
        )

        limited = kb._limit_image_extraction(result)
        self.assertEqual(limited.page_spans, result.page_spans)
        self.assertEqual(limited.source_identity, result.source_identity)
        self.assertEqual(limited.source_sha256, result.source_sha256)
        self.assertEqual(limited.block_schema_version, result.block_schema_version)
        self.assertEqual(limited.serializer_version, result.serializer_version)


    def test_standalone_image_survives_source_deletion_and_database_reopen(self):
        path = self.docs / "heart_diagram.png"
        path.write_bytes(PNG_BYTES)
        expected_hash = structured_extraction.hashlib.sha256(PNG_BYTES).hexdigest()

        with self.import_offline():
            imported = kb.import_documents()
        self.assertEqual(imported["new_documents"], 1)
        self.assertEqual(imported["new_image_assets"], 1)
        self.assertEqual(imported["new_image_occurrences"], 1)

        with kb.database() as db:
            document = db.execute(
                "SELECT id, extracted_text FROM documents WHERE filename = ?",
                (path.name,),
            ).fetchone()
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM image_assets").fetchone()[0],
                1,
            )
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM image_occurrences").fetchone()[0],
                1,
            )
        document_id = int(document["id"])
        self.assertIn(expected_hash, document["extracted_text"])
        self.assertEqual(len(kb.list_document_image_occurrences(document_id)), 1)

        path.unlink()
        kb.initialise_database()
        retained = kb.load_image_asset(expected_hash)
        self.assertIsNotNone(retained)
        self.assertEqual(retained["data"], PNG_BYTES)
        self.assertEqual(
            kb.list_document_image_occurrences(document_id)[0]["content_hash"],
            expected_hash,
        )

    def test_epub_import_deduplicates_asset_but_keeps_each_occurrence(self):
        path = self.docs / "illustrated.epub"
        write_epub(path)

        with self.import_offline():
            imported = kb.import_documents()

        self.assertEqual(imported["new_documents"], 1)
        self.assertEqual(imported["new_image_assets"], 1)
        self.assertEqual(imported["new_image_occurrences"], 2)
        with kb.database() as db:
            document_id = db.execute(
                "SELECT id FROM documents WHERE filename = ?",
                (path.name,),
            ).fetchone()["id"]
            self.assertEqual(db.execute("SELECT COUNT(*) FROM image_assets").fetchone()[0], 1)
        occurrences = kb.list_document_image_occurrences(int(document_id))
        self.assertEqual(len(occurrences), 2)
        self.assertEqual({item["content_hash"] for item in occurrences}, {
            structured_extraction.hashlib.sha256(PNG_BYTES).hexdigest()
        })
        for occurrence in occurrences:
            chunk_images = kb.list_image_occurrences_for_chunk(
                int(document_id),
                int(occurrence["text_start_offset"]),
                int(occurrence["text_end_offset"]),
            )
            self.assertTrue(any(item["id"] == occurrence["id"] for item in chunk_images))

        path.unlink()
        kb.initialise_database()
        self.assertEqual(len(kb.list_document_image_occurrences(int(document_id))), 2)
        self.assertEqual(
            kb.load_image_asset(structured_extraction.hashlib.sha256(PNG_BYTES).hexdigest())["data"],
            PNG_BYTES,
        )
        retained_structure = kb.load_source_extraction(str(path.resolve()))
        self.assertIsNotNone(retained_structure)
        retained_prose = [
            item["data"]["text"]
            for item in retained_structure["blocks"]
            if item["block_type"] == "text"
        ]
        self.assertTrue(any("heart moves blood" in text for text in retained_prose))
        retained_image_blocks = [
            item for item in retained_structure["blocks"]
            if item["block_type"] == "image"
        ]
        self.assertEqual(len(retained_image_blocks), 2)

    def test_epub_image_context_is_compacted_and_migrates_from_v2_after_source_loss(self):
        path = self.docs / "long-context.epub"
        long_context = "The surrounding source paragraph remains complete. " * 40
        write_epub(path, context_text=long_context)
        source_path = str(path.resolve())

        with self.import_offline():
            imported = kb.import_documents()

        self.assertEqual(imported["failed_sources"], 0)
        self.assertEqual(imported["new_image_occurrences"], 2)
        original = kb.load_source_extraction(source_path)
        self.assertIsNotNone(original)
        image_blocks = [
            item for item in original["blocks"]
            if item["block_type"] == "image"
        ]
        self.assertEqual(len(image_blocks), 2)
        self.assertIn(long_context[:120], image_blocks[0]["data"]["context_text"])

        # New v3 records must not repeat long context in source_blocks JSON.
        with kb.database() as db:
            raw_rows = db.execute(
                """
                SELECT block_index, block_json FROM source_blocks
                WHERE source_path = ? AND block_type = 'image'
                ORDER BY block_index
                """,
                (source_path,),
            ).fetchall()
            self.assertEqual(len(raw_rows), 2)
            for row in raw_rows:
                payload = json.loads(row["block_json"])
                self.assertEqual(payload["storage_format"], 3)

                # Long context is stored by canonical offsets; short context
                # stays inline because a range would cost more than the text.
                expanded = next(
                    item["data"] for item in image_blocks
                    if item["block_index"] == row["block_index"]
                )
                context_value = expanded["context_text"]
                if len(context_value.encode("utf-8")) >= 128:
                    self.assertNotIn("context_text", payload)
                    self.assertIn("context_text_range", payload)
                else:
                    self.assertEqual(payload.get("context_text"), context_value)
                    self.assertNotIn("context_text_range", payload)

                # Recreate a v2 on-disk image record for the migration test.
                v2_payload = {
                    key: value for key, value in expanded.items()
                    if key != "type"
                }
                v2_payload.update({"type": "image", "storage_format": 2})
                db.execute(
                    """
                    UPDATE source_blocks SET block_json = ?
                    WHERE source_path = ? AND block_index = ?
                    """,
                    (
                        json.dumps(v2_payload, ensure_ascii=False),
                        source_path,
                        row["block_index"],
                    ),
                )
            db.execute(
                "UPDATE source_extractions SET storage_format_version = 2 WHERE source_path = ?",
                (source_path,),
            )

        path.unlink()
        # Upgrade must use only canonical SQLite text; it may not reopen EPUBs.
        with patch.object(
            kb.shutil,
            "disk_usage",
            return_value=SimpleNamespace(
                total=2_000_000_000,
                used=0,
                free=2_000_000_000,
            ),
        ):
            compacted = kb._run_startup_structural_compaction()

        self.assertEqual(compacted, (1, 0))
        restored = kb.load_source_extraction(source_path)
        self.assertIsNotNone(restored)
        self.assertEqual(restored["storage_format_version"], 3)
        restored_images = [
            item for item in restored["blocks"]
            if item["block_type"] == "image"
        ]
        self.assertEqual(
            [item["data"] for item in restored_images],
            [item["data"] for item in image_blocks],
        )
        self.assertTrue(any(
            long_context[:120] in item["data"]["context_text"]
            for item in restored_images
        ))

        with kb.database() as db:
            stored = db.execute(
                """
                SELECT block_json FROM source_blocks
                WHERE source_path = ? AND block_type = 'image'
                ORDER BY block_index
                """,
                (source_path,),
            ).fetchall()
            for row, image_item in zip(stored, restored_images, strict=True):
                payload = json.loads(row["block_json"])
                context_value = image_item["data"]["context_text"]
                self.assertEqual(payload["storage_format"], 3)
                if len(context_value.encode("utf-8")) >= 128:
                    self.assertNotIn("context_text", payload)
                    self.assertIn("context_text_range", payload)
                else:
                    self.assertEqual(payload.get("context_text"), context_value)
                    self.assertNotIn("context_text_range", payload)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM image_assets").fetchone()[0], 1)
            self.assertEqual(
                db.execute(
                    "SELECT COUNT(*) FROM image_occurrences WHERE source_path = ?",
                    (source_path,),
                ).fetchone()[0],
                2,
            )

    def test_epub_occurrence_context_uses_canonical_ranges_and_survives_source_loss(self):
        path = self.docs / "long-occurrence-context.epub"
        long_context = (
            "This chapter context keeps Unicode, café, Māori words and 🫀 intact. "
            * 40
        )
        write_epub(path, context_text=long_context)
        extraction = kb.extract_file_result(path)
        _canonical, _block_spans, image_spans = (
            structured_extraction.serialize_extraction_with_block_spans(extraction)
        )
        expected_by_block = {
            item.block_index: item.block.context_text[:8000]
            for item in image_spans
        }
        self.assertTrue(any(
            len(value.encode("utf-8")) >= 128
            for value in expected_by_block.values()
        ))

        with self.import_offline():
            imported = kb.import_documents()
        self.assertEqual(imported["failed_sources"], 0)
        self.assertEqual(imported["new_image_occurrences"], 2)

        with kb.database() as db:
            document = db.execute(
                "SELECT id, extracted_text FROM documents WHERE filename = ?",
                (path.name,),
            ).fetchone()
            document_id = int(document["id"])
            canonical_text = str(document["extracted_text"])
            raw_rows = db.execute(
                """
                SELECT block_index, context_text, context_start_offset,
                       context_end_offset, context_leading_whitespace,
                       context_trailing_whitespace, context_compaction_attempted
                FROM image_occurrences WHERE document_id = ? ORDER BY block_index
                """,
                (document_id,),
            ).fetchall()

        self.assertEqual(len(raw_rows), 2)
        for row in raw_rows:
            expected = expected_by_block[int(row["block_index"])]
            self.assertEqual(row["context_compaction_attempted"], 1)
            if len(expected.encode("utf-8")) >= 128:
                self.assertEqual(row["context_text"], "")
                self.assertIsNotNone(row["context_start_offset"])
                self.assertIsNotNone(row["context_end_offset"])
                start = int(row["context_start_offset"])
                end = int(row["context_end_offset"])
                self.assertEqual(canonical_text[start:end], expected.strip())
                self.assertEqual(
                    row["context_leading_whitespace"]
                    + canonical_text[start:end]
                    + row["context_trailing_whitespace"],
                    expected,
                )
            else:
                self.assertEqual(row["context_text"], expected)
                self.assertIsNone(row["context_start_offset"])
                self.assertIsNone(row["context_end_offset"])

        public_rows = kb.list_document_image_occurrences(document_id)
        self.assertEqual(
            {int(item["block_index"]): item["context_text"] for item in public_rows},
            expected_by_block,
        )
        chunk_rows = kb.list_image_occurrences_for_chunk(
            document_id, 0, len(canonical_text)
        )
        self.assertEqual(
            {int(item["block_index"]): item["context_text"] for item in chunk_rows},
            expected_by_block,
        )

        # Source deletion must not affect the occurrence context or image BLOB.
        path.unlink()
        kb.initialise_database()
        retained = kb.list_document_image_occurrences(document_id)
        self.assertEqual(
            {int(item["block_index"]): item["context_text"] for item in retained},
            expected_by_block,
        )
        retained_chunk_rows = kb.list_image_occurrences_for_chunk(
            document_id, 0, len(canonical_text)
        )
        self.assertEqual(
            {int(item["block_index"]): item["context_text"] for item in retained_chunk_rows},
            expected_by_block,
        )
        self.assertEqual(
            kb.load_image_asset(hashlib.sha256(PNG_BYTES).hexdigest())["data"],
            PNG_BYTES,
        )

    def test_legacy_occurrence_context_migration_defers_on_low_space_and_keeps_unmappable_text(self):
        path = self.docs / "legacy-occurrence-context.epub"
        write_epub(
            path,
            context_text=("A long chapter paragraph requiring exact context recovery. " * 35),
        )
        source_path = str(path.resolve())
        with self.import_offline():
            imported = kb.import_documents()
        self.assertEqual(imported["failed_sources"], 0)

        with kb.database() as db:
            document_id = int(db.execute(
                "SELECT id FROM documents WHERE filename = ?",
                (path.name,),
            ).fetchone()["id"])
            rows = db.execute(
                "SELECT id FROM image_occurrences WHERE source_path = ? ORDER BY block_index",
                (source_path,),
            ).fetchall()
        expected_rows = kb.list_document_image_occurrences(document_id)
        expected_by_id = {int(item["id"]): item["context_text"] for item in expected_rows}
        self.assertEqual(len(rows), 2)

        # Simulate an old inline value and a long context not represented inside
        # the canonical image block (as with a native PDF page resource).
        unmatched = (
            "Native page context retained inline because no canonical label exists. " * 5
        )
        with kb.database() as db:
            db.execute(
                """
                UPDATE image_occurrences
                SET context_text = ?, context_start_offset = NULL,
                    context_end_offset = NULL, context_leading_whitespace = '',
                    context_trailing_whitespace = '', context_compaction_attempted = 0
                WHERE id = ?
                """,
                (expected_by_id[int(rows[0]["id"])], int(rows[0]["id"])),
            )
            db.execute(
                """
                UPDATE image_occurrences
                SET context_text = ?, context_start_offset = NULL,
                    context_end_offset = NULL, context_leading_whitespace = '',
                    context_trailing_whitespace = '', context_compaction_attempted = 0
                WHERE id = ?
                """,
                (unmatched, int(rows[1]["id"])),
            )

        # Delete the source before migration. Low free space must defer the
        # complete source/document group without altering either context value.
        path.unlink()
        with patch.object(
            kb.shutil,
            "disk_usage",
            return_value=SimpleNamespace(
                total=1_000_000_000, used=999_000_000, free=1_000_000
            ),
        ):
            with kb.database() as db:
                deferred = kb._compact_legacy_image_occurrence_contexts(db)
        self.assertEqual(deferred, (0, 0, 1))
        with kb.database() as db:
            untouched = db.execute(
                "SELECT context_text, context_compaction_attempted "
                "FROM image_occurrences WHERE source_path = ? ORDER BY block_index",
                (source_path,),
            ).fetchall()
        self.assertEqual([row["context_compaction_attempted"] for row in untouched], [0, 0])
        self.assertEqual(untouched[0]["context_text"], expected_by_id[int(rows[0]["id"])])
        self.assertEqual(untouched[1]["context_text"], unmatched)

        with patch.object(
            kb.shutil,
            "disk_usage",
            return_value=SimpleNamespace(
                total=2_000_000_000, used=0, free=2_000_000_000
            ),
        ):
            with kb.database() as db:
                migrated = kb._compact_legacy_image_occurrence_contexts(db)
        self.assertEqual(migrated, (1, 1, 0))

        with kb.database() as db:
            migrated_rows = db.execute(
                """
                SELECT id, context_text, context_start_offset, context_end_offset,
                       context_compaction_attempted
                FROM image_occurrences WHERE source_path = ? ORDER BY block_index
                """,
                (source_path,),
            ).fetchall()
        self.assertEqual(migrated_rows[0]["context_text"], "")
        self.assertIsNotNone(migrated_rows[0]["context_start_offset"])
        self.assertEqual(migrated_rows[1]["context_text"], unmatched)
        self.assertIsNone(migrated_rows[1]["context_start_offset"])
        self.assertEqual([row["context_compaction_attempted"] for row in migrated_rows], [1, 1])
        migrated_contexts = {
            int(item["id"]): item["context_text"]
            for item in kb.list_document_image_occurrences(document_id)
        }
        self.assertEqual(
            migrated_contexts[int(rows[0]["id"])],
            expected_by_id[int(rows[0]["id"])],
        )
        self.assertEqual(migrated_contexts[int(rows[1]["id"])], unmatched)

    def test_reimport_without_embedded_image_preserves_previous_version_asset_links(self):
        path = self.docs / "changing-book.epub"
        write_epub(path)
        asset_hash = hashlib.sha256(PNG_BYTES).hexdigest()

        with self.import_offline():
            first_import = kb.import_documents()
        self.assertEqual(first_import["new_documents"], 1)

        with kb.database() as db:
            original_document_id = int(
                db.execute(
                    "SELECT document_id FROM source_files WHERE path = ?",
                    (str(path.resolve()),),
                ).fetchone()["document_id"]
            )
        original_occurrences = kb.list_document_image_occurrences(original_document_id)
        self.assertEqual(len(original_occurrences), 2)
        self.assertEqual({item["content_hash"] for item in original_occurrences}, {asset_hash})

        # The same path is replaced by a revised EPUB which no longer embeds
        # the illustration. Its previous imported document remains historical
        # knowledge, including the original image BLOB and occurrence links.
        write_epub(path, include_images=False)
        with self.import_offline():
            second_import = kb.import_documents(force=True)
        self.assertEqual(second_import["failed_sources"], 0)

        with kb.database() as db:
            revised_document_id = int(
                db.execute(
                    "SELECT document_id FROM source_files WHERE path = ?",
                    (str(path.resolve()),),
                ).fetchone()["document_id"]
            )
        self.assertNotEqual(original_document_id, revised_document_id)
        self.assertEqual(
            kb.list_document_image_occurrences(original_document_id),
            original_occurrences,
        )
        self.assertEqual(kb.list_document_image_occurrences(revised_document_id), [])
        retained_asset = kb.load_image_asset(asset_hash)
        self.assertIsNotNone(retained_asset)
        self.assertEqual(retained_asset["data"], PNG_BYTES)

    def test_online_sqlite_backup_preserves_image_blobs_and_occurrence_links(self):
        path = self.docs / "backup-book.epub"
        write_epub(path)

        with self.import_offline():
            result = kb.import_documents()
        self.assertEqual(result["new_image_assets"], 1)
        self.assertEqual(result["new_image_occurrences"], 2)

        backup_path = self.root / "knowledge-backup.sqlite3"
        with closing(sqlite3.connect(kb.DATABASE_FILE)) as source, closing(
            sqlite3.connect(backup_path)
        ) as backup:
            source.backup(backup, pages=32, sleep=0.01)

        with closing(sqlite3.connect(backup_path)) as restored:
            self.assertEqual(
                restored.execute("PRAGMA integrity_check").fetchone()[0],
                "ok",
            )
            self.assertEqual(
                restored.execute("PRAGMA foreign_key_check").fetchall(),
                [],
            )
            asset_rows = restored.execute(
                "SELECT content_hash, media_type, byte_size, data FROM image_assets"
            ).fetchall()
            occurrence_count = restored.execute(
                "SELECT COUNT(*) FROM image_occurrences"
            ).fetchone()[0]

        self.assertEqual(len(asset_rows), 1)
        self.assertEqual(occurrence_count, 2)
        content_hash, media_type, byte_size, data = asset_rows[0]
        self.assertEqual(media_type, "image/png")
        self.assertEqual(len(data), byte_size)
        self.assertEqual(
            structured_extraction.hashlib.sha256(data).hexdigest(),
            content_hash,
        )
        self.assertEqual(data, PNG_BYTES)

    def test_image_failure_rolls_back_document_source_and_asset_records_together(self):
        path = self.docs / "atomic.png"
        path.write_bytes(PNG_BYTES)

        with self.import_offline(), patch.object(
            kb,
            "_store_image_extraction",
            side_effect=sqlite3.OperationalError("injected image-store failure"),
        ):
            result = kb.import_documents()

        self.assertEqual(result["failed_sources"], 1)
        with kb.database() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM documents").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM source_files").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM image_assets").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM image_occurrences").fetchone()[0], 0)

    def test_pre_image_source_rows_are_migrated_and_reprocessed(self):
        legacy_path = self.root / "legacy.sqlite3"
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
                    imported_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                """
            )
            legacy.commit()
        finally:
            legacy.close()
        current_path = kb.DATABASE_FILE
        kb.DATABASE_FILE = legacy_path
        try:
            kb.initialise_database()
            with kb.database() as db:
                columns = {row["name"] for row in db.execute("PRAGMA table_info(source_files)")}
                self.assertIn("extraction_version", columns)
                self.assertIn("extraction_profile", columns)
                self.assertIsNotNone(
                    db.execute(
                        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'source_extractions'"
                    ).fetchone()
                )
                self.assertIsNotNone(
                    db.execute(
                        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'source_blocks'"
                    ).fetchone()
                )
                self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 6)
                chunk_columns = {
                    row["name"] for row in db.execute("PRAGMA table_info(chunks)")
                }
                self.assertIn("chunk_context", chunk_columns)
                self.assertIn("chunk_layout_version", chunk_columns)
                self.assertIsNotNone(
                    db.execute(
                        "SELECT 1 FROM sqlite_master WHERE type = 'table' "
                        "AND name = 'chunk_rebuild_staging'"
                    ).fetchone()
                )
            kb.initialise_database()
            with kb.database() as db:
                self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 6)
                self.assertEqual(
                    db.execute("SELECT COUNT(*) FROM chunk_rebuild_staging").fetchone()[0],
                    0,
                )
        finally:
            kb.DATABASE_FILE = current_path

        source = self.docs / "pre-image.txt"
        source.write_text("Existing text knowledge remains unchanged.", encoding="utf-8")
        metadata = source.stat()
        with kb.database() as db:
            db.execute(
                """
                INSERT INTO documents(content_hash, filename, extracted_text)
                VALUES (?, ?, ?)
                """,
                (
                    kb.hashlib.sha256(b"Existing text knowledge remains unchanged.").hexdigest(),
                    source.name,
                    "Existing text knowledge remains unchanged.",
                ),
            )
            document_id = db.execute("SELECT last_insert_rowid()").fetchone()[0]
            db.execute(
                """
                INSERT INTO source_files(path, document_id, file_mtime_ns, file_size, extraction_version)
                VALUES (?, ?, ?, ?, 0)
                """,
                (str(source.resolve()), document_id, metadata.st_mtime_ns, metadata.st_size),
            )

        with self.import_offline(), patch.object(kb, "FILE_STABILITY_CHECK_SECONDS", 0):
            result = kb.import_documents(automatic=True, verify_unchanged_content=False)
        self.assertEqual(result["failed_sources"], 0)
        with kb.database() as db:
            profile = db.execute(
                "SELECT extraction_profile FROM source_files WHERE path = ?",
                (str(source.resolve()),),
            ).fetchone()[0]
        self.assertEqual(profile, kb.extraction_profile_fingerprint())
        self.assertRegex(profile, r"^[0-9a-f]{64}$")

    def test_corrupt_image_blob_is_detected_on_read(self):
        path = self.docs / "corruption.png"
        path.write_bytes(PNG_BYTES)
        digest = structured_extraction.hashlib.sha256(PNG_BYTES).hexdigest()
        with self.import_offline():
            kb.import_documents()
        with kb.database() as db:
            db.execute(
                "UPDATE image_assets SET data = ? WHERE content_hash = ?",
                (sqlite3.Binary(b"corrupt"), digest),
            )
        with self.assertRaisesRegex(sqlite3.DatabaseError, "byte length|SHA-256"):
            kb.load_image_asset(digest)


if __name__ == "__main__":
    unittest.main()
