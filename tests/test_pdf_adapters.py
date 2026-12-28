"""Regression tests for replaceable PDF layout and OCR adapters."""

from __future__ import annotations

import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

import pdf_adapters
import structured_extraction


def write_ruled_three_column_pdf(path: Path) -> None:
    """Create a deterministic native PDF with a ruled, wrapped three-column table."""
    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)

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

    commands = []

    def text(value: str, x: int, y: int) -> None:
        escaped = (
            value.replace("\\", "\\\\")
            .replace("(", "\\(")
            .replace(")", "\\)")
        )
        commands.append(f"BT /F1 10 Tf {x} {y} Td ({escaped}) Tj ET")

    text("Intro paragraph before the ruled table.", 40, 750)
    text("We would like our children", 48, 684)
    text("to:", 48, 668)
    text("We would like our parents and", 224, 684)
    text("carers to:", 224, 668)
    text("We would like our governors and", 400, 684)
    text("teaching community to:", 400, 668)

    body_rows = (
        (
            "~ Develop a love of learning!",
            "~ Support a love of learning!",
            "~ Instil a love of learning!",
        ),
        (
            "~ Feel safe and secure",
            "~ Feel valued as partners",
            "~ Be committed to their profession",
        ),
        (
            "~ Become independent learners",
            "~ Support their child's learning",
            "~ Be approachable and positive",
        ),
        (
            "~ Be resilient and ambitious",
            "~ Work as a team",
            "~ Be inspirational role models",
        ),
        (
            "~ Be inspired and inspire others",
            "~ Support wellbeing",
            "~ Promote confidence and creativity",
        ),
    )
    row_y = (620, 556, 492, 428, 364)
    for y, row in zip(row_y, body_rows):
        for x, value in zip((48, 224, 400), row):
            text(value, x, y)

    # Draw a closed 3-column x 6-row grid. The parser must use these actual
    # vector boundaries rather than guessing columns from line spacing.
    commands.append("q 0.7 w")
    for x in (40, 216, 392, 568):
        commands.append(f"{x} 340 m {x} 700 l S")
    for y in (700, 636, 572, 508, 444, 380, 340):
        commands.append(f"40 {y} m 568 {y} l S")
    commands.append("Q")
    text("Closing paragraph after the ruled table.", 40, 300)

    stream = DecodedStreamObject()
    stream.set_data("\n".join(commands).encode("ascii"))
    page[NameObject("/Contents")] = writer._add_object(stream)
    with path.open("wb") as handle:
        writer.write(handle)


class _BrokenLayoutSession(pdf_adapters.PdfLayoutSession):
    def extract_page(self, page_number: int, *, max_text_bytes=None):
        raise RuntimeError("synthetic layout failure")

    def close(self):
        self.closed = True


class _BrokenLayoutAdapter(pdf_adapters.PdfLayoutAdapter):
    adapter_id = "broken_test_layout"
    display_name = "Broken test layout adapter"

    def open_document(self, path: Path):
        return _BrokenLayoutSession()


class PdfAdapterTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_layout_and_ocr_registries_are_independent_and_selectable(self):
        self.assertEqual(
            pdf_adapters.available_layout_adapters(),
            ("pdfplumber", "pypdf_legacy"),
        )
        self.assertEqual(pdf_adapters.available_ocr_adapters(), ("rapidocr",))
        self.assertEqual(
            pdf_adapters.get_layout_adapter("pypdf_legacy").adapter_id,
            "pypdf_legacy",
        )
        self.assertEqual(
            pdf_adapters.get_ocr_adapter("rapidocr").adapter_id,
            "rapidocr",
        )
        self.assertNotEqual(
            pdf_adapters.get_layout_adapter("pdfplumber"),
            pdf_adapters.get_ocr_adapter("rapidocr"),
        )

    def test_pdf_table_region_pads_short_rows_without_shifting_empty_cells(self):
        region = pdf_adapters.PdfTableRegion(
            rows=(("A", "", "C"), ("D", "E")),
            bbox=(10, 20, 210, 120),
        )
        self.assertEqual(region.rows, (("A", "", "C"), ("D", "E", "")))
        with self.assertRaisesRegex(ValueError, "positive page-relative area"):
            pdf_adapters.PdfTableRegion(
                rows=(("A", "B"),),
                bbox=(10, 20, 10, 120),
            )

    def test_pdfplumber_extracts_wrapped_cells_and_preserves_page_reading_order(self):
        path = self.root / "ruled-three-column.pdf"
        write_ruled_three_column_pdf(path)
        adapter = pdf_adapters.get_layout_adapter("pdfplumber")
        result = structured_extraction.extract_pdf(path, layout_adapter=adapter)

        tables = [
            block for block in result.blocks
            if isinstance(block, structured_extraction.TableBlock)
        ]
        self.assertEqual(len(tables), 1)
        table = tables[0]
        self.assertEqual(table.page_number, 1)
        self.assertEqual(
            table.rows[0],
            (
                "We would like our children to:",
                "We would like our parents and carers to:",
                "We would like our governors and teaching community to:",
            ),
        )
        self.assertEqual(table.header_source, "")
        self.assertEqual(table.headers, ())

        text = structured_extraction.serialize_extraction(result)
        self.assertIn("Intro paragraph before the ruled table.", text)
        self.assertIn("Closing paragraph after the ruled table.", text)
        self.assertIn("No source-confirmed header row", text)
        self.assertIn("~ Support a love of learning!", text)
        self.assertLess(
            text.index("Intro paragraph before the ruled table."),
            text.index("[TABLE 1:"),
        )
        self.assertLess(
            text.index("[TABLE 1:"),
            text.index("Closing paragraph after the ruled table."),
        )
        self.assertEqual(
            text.count("We would like our parents and carers to:"),
            1,
        )

    def test_pdf_image_context_is_retained_as_metadata_not_serialized_twice(self):
        context = "Native page text already appears in text/table blocks."
        image = structured_extraction.ImageBlock(
            context_text=context,
            location="PDF page 1, image resource /Im0",
            asset_id="a" * 64,
            media_type="image/jpeg",
        )
        result = structured_extraction.ExtractionResult((image,))
        serialized = structured_extraction.serialize_extraction(result)

        self.assertEqual(image.context_text, context)
        self.assertNotIn("Nearby source text:", serialized)
        self.assertIn("Image asset SHA-256:", serialized)
        self.assertIn("PDF page 1", serialized)

    def test_layout_adapter_failure_keeps_native_text_and_legacy_table_fallback(self):
        path = self.root / "layout-fallback.pdf"
        write_ruled_three_column_pdf(path)
        result = structured_extraction.extract_pdf(
            path,
            layout_adapter=_BrokenLayoutAdapter(),
        )
        text = structured_extraction.serialize_extraction(result)

        self.assertIn("pdf.layout_adapter_failed", {item.code for item in result.warnings})
        self.assertIn("Intro paragraph before the ruled table.", text)
        self.assertIn("Closing paragraph after the ruled table.", text)
        self.assertIn("We would like our parents and", text)
        self.assertIn("carers to:", text)
        self.assertTrue(
            any(isinstance(block, structured_extraction.TableBlock) for block in result.blocks)
        )

    def test_legacy_layout_adapter_remains_a_selectable_fallback(self):
        path = self.root / "legacy-layout.pdf"
        write_ruled_three_column_pdf(path)
        result = structured_extraction.extract_pdf(
            path,
            layout_adapter=pdf_adapters.get_layout_adapter("pypdf_legacy"),
        )
        text = structured_extraction.serialize_extraction(result)
        self.assertIn("Intro paragraph before the ruled table.", text)
        self.assertIn("Closing paragraph after the ruled table.", text)
        self.assertTrue(
            any(isinstance(block, structured_extraction.TableBlock) for block in result.blocks)
        )

    def test_shared_ocr_dedup_removes_reflowed_duplicates_but_keeps_new_sentences(self):
        native = (
            "The native PDF passage explains why families should check "
            "the gate before leaving."
        )
        recognised = (
            "The native PDF passage explains why families should\n"
            "check the gate before leaving.\n"
            "A handwritten note says return tomorrow."
        )
        additions = pdf_adapters.deduplicate_ocr_text(native, recognised)
        self.assertEqual(additions, "A handwritten note says return tomorrow.")

    def test_shared_ocr_dedup_tolerates_one_typo_without_dropping_new_words(self):
        native = "The community welcomes everyone at the school."
        duplicate_with_typo = "The communitx welcomes everyone at the school."
        self.assertEqual(
            pdf_adapters.deduplicate_ocr_text(native, duplicate_with_typo),
            "",
        )

        extended_sentence = "The school welcomes all families and visitors."
        self.assertEqual(
            pdf_adapters.deduplicate_ocr_text(
                "The school welcomes all families.",
                extended_sentence,
            ),
            extended_sentence,
        )

    def test_rapidocr_adapter_bridges_the_future_pdf_ocr_session_contract(self):
        class FakeLocalResult:
            text = "Previously unseen scanned text."
            mean_confidence = 0.91
            engine = "fake-local-ocr"

        class FakeLocalSession:
            closed = False

            def recognize_page(self, page_number):
                self.page_number = page_number
                return FakeLocalResult()

            def close(self):
                self.closed = True

        local_session = FakeLocalSession()
        module = types.ModuleType("pdf_ocr")
        module.PdfOcrSession = lambda *args, **kwargs: local_session

        with patch.dict("sys.modules", {"pdf_ocr": module}):
            session = pdf_adapters.get_ocr_adapter("rapidocr").open_document(
                self.root / "scanned.pdf",
                language="en",
                dpi=220,
                max_page_pixels=12_000_000,
            )
            result = session.recognize_page(3)
            session.close()

        self.assertEqual(result, pdf_adapters.PdfOcrResult(
            text="Previously unseen scanned text.",
            mean_confidence=0.91,
            engine="fake-local-ocr",
        ))
        self.assertEqual(local_session.page_number, 3)
        self.assertTrue(local_session.closed)


if __name__ == "__main__":
    unittest.main()
