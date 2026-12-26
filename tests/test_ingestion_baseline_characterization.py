"""Regression fixtures for table extraction behaviour across source formats.

The DOCX, HTML, CSV, Markdown and PDF cases retain the original failure modes
as positive assertions for the source-faithful extraction contract.
"""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from docx import Document as DocxDocument
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

import lantern_kb as kb


class IngestionBaselineCharacterizationTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_docx_paragraphs_and_tables_keep_source_reading_order(self):
        source = self.root / "reading-order.docx"
        document = DocxDocument()
        document.add_paragraph("PARAGRAPH_BEFORE_TABLE")
        table = document.add_table(rows=1, cols=1)
        table.cell(0, 0).text = "TABLE_IN_MIDDLE"
        document.add_paragraph("PARAGRAPH_AFTER_TABLE")
        document.save(source)
        extracted = kb.extract_file_text(source)
        before = extracted.index("PARAGRAPH_BEFORE_TABLE")
        after = extracted.index("PARAGRAPH_AFTER_TABLE")
        middle = extracted.index("TABLE_IN_MIDDLE")
        self.assertLess(before, middle)
        self.assertLess(middle, after)

    def test_docx_empty_table_cells_keep_their_column_positions(self):
        source = self.root / "empty-cell.docx"
        document = DocxDocument()
        table = document.add_table(rows=1, cols=3)
        table.cell(0, 0).text = "LEFT_VALUE"
        table.cell(0, 1).text = ""
        table.cell(0, 2).text = "RIGHT_VALUE"
        document.save(source)
        extracted = kb.extract_file_text(source)
        self.assertIn(
            '"Column 1"="LEFT_VALUE" | "Column 2"="" | "Column 3"="RIGHT_VALUE"',
            extracted,
        )

    def test_html_table_headers_are_mapped_to_their_values(self):
        source = self.root / "table.html"
        source.write_text(
            """<!doctype html><html><body><table>
            <thead><tr><th>Year</th><th>Period</th><th>Return date</th></tr></thead>
            <tbody><tr><td>2025</td><td>Q1</td><td>31 March 2025</td></tr></tbody>
            </table></body></html>""",
            encoding="utf-8",
        )
        extracted = kb.extract_file_text(source)
        self.assertIn('Headers (source-confirmed: html-thead-or-th):', extracted)
        self.assertIn('"Return date"="31 March 2025"', extracted)
        self.assertLess(extracted.index('"Year"'), extracted.index('"2025"'))

    def test_csv_quoted_comma_remains_inside_its_original_cell(self):
        source = self.root / "returns.csv"
        source.write_text(
            'Year,Period,Return date\n2025,Q1,"March 31, 2025"\n',
            encoding="utf-8",
            newline="",
        )
        extracted = kb.extract_file_text(source)
        self.assertIn("No source-confirmed header row", extracted)
        self.assertIn('"Column 3"="March 31, 2025"', extracted)
        self.assertIn('Row 1: "Column 1"="Year"', extracted)


    def test_csv_header_mapping_requires_explicit_first_row_setting(self):
        source = self.root / "configured-header.csv"
        source.write_text(
            "Year,Period\\n2025,Q1\\n",
            encoding="utf-8",
            newline="",
        )
        with patch.object(kb, "CSV_HEADER_MODE", "first_row"):
            extracted = kb.extract_file_text(source)
        self.assertIn("source-confirmed: explicit-config-first-row", extracted)
        self.assertIn('"Year"="2025" | "Period"="Q1"', extracted)

    def test_markdown_pipe_table_is_parsed_only_with_a_separator_row(self):
        source = self.root / "annual-report.md"
        original = "# Annual return dates\n\n| Year | Period | Return date |\n| --- | --- | --- |\n| 2025 | Q1 | 31 March 2025 |\n"
        source.write_text(original, encoding="utf-8")
        extracted = kb.extract_file_text(source)
        self.assertIn("Headers (source-confirmed: markdown-table-syntax)", extracted)
        self.assertIn('"Return date"="31 March 2025"', extracted)
        self.assertIn("Annual return dates", extracted)

    def test_native_pdf_text_extraction_remains_available(self):
        source = self.root / "native-text.pdf"
        expected = "Native PDF text remains searchable without OCR."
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
        escaped = expected.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        stream.set_data(f"BT /F1 12 Tf 30 200 Td ({escaped}) Tj ET".encode("ascii"))
        page[NameObject("/Contents")] = writer._add_object(stream)
        with source.open("wb") as handle:
            writer.write(handle)
        extracted = kb.extract_file_text(source)
        self.assertIn(expected, extracted)


if __name__ == "__main__":
    unittest.main()
