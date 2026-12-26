"""Contract tests for deterministic document blocks and table serialization."""

import tempfile
import unittest
from pathlib import Path

from docx import Document
from docx.oxml import OxmlElement

import structured_extraction as extraction


class StructuredExtractionTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_docx_reading_order_and_blank_cells_are_preserved(self):
        path = self.root / "ordered.docx"
        document = Document()
        document.add_paragraph("BEFORE_TABLE")
        table = document.add_table(rows=1, cols=3)
        table.cell(0, 0).text = "LEFT"
        table.cell(0, 1).text = ""
        table.cell(0, 2).text = "RIGHT"
        document.add_paragraph("AFTER_TABLE")
        document.save(path)

        text = extraction.serialize_extraction(extraction.extract_docx(path))
        self.assertLess(text.index("BEFORE_TABLE"), text.index("[TABLE 1"))
        self.assertLess(text.index("[TABLE 1"), text.index("AFTER_TABLE"))
        self.assertIn(
            '"Column 1"="LEFT" | "Column 2"="" | "Column 3"="RIGHT"',
            text,
        )

    def test_explicit_docx_header_maps_values_to_the_correct_columns(self):
        path = self.root / "headers.docx"
        document = Document()
        table = document.add_table(rows=2, cols=2)
        table.cell(0, 0).text = "Year"
        table.cell(0, 1).text = "Return date"
        table.cell(1, 0).text = "2025"
        table.cell(1, 1).text = "31 March 2025"

        header_properties = table.rows[0]._tr.get_or_add_trPr()
        header_properties.append(OxmlElement("w:tblHeader"))
        document.save(path)

        text = extraction.serialize_extraction(extraction.extract_docx(path))
        self.assertIn(
            'Headers (marked as a header in the source): "Year" | "Return date"',
            text,
        )
        self.assertIn(
            'Row 1: "Year"="2025" | "Return date"="31 March 2025"',
            text,
        )

    def test_table_values_with_quotes_and_newlines_are_unambiguous(self):
        result = extraction.ExtractionResult(
            blocks=(
                extraction.TableBlock(
                    headers=("Name", "Notes"),
                    header_source="source-marked",
                    rows=(('O"Brien', "first line\nsecond line | with a pipe"),),
                ),
            )
        )
        text = extraction.serialize_extraction(result)
        self.assertIn('"Name"="O\\"Brien"', text)
        self.assertIn('"Notes"="first line\\nsecond line | with a pipe"', text)

    def test_image_block_serializes_alt_caption_ocr_and_provenance(self):
        result = extraction.ExtractionResult(
            blocks=(
                extraction.ImageBlock(
                    alt_text="Quarterly revenue chart",
                    caption="Figure 2",
                    ocr_text="Q1: 120; Q2: 145",
                    asset_id="sha256:example",
                    media_type="image/png",
                    location="page 4, paragraph 2",
                    ocr_engine="local-test-engine",
                    ocr_confidence=0.975,
                ),
            )
        )
        text = extraction.serialize_extraction(result)
        for expected in (
            "Alternative text: Quarterly revenue chart",
            "Caption: Figure 2",
            "Recognised text (OCR): Q1: 120; Q2: 145",
            "Image asset: sha256:example",
            "Media type: image/png",
            "Image location: page 4, paragraph 2",
            "OCR engine: local-test-engine",
            "OCR confidence: 0.975",
        ):
            self.assertIn(expected, text)

    def test_serialized_output_obeys_utf8_byte_limit(self):
        result = extraction.ExtractionResult(
            blocks=(extraction.TextBlock("A short document."),)
        )
        with self.assertRaisesRegex(ValueError, "configured per-document limit"):
            extraction.serialize_extraction(result, max_bytes=4)


if __name__ == "__main__":
    unittest.main()
