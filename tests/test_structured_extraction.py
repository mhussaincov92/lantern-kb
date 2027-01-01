"""Focused regression matrix for structured table extraction across formats."""

import hashlib
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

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
        result = extraction.extract_csv(path)
        text = extraction.serialize_extraction(result)
        self.assertEqual([warning.code for warning in result.warnings], ["csv.ragged_rows"])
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
        self.assertEqual(tables[0].page_number, 1)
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

    def test_unconfirmed_header_labels_are_not_serialized_as_source_headers(self):
        result = extraction.ExtractionResult(
            blocks=(
                extraction.TableBlock(
                    rows=(("alpha", ""),),
                    headers=("Unverified name", "Unverified notes"),
                    header_rows=(("Unverified name", "Unverified notes"),),
                ),
            )
        )

        text = extraction.serialize_extraction(result)
        self.assertIn("No source-confirmed header row", text)
        self.assertNotIn("Headers (source-confirmed:", text)
        self.assertNotIn("Unverified", text)
        self.assertIn(
            'Row 1: "Column 1"="alpha" | "Column 2"=""',
            text,
        )

    def test_serialized_output_obeys_utf8_byte_limit(self):
        result = extraction.ExtractionResult(
            blocks=(extraction.TextBlock("A short document."),)
        )
        with self.assertRaisesRegex(ValueError, "configured per-document limit"):
            extraction.serialize_extraction(result, max_bytes=4)


    def test_docx_heading_hierarchy_is_attached_to_following_text_and_tables(self):
        path = self.root / "sections.docx"
        document = Document()
        document.add_heading("Annual report", level=1)
        document.add_paragraph("Opening summary.")
        document.add_heading("Returns", level=2)
        document.add_paragraph("Return details.")
        table = document.add_table(rows=1, cols=2)
        table.cell(0, 0).text = "Year"
        table.cell(0, 1).text = "Return"
        document.save(path)

        result = extraction.extract_docx(path)
        text_blocks = [block for block in result.blocks if isinstance(block, extraction.TextBlock)]
        table_block = next(block for block in result.blocks if isinstance(block, extraction.TableBlock))

        self.assertEqual(text_blocks[0].kind, "heading")
        self.assertEqual(text_blocks[0].section_path, ("Annual report",))
        self.assertEqual(text_blocks[1].section_path, ("Annual report",))
        self.assertEqual(text_blocks[2].section_path, ("Annual report", "Returns"))
        self.assertEqual(table_block.section_path, ("Annual report", "Returns"))
        self.assertIn("paragraph", text_blocks[1].location)

    def test_html_heading_hierarchy_and_table_location_are_consistent(self):
        source = """<main><h1>Annual report</h1><p>Summary.</p>
        <h2>Returns</h2><table><caption>Quarterly returns</caption>
        <thead><tr><th>Year</th><th>Return</th></tr></thead>
        <tbody><tr><td>2025</td><td>5%</td></tr></tbody></table>
        <p>After the table.</p></main>"""
        result = extraction.extract_html(source, location_prefix="manual.html")
        text_blocks = [block for block in result.blocks if isinstance(block, extraction.TextBlock)]
        table = next(block for block in result.blocks if isinstance(block, extraction.TableBlock))
        following = [
            block for block in text_blocks
            if "After the table." in block.text
        ]

        # Keep the legacy HTML text-block grouping: the heading and first
        # paragraph remain one block, so the canonical serializer adds no
        # new separator and existing character offsets do not move.
        self.assertEqual(text_blocks[0].text, "Annual report Summary.")
        self.assertEqual(text_blocks[0].section_path, ("Annual report",))
        self.assertEqual(text_blocks[1].text, "Returns")
        self.assertEqual(text_blocks[1].section_path, ("Annual report", "Returns"))
        self.assertTrue(text_blocks[0].location.startswith("manual.html"))
        self.assertEqual(table.section_path, ("Annual report", "Returns"))
        self.assertTrue(table.location.startswith("manual.html"))
        self.assertEqual(table.caption, "Quarterly returns")
        self.assertEqual(len(following), 1)
        self.assertEqual(following[0].section_path, ("Annual report", "Returns"))
        self.assertLess(result.blocks.index(table), result.blocks.index(following[0]))

    def test_html_image_caption_and_source_asset_remain_separate_from_occurrence(self):
        asset = extraction.make_image_asset(b"\x89PNG\r\n\x1a\nfixture")
        source = """<h1>Diagrams</h1><p>Context before the figure.</p>
        <figure><img src="chart.png" alt="Quarterly chart"/>
        <figcaption>Quarterly performance</figcaption></figure>"""
        result = extraction.extract_html(
            source,
            image_resolver=lambda _source: asset,
            location_prefix="report.html",
        )
        images = [block for block in result.blocks if isinstance(block, extraction.ImageBlock)]

        self.assertEqual(len(images), 1)
        self.assertEqual(len(result.assets), 1)
        self.assertEqual(result.assets[0], asset)
        self.assertEqual(images[0].alt_text, "Quarterly chart")
        self.assertEqual(images[0].caption, "Quarterly performance")
        self.assertEqual(images[0].section_path, ("Diagrams",))
        self.assertTrue(images[0].location.startswith("report.html"))
        self.assertIn("Context before the figure", images[0].context_text)

    def test_html_malformed_table_and_image_resolution_failures_are_typed_warnings(self):
        def fail_resolution(_source):
            raise OSError("local image was not available")

        result = extraction.extract_html(
            '<h1>Results</h1><table><tr><td>Value</td><td><img src="missing.png" alt="Missing chart">',
            image_resolver=fail_resolution,
            location_prefix="broken.html",
        )
        codes = {warning.code for warning in result.warnings}

        self.assertEqual(codes, {"html.image_resolution_failed", "html.unclosed_table"})
        self.assertTrue(all(warning.severity == "warning" for warning in result.warnings))
        self.assertTrue(all(warning.message for warning in result.warnings))
        self.assertTrue(all(warning.location.startswith("broken.html") for warning in result.warnings))
        self.assertTrue(any(isinstance(block, extraction.TableBlock) for block in result.blocks))

    def test_csv_ragged_record_warning_is_structured_without_changing_cell_positions(self):
        path = self.root / "ragged-with-warning.csv"
        path.write_text("Name,Value,Notes\nA,1,complete\nB,2\n", encoding="utf-8", newline="")
        result = extraction.extract_csv(path)
        table = next(block for block in result.blocks if isinstance(block, extraction.TableBlock))

        self.assertEqual([warning.code for warning in result.warnings], ["csv.ragged_rows"])
        self.assertEqual(result.warnings[0].severity, "warning")
        self.assertEqual(table.rows[-1], ("B", "2", ""))
        self.assertIn('"Column 3"=""', extraction.serialize_extraction(result))

    def test_markdown_blocks_include_source_lines_and_heading_paths(self):
        source = """# Annual report

## Results

| Year | Return |
| --- | ---: |
| 2025 | 5% |
"""
        result = extraction.extract_markdown(source)
        table = next(block for block in result.blocks if isinstance(block, extraction.TableBlock))
        text_blocks = [block for block in result.blocks if isinstance(block, extraction.TextBlock)]

        self.assertEqual(table.section_path, ("Annual report", "Results"))
        self.assertEqual(table.location, "Markdown lines 5-7")
        self.assertTrue(any(block.location.startswith("Markdown lines ") for block in text_blocks))
        self.assertIn("# Annual report", extraction.serialize_extraction(result))

    def test_text_only_pdf_page_spans_match_legacy_canonical_text_offsets(self):
        first_page_text = "Page one – café"
        second_page_text = "Page two"
        reader = SimpleNamespace(
            pages=[
                SimpleNamespace(extract_text=lambda: first_page_text, images={}),
                SimpleNamespace(extract_text=lambda: second_page_text, images={}),
            ]
        )
        result = extraction.extract_pdf(
            self.root / "two-pages.pdf",
            reader_factory=lambda _path: reader,
        )
        canonical = extraction.serialize_extraction(result)

        self.assertEqual(canonical, first_page_text + "\n" + second_page_text)
        self.assertEqual(
            [(span.page_number, canonical[span.start_offset:span.end_offset]) for span in result.page_spans],
            [(1, first_page_text), (2, second_page_text)],
        )
        self.assertEqual(result.page_spans[0].start_offset, 0)
        self.assertEqual(result.page_spans[1].start_offset, len(first_page_text) + 1)
        self.assertEqual(len(canonical), result.page_spans[-1].end_offset)

    def test_extraction_result_normalises_legacy_warnings_and_validates_common_metadata(self):
        result = extraction.ExtractionResult(
            blocks=(
                extraction.TextBlock("Text", page_number=1, section_path=("Report",)),
                extraction.TableBlock(rows=((None, "Value"),)),
                extraction.ImageBlock(section="Appendix"),
            ),
            warnings=("Legacy parser warning",),
        )

        self.assertEqual(result.warnings[0].code, "extraction.general_warning")
        self.assertEqual(result.warnings[0].message, "Legacy parser warning")
        self.assertEqual(result.blocks[0].section_path, ("Report",))
        self.assertEqual(result.blocks[1].rows, (("", "Value"),))
        self.assertEqual(result.blocks[2].section_path, ("Appendix",))
        with self.assertRaisesRegex(ValueError, "one-based"):
            extraction.TextBlock("Bad page", page_number=0)
        with self.assertRaisesRegex(ValueError, "severity"):
            extraction.ExtractionWarning("parser.invalid", "Invalid severity", severity="info")

    def test_image_occurrence_character_offsets_remain_valid_with_unicode_text(self):
        result = extraction.ExtractionResult(
            blocks=(
                extraction.TextBlock("Résumé – 漢字"),
                extraction.ImageBlock(alt_text="A diagram"),
            )
        )
        canonical, occurrences = extraction.serialize_extraction_with_occurrences(result)
        self.assertEqual(len(occurrences), 1)
        occurrence = occurrences[0]
        marker = canonical[occurrence.start_offset:occurrence.end_offset]
        self.assertTrue(marker.startswith("[IMAGE 1]"))
        self.assertEqual(occurrence.end_offset - occurrence.start_offset, len(marker))
        self.assertIn("Résumé – 漢字", canonical)


    def test_docx_horizontal_and_vertical_merges_keep_only_the_origin_cell_value(self):
        path = self.root / "merged.docx"
        document = Document()
        table = document.add_table(rows=3, cols=3)
        table.cell(0, 0).merge(table.cell(0, 1)).text = "Region"
        table.cell(0, 2).text = "Quarter"
        table.cell(1, 0).merge(table.cell(2, 0)).text = "North"
        table.cell(1, 1).text = "Revenue"
        table.cell(1, 2).text = "10"
        table.cell(2, 1).text = "Costs"
        table.cell(2, 2).text = "4"
        document.save(path)

        result = extraction.extract_docx(path)
        merged = next(block for block in result.blocks if isinstance(block, extraction.TableBlock))

        self.assertEqual(
            merged.rows,
            (("Region", "", "Quarter"), ("North", "Revenue", "10"), ("", "Costs", "4")),
        )
        self.assertIn((0, 0, 1, 2), merged.merged_cells)
        self.assertIn((1, 0, 2, 1), merged.merged_cells)
        serialized = extraction.serialize_extraction(result)
        self.assertIn("spans 1 row(s) x 2 column(s)", serialized)
        self.assertIn("spans 2 row(s) x 1 column(s)", serialized)


    def test_docx_nested_tables_are_retained_with_parent_cell_location_and_warning(self):
        path = self.root / "nested.docx"
        document = Document()
        outer = document.add_table(rows=1, cols=1)
        cell = outer.cell(0, 0)
        cell.paragraphs[0].text = "Parent cell opening"
        nested = cell.add_table(rows=2, cols=2)
        nested.cell(0, 0).text = "Nested key"
        nested.cell(0, 1).text = "Nested value"
        nested.cell(1, 0).text = "Colour"
        nested.cell(1, 1).text = "Blue"
        nested.rows[0]._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
        cell.add_paragraph("Parent cell closing")
        document.save(path)

        result = extraction.extract_docx(path)
        tables = [block for block in result.blocks if isinstance(block, extraction.TableBlock)]
        context = [
            block for block in result.blocks
            if isinstance(block, extraction.TextBlock) and block.kind == "table_context"
        ]

        self.assertEqual(len(tables), 2)
        self.assertEqual(tables[1].headers, ("Nested key", "Nested value"))
        self.assertEqual(tables[1].header_source, "source-marked")
        self.assertEqual(tables[1].rows, (("Colour", "Blue"),))
        self.assertIn("table 1, row 1, column 1, nested table 1", tables[1].location)
        self.assertEqual(len(context), 1)
        self.assertIn("Nested table within table 1, row 1, column 1", context[0].text)
        self.assertIn(
            "docx.nested_table_order_approximated",
            {warning.code for warning in result.warnings},
        )
        serialized = extraction.serialize_extraction(result)
        self.assertIn("Nested table within table 1, row 1, column 1", serialized)
        self.assertIn('"Nested key"="Colour"', serialized)


    def test_source_provenance_hash_and_contract_versions_do_not_change_canonical_text(self):
        path = self.root / "source.txt"
        raw = "Résumé – source\nSecond line".encode("utf-8")
        path.write_bytes(raw)
        result = extraction.ExtractionResult(
            blocks=(extraction.TextBlock(raw.decode("utf-8")),)
        )
        original_text = extraction.serialize_extraction(result)

        enriched = extraction.attach_source_provenance(path, result)

        self.assertEqual(enriched.source_identity, path.resolve().as_posix())
        self.assertEqual(enriched.source_sha256, hashlib.sha256(raw).hexdigest())
        self.assertEqual(
            enriched.block_schema_version,
            extraction.EXTRACTION_BLOCK_SCHEMA_VERSION,
        )
        self.assertEqual(
            enriched.serializer_version,
            extraction.CANONICAL_TEXT_SERIALIZER_VERSION,
        )
        self.assertEqual(extraction.serialize_extraction(enriched), original_text)

    def test_unavailable_source_hash_is_reported_without_losing_result(self):
        path = self.root / "missing-source.txt"
        result = extraction.ExtractionResult(
            blocks=(extraction.TextBlock("Already extracted text"),)
        )

        enriched = extraction.attach_source_provenance(path, result)

        self.assertEqual(enriched.source_identity, path.resolve(strict=False).as_posix())
        self.assertEqual(enriched.source_sha256, "")
        self.assertEqual(
            [warning.code for warning in enriched.warnings],
            ["source.sha256_unavailable"],
        )
        self.assertEqual(enriched.warnings[0].severity, "warning")
        self.assertEqual(
            extraction.serialize_extraction(enriched),
            "Already extracted text",
        )

    def test_compact_image_metadata_round_trips_long_canonical_text_fields(self):
        repeated = "A long source passage around the illustration. " * 12
        image = extraction.ImageBlock(
            alt_text="A detailed anatomical diagram " * 10,
            caption="The complete caption preserves all its descriptive wording. " * 8,
            ocr_text="Recognised labels and measurements " * 12,
            location="EPUB chapter 4, figure 2",
            section="A detailed chapter heading " * 8,
            context_text=repeated,
            source_member="OPS/images/figure.png",
            section_path=("Chapter Four", "Detailed subsection"),
        )
        canonical = extraction._render_image_block(image, 3)
        compact = extraction.compact_image_metadata(image, canonical)

        for field in ("alt_text", "caption", "ocr_text", "context_text"):
            self.assertNotIn(field, compact)
            self.assertIn(f"{field}_range", compact)
        self.assertEqual(
            extraction.restore_compact_image(canonical, compact),
            image,
        )

    def test_compact_image_keeps_noncanonical_pdf_page_context_inline(self):
        context = "Native page context is retained exactly. " * 12
        image = extraction.ImageBlock(
            location="PDF page 7, image 2",
            context_text=context,
        )
        canonical = extraction._render_image_block(image, 1)
        self.assertNotIn("Nearby source text:", canonical)

        compact = extraction.compact_image_metadata(image, canonical)

        self.assertEqual(compact["context_text"], context)
        self.assertNotIn("context_text_range", compact)
        self.assertEqual(
            extraction.restore_compact_image(canonical, compact),
            image,
        )

    def test_compact_image_rejects_tampered_ranges(self):
        image = extraction.ImageBlock(
            caption="A long figure caption. " * 12,
            location="EPUB chapter 2",
        )
        canonical = extraction._render_image_block(image, 1)
        compact = extraction.compact_image_metadata(image, canonical)
        compact["caption_range"] = [0, len(canonical) + 1]

        with self.assertRaisesRegex(ValueError, "outside canonical text"):
            extraction.restore_compact_image(canonical, compact)

        compact = extraction.compact_image_metadata(image, canonical)
        compact["caption_range"] = [0, 4]
        with self.assertRaisesRegex(ValueError, "does not match its canonical label"):
            extraction.restore_compact_image(canonical, compact)

    def test_result_contract_versions_and_source_hash_are_validated(self):
        with self.assertRaisesRegex(ValueError, "64-character SHA-256"):
            extraction.ExtractionResult(
                blocks=(),
                source_sha256="not-a-digest",
            )
        with self.assertRaisesRegex(ValueError, "positive integer"):
            extraction.ExtractionResult(
                blocks=(),
                block_schema_version=0,
            )
        with self.assertRaisesRegex(ValueError, "positive integer"):
            extraction.ExtractionResult(
                blocks=(),
                serializer_version=True,
            )


if __name__ == "__main__":
    unittest.main()
