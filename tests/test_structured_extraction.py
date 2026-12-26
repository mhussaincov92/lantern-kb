"""Focused regression matrix for structured table extraction across formats."""

import tempfile
import unittest
from pathlib import Path

from docx import Document
from docx.oxml import OxmlElement
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

import structured_extraction as extraction


class StructuredExtractionTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)

    def tearDown(self):
        self.temp_dir.cleanup()

    @staticmethod
    def _write_native_pdf(path: Path, positioned_text: list[tuple[str, float, float]]) -> None:
        writer = PdfWriter()
        page = writer.add_blank_page(width=500, height=400)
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
        for value, x, y in positioned_text:
            escaped = (
                value.replace("\\", "\\\\")
                .replace("(", "\\(")
                .replace(")", "\\)")
            )
            commands.append(f"BT /F1 10 Tf {x:g} {y:g} Td ({escaped}) Tj ET")
        stream = DecodedStreamObject()
        stream.set_data("\n".join(commands).encode("ascii"))
        page[NameObject("/Contents")] = writer._add_object(stream)
        with path.open("wb") as handle:
            writer.write(handle)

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
        self.assertIn('"Column 1"="LEFT" | "Column 2"="" | "Column 3"="RIGHT"', text)

    def test_docx_explicit_header_row_maps_values_to_correct_columns(self):
        path = self.root / "headers.docx"
        document = Document()
        table = document.add_table(rows=2, cols=2)
        table.cell(0, 0).text = "Year"
        table.cell(0, 1).text = "Return date"
        table.cell(1, 0).text = "2025"
        table.cell(1, 1).text = "31 March 2025"
        table.rows[0]._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
        document.save(path)

        text = extraction.serialize_extraction(extraction.extract_docx(path))
        self.assertIn("Headers (source-confirmed: source-marked)", text)
        self.assertIn('Row 1: "Year"="2025" | "Return date"="31 March 2025"', text)

    def test_docx_unmarked_first_row_is_not_guessed_as_a_header(self):
        path = self.root / "no-header.docx"
        document = Document()
        table = document.add_table(rows=2, cols=2)
        table.cell(0, 0).text = "2025"
        table.cell(0, 1).text = "Q1"
        table.cell(1, 0).text = "2026"
        table.cell(1, 1).text = "Q2"
        document.save(path)

        text = extraction.serialize_extraction(extraction.extract_docx(path))
        self.assertIn("No source-confirmed header row", text)
        self.assertIn('"Column 1"="2025"', text)

    def test_html_headers_caption_and_surrounding_reading_order(self):
        source = """<html><body><p>BEFORE_TABLE</p>
        <table><caption>Quarterly returns</caption>
        <thead><tr><th>Year</th><th>Period</th><th>Return date</th></tr></thead>
        <tbody><tr><td>2025</td><td>Q1</td><td>31 March 2025</td></tr>
        <tr><td>2025</td><td>Q2</td><td>30 June 2025</td></tr></tbody></table>
        <p>AFTER_TABLE</p></body></html>"""
        text = extraction.serialize_extraction(extraction.extract_html(source))
        self.assertLess(text.index("BEFORE_TABLE"), text.index("[TABLE 1"))
        self.assertLess(text.index("[TABLE 1"), text.index("AFTER_TABLE"))
        self.assertIn("Caption: Quarterly returns", text)
        self.assertIn("source-confirmed: html-thead-or-th", text)
        self.assertIn('"Return date"="31 March 2025"', text)
        self.assertIn('"Return date"="30 June 2025"', text)

    def test_html_without_header_markup_does_not_guess_first_row(self):
        source = """<table><tr><td>2025</td><td>Q1</td></tr>
        <tr><td>2026</td><td>Q2</td></tr></table>"""
        text = extraction.serialize_extraction(extraction.extract_html(source))
        self.assertIn("No source-confirmed header row", text)
        self.assertIn('"Column 1"="2025"', text)
        self.assertIn('"Column 2"="Q1"', text)

    def test_html_colspan_rowspan_and_ragged_rows_keep_positions(self):
        source = """<table>
        <thead><tr><th colspan="2">Region</th><th>Quarter</th></tr></thead>
        <tbody>
          <tr><td rowspan="2">North</td><td>Revenue</td><td>10</td></tr>
          <tr><td>Costs</td><td>4</td></tr>
          <tr><td>South</td><td>Revenue</td><td></td></tr>
        </tbody></table>"""
        text = extraction.serialize_extraction(extraction.extract_html(source))
        self.assertIn("Merged cells:", text)
        self.assertIn("spans 1 row(s) x 2 column(s)", text)
        self.assertIn("spans 2 row(s) x 1 column(s)", text)
        self.assertIn('"Region"="" | "Column 2"="Costs" | "Quarter"="4"', text)
        self.assertIn('"Quarter"=""', text)

    def test_html_ignores_script_content_and_keeps_empty_cells(self):
        source = """<p>Readable</p><script><table><tr><td>Not data</td></tr></table></script>
        <table><tr><td>Left</td><td></td><td>Right</td></tr></table>"""
        text = extraction.serialize_extraction(extraction.extract_html(source))
        self.assertIn("Readable", text)
        self.assertNotIn("Not data", text)
        self.assertIn('"Column 1"="Left" | "Column 2"="" | "Column 3"="Right"', text)

    def test_csv_default_does_not_guess_first_record_as_header(self):
        path = self.root / "header-looking.csv"
        path.write_text(
            'Name,Description,Notes\n"Widget, small","first line\nsecond line","said ""hello"""\n',
            encoding="utf-8",
            newline="",
        )
        text = extraction.serialize_extraction(extraction.extract_csv(path))
        self.assertIn("No source-confirmed header row", text)
        self.assertIn('Row 1: "Column 1"="Name"', text)
        self.assertIn('"Column 2"="Description"', text)
        self.assertIn('"Column 1"="Widget, small"', text)
        self.assertIn('"Column 2"="first line\\nsecond line"', text)
        self.assertIn('"Column 3"="said \\"hello\\""', text)

    def test_csv_first_row_is_header_only_when_explicitly_configured(self):
        path = self.root / "explicit-header.csv"
        path.write_text(
            "Year,Period,Return date\n2025,Q1,31 March 2025\n",
            encoding="utf-8",
            newline="",
        )
        text = extraction.serialize_extraction(
            extraction.extract_csv(path, header_mode="first_row")
        )
        self.assertIn("source-confirmed: explicit-config-first-row", text)
        self.assertIn(
            'Row 1: "Year"="2025" | "Period"="Q1" | "Return date"="31 March 2025"',
            text,
        )

    def test_csv_ragged_records_and_trailing_blanks_are_padded(self):
        path = self.root / "ragged.csv"
        path.write_text("A,B,C\n1,,3\n4,5\n", encoding="utf-8", newline="")
        text = extraction.serialize_extraction(extraction.extract_csv(path))
        self.assertIn('"Column 1"="1" | "Column 2"="" | "Column 3"="3"', text)
        self.assertIn('"Column 1"="4" | "Column 2"="5" | "Column 3"=""', text)

    def test_csv_invalid_header_mode_is_rejected(self):
        path = self.root / "invalid-mode.csv"
        path.write_text("A,B\n1,2\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "header mode"):
            extraction.extract_csv(path, header_mode="guess")

    def test_markdown_table_requires_separator_and_maps_explicit_headers(self):
        source = """# Annual returns

| Year | Period | Return date |
| :--- | :---: | ---: |
| 2025 | Q1 | 31 March 2025 |
| 2025 | Q2 | 30 June 2025 |
"""
        text = extraction.serialize_extraction(extraction.extract_markdown(source))
        self.assertIn("# Annual returns", text)
        self.assertIn("source-confirmed: markdown-table-syntax", text)
        self.assertIn('"Return date"="31 March 2025"', text)
        self.assertIn("Column alignment: Column 1=left | Column 2=center | Column 3=right", text)

    def test_markdown_escaped_pipe_and_ragged_rows_do_not_shift_cells(self):
        source = """| Name | Description | Extra |
| --- | --- | --- |
| A | left \\| right | x |
| B | only two |
"""
        text = extraction.serialize_extraction(extraction.extract_markdown(source))
        self.assertIn('"Description"="left | right"', text)
        self.assertIn('"Extra"="x"', text)
        self.assertIn('"Description"="only two" | "Extra"=""', text)

    def test_markdown_pipe_in_inline_code_is_not_a_column_separator(self):
        tick = chr(96)
        source = (
            "| Name | Example |\n"
            "| --- | --- |\n"
            f"| Tool | {tick}a|b{tick} |\n"
        )
        text = extraction.serialize_extraction(extraction.extract_markdown(source))
        self.assertIn('"Example"="' + tick + 'a|b' + tick + '"', text)

    def test_markdown_table_syntax_inside_fenced_code_is_not_parsed(self):
        fence = chr(96) * 3
        source = (
            f"{fence}markdown\n"
            "| Name | Value |\n| --- | --- |\n| A | B |\n"
            f"{fence}\n"
        )
        result = extraction.extract_markdown(source)
        self.assertFalse(any(isinstance(block, extraction.TableBlock) for block in result.blocks))
        self.assertIn("| A | B |", extraction.serialize_extraction(result))

    def test_markdown_ordinary_pipe_text_without_delimiter_is_not_parsed(self):
        source = "This is prose: A | B | C\nAnother line with | separators."
        result = extraction.extract_markdown(source)
        self.assertFalse(any(isinstance(block, extraction.TableBlock) for block in result.blocks))

    def test_pdf_repeated_aligned_native_text_rows_become_headerless_table(self):
        path = self.root / "native-table.pdf"
        self._write_native_pdf(
            path,
            [
                ("INTRO_TEXT", 40, 340),
                ("Apples", 40, 300), ("12", 240, 300),
                ("Pears", 40, 280), ("8", 240, 280),
                ("Plums", 40, 260), ("5", 240, 260),
                ("OUTRO_TEXT", 40, 220),
            ],
        )
        result = extraction.extract_pdf(path)
        tables = [block for block in result.blocks if isinstance(block, extraction.TableBlock)]
        self.assertEqual(len(tables), 1)
        self.assertEqual(
            tables[0].rows,
            (("Apples", "12"), ("Pears", "8"), ("Plums", "5")),
        )
        text = extraction.serialize_extraction(result)
        self.assertLess(text.index("INTRO_TEXT"), text.index("[TABLE 1"))
        self.assertLess(text.index("[TABLE 1"), text.index("OUTRO_TEXT"))
        self.assertIn("No source-confirmed header row", text)
        self.assertIn('"Column 2"="12"', text)

    def test_pdf_does_not_guess_first_row_is_a_header(self):
        path = self.root / "header-looking-pdf.pdf"
        self._write_native_pdf(
            path,
            [
                ("Year", 40, 300), ("Return date", 240, 300),
                ("2025", 40, 280), ("31 March 2025", 240, 280),
            ],
        )
        text = extraction.serialize_extraction(extraction.extract_pdf(path))
        self.assertIn("No source-confirmed header row", text)
        self.assertIn('"Column 1"="Year"', text)
        self.assertIn('"Column 2"="Return date"', text)

    def test_pdf_single_spaced_line_is_not_promoted_to_table(self):
        path = self.root / "single-line.pdf"
        self._write_native_pdf(path, [("Left label", 40, 300), ("Right label", 240, 300)])
        result = extraction.extract_pdf(path)
        self.assertFalse(any(isinstance(block, extraction.TableBlock) for block in result.blocks))
        self.assertIn("Left label", extraction.serialize_extraction(result))

    def test_pdf_native_text_remains_available_without_table_detection(self):
        path = self.root / "native-text.pdf"
        self._write_native_pdf(path, [("Native PDF sentence remains searchable.", 40, 200)])
        text = extraction.serialize_extraction(extraction.extract_pdf(path))
        self.assertIn("Native PDF sentence remains searchable.", text)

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

    def test_serialized_output_obeys_utf8_byte_limit(self):
        result = extraction.ExtractionResult(
            blocks=(extraction.TextBlock("A short document."),)
        )
        with self.assertRaisesRegex(ValueError, "configured per-document limit"):
            extraction.serialize_extraction(result, max_bytes=4)


if __name__ == "__main__":
    unittest.main()
