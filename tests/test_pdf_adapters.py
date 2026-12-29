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
from pdf_adapters.pdfplumber_adapter import PdfPlumberSession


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
    # Split the wrapped two-line heading at a physical row boundary. The
    # adapter must restore it as one logical heading in each column.
    for y in (700, 676, 636, 572, 508, 444, 380, 340):
        commands.append(f"40 {y} m 568 {y} l S")
    commands.append("Q")
    text("Closing paragraph after the ruled table.", 40, 300)

    stream = DecodedStreamObject()
    stream.set_data("\n".join(commands).encode("ascii"))
    page[NameObject("/Contents")] = writer._add_object(stream)
    with path.open("wb") as handle:
        writer.write(handle)


def write_three_page_continued_table_pdf(
    path: Path,
    *,
    edge_aligned: bool = True,
    separator_after_first: bool = False,
) -> None:
    """Create a 3-page ruled table with a bottom/middle/top page sequence."""
    writer = PdfWriter()
    page_rows = (
        (
            (("Item", "Amount"), ("Alpha", "10"), ("Beta", "20"), ("Gamma", "30")),
            (180, 12),  # page 1: table reaches the bottom edge band
        ),
        (
            (("Item", "Amount"), ("Delta", "40"), ("Epsilon", "50"), ("Zeta", "60")),
            (780, 12),  # page 2: table reaches both the top and bottom bands
        ),
        (
            (("Item", "Amount"), ("Eta", "70"), ("Theta", "80")),
            (780, 612),  # page 3: table begins at the top edge band
        ),
    )

    for page_index, (rows, (top_y, bottom_y)) in enumerate(page_rows, start=1):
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

        if edge_aligned:
            x_edges = (40, 280, 568)
        else:
            x_offset = (page_index - 1) * 24
            x_edges = (24 + x_offset, 264 + x_offset, 540 + x_offset)
        row_height = (top_y - bottom_y) / len(rows)
        commands = []
        for row_index, row in enumerate(rows):
            y = top_y - (row_index + 0.5) * row_height
            for column_index, value in enumerate(row):
                escaped = (
                    value.replace("\\", "\\\\")
                    .replace("(", "\\(")
                    .replace(")", "\\)")
                )
                commands.append(
                    f"BT /F1 10 Tf {x_edges[column_index] + 8:g} {y:g} Td ({escaped}) Tj ET"
                )

        commands.append("q 0.7 w")
        for x in x_edges:
            commands.append(f"{x} {bottom_y} m {x} {top_y} l S")
        for row_index in range(len(rows) + 1):
            y = top_y - row_index * row_height
            commands.append(f"{x_edges[0]} {y} m {x_edges[-1]} {y} l S")
        commands.append("Q")

        if separator_after_first and page_index == 1:
            # This native text is outside and follows the table, so it must
            # prevent an apparently adjacent table on page 2 from being joined.
            commands.append("BT /F1 8 Tf 40 4 Td (Page one footer note.) Tj ET")

        stream = DecodedStreamObject()
        stream.set_data("\n".join(commands).encode("ascii"))
        page[NameObject("/Contents")] = writer._add_object(stream)

    with path.open("wb") as handle:
        writer.write(handle)


def write_unruled_two_column_pdf(path: Path) -> None:
    """Create an aligned text table without vector rules or cell borders."""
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
        escaped = value.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        commands.append(f"BT /F1 10 Tf {x} {y} Td ({escaped}) Tj ET")
    text("Plain native PDF prose above an unruled table.", 40, 750)
    text("Apples", 48, 680)
    text("12", 260, 680)
    text("Pears", 48, 640)
    text("8", 260, 640)
    text("Plums", 48, 600)
    text("5", 260, 600)
    text("Plain native PDF prose below an unruled table.", 40, 550)
    stream = DecodedStreamObject()
    stream.set_data("\n".join(commands).encode("ascii"))
    page[NameObject("/Contents")] = writer._add_object(stream)
    with path.open("wb") as handle:
        writer.write(handle)
def write_ruled_five_column_pdf(path: Path) -> None:
    """Create the benchmark's seven-row, five-column native vector table."""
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
        escaped = value.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        commands.append(f"BT /F1 10 Tf {x} {y} Td ({escaped}) Tj ET")
    text("SHIFT LOG - NATIVE PDF TABLE", 40, 755)
    text("Selectable text positioned above a vector-ruled table.", 40, 738)
    rows = (
        ("Ref", "Area", "Target", "Window", "Required action"),
        ("NB-04", "Pump 2", "18.0 C", "06:45-07:15", "Manual verify"),
        ("NB-05", "Pump 3", "18.5 C", "07:15-07:45", "Auto hold"),
        ("NB-06", "Valve 11", "0.075 MPa", "07:45-08:00", "Witness"),
        ("NB-07", "Bay O5", "1,084.60 L", "08:00-08:20", "Supervisor"),
        ("NB-08", "Bay 05", "-0.75 kPa", "08:20-08:35", "Escalate"),
        ("NB-09", "Store I", "0.750 L", "08:35-08:50", "Record only"),
    )
    columns = (48, 128, 258, 363, 463)
    row_y = (680, 625, 570, 515, 460, 405, 350)
    for y, row in zip(row_y, rows):
        for x, value in zip(columns, row):
            text(value, x, y)
    commands.append("q 0.7 w")
    for x in (40, 120, 250, 355, 455, 572):
        commands.append(f"{x} 325 m {x} 710 l S")
    for y in (710, 655, 600, 545, 490, 435, 380, 325):
        commands.append(f"40 {y} m 572 {y} l S")
    commands.append("Q")
    text("Selectable text positioned below the table.", 40, 280)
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

    def test_unruled_aligned_text_table_keeps_legacy_fallback(self):
        path = self.root / "unruled-two-column.pdf"
        write_unruled_two_column_pdf(path)
        result = structured_extraction.extract_pdf(
            path,
            layout_adapter=pdf_adapters.get_layout_adapter("pdfplumber"),
        )
        tables = [
            block for block in result.blocks
            if isinstance(block, structured_extraction.TableBlock)
        ]
        self.assertEqual(len(tables), 1)
        self.assertEqual(
            tables[0].rows,
            (("Apples", "12"), ("Pears", "8"), ("Plums", "5")),
        )
        serialized = structured_extraction.serialize_extraction(result)
        self.assertIn('"Column 1"="Apples" | "Column 2"="12"', serialized)
        self.assertIn("Plain native PDF prose above an unruled table.", serialized)
        self.assertIn("Plain native PDF prose below an unruled table.", serialized)
    def test_benchmark_native_five_column_table_preserves_every_row_and_outside_text(self):
        path = self.root / "benchmark-native-five-column.pdf"
        write_ruled_five_column_pdf(path)
        result = structured_extraction.extract_pdf(
            path,
            layout_adapter=pdf_adapters.get_layout_adapter("pdfplumber"),
        )
        tables = [
            block for block in result.blocks
            if isinstance(block, structured_extraction.TableBlock)
        ]
        self.assertEqual(len(tables), 1)
        table = tables[0]
        expected = (
            ("Ref", "Area", "Target", "Window", "Required action"),
            ("NB-04", "Pump 2", "18.0 C", "06:45-07:15", "Manual verify"),
            ("NB-05", "Pump 3", "18.5 C", "07:15-07:45", "Auto hold"),
            ("NB-06", "Valve 11", "0.075 MPa", "07:45-08:00", "Witness"),
            ("NB-07", "Bay O5", "1,084.60 L", "08:00-08:20", "Supervisor"),
            ("NB-08", "Bay 05", "-0.75 kPa", "08:20-08:35", "Escalate"),
            ("NB-09", "Store I", "0.750 L", "08:35-08:50", "Record only"),
        )
        self.assertEqual(table.rows, expected)
        self.assertEqual(table.headers, ())
        self.assertEqual(table.header_source, "")
        serialized = structured_extraction.serialize_extraction(result)
        self.assertIn("SHIFT LOG - NATIVE PDF TABLE", serialized)
        self.assertIn("Selectable text positioned above a vector-ruled table.", serialized)
        self.assertIn("Selectable text positioned below the table.", serialized)
        self.assertEqual(serialized.count('"NB-08"'), 1)
        self.assertEqual(serialized.count('"Bay O5"'), 1)
        self.assertEqual(serialized.count('"-0.75 kPa"'), 1)
        self.assertLess(serialized.index("SHIFT LOG - NATIVE PDF TABLE"), serialized.index("[TABLE 1:"))
        self.assertLess(serialized.index("[TABLE 1:"), serialized.index("Selectable text positioned below the table."))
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
        self.assertEqual(len(table.rows), 6)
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
        self.assertEqual(
            text.count("~ Support a love of learning!"),
            1,
        )
        self.assertEqual(
            text.count("~ Instil a love of learning!"),
            1,
        )
        self.assertEqual(
            text.count("~ Be committed to their profession"),
            1,
        )

    def test_bullet_table_wrapped_continuations_rejoin_without_shifting_columns(self):
        rows = (
            ("We would like our", "We would like our", "We would like our governors and"),
            ("children to:", "parents and carers to:", "teaching community to:"),
            ("~ First long value", "~ Second value", "~ Third well-"),
            ("and continuation", "~ New bullet", "being"),
        )
        self.assertEqual(
            PdfPlumberSession._coalesce_wrapped_bullet_rows(rows),
            (
                (
                    "We would like our children to:",
                    "We would like our parents and carers to:",
                    "We would like our governors and teaching community to:",
                ),
                ("~ First long value and continuation", "~ Second value", "~ Third well-being"),
                ("", "~ New bullet", ""),
            ),
        )

    def test_three_page_ruled_table_continuation_merges_with_row_page_provenance(self):
        path = self.root / "three-page-continued-table.pdf"
        write_three_page_continued_table_pdf(path)
        result = structured_extraction.extract_pdf(
            path,
            layout_adapter=pdf_adapters.get_layout_adapter("pdfplumber"),
        )
        tables = [
            block for block in result.blocks
            if isinstance(block, structured_extraction.TableBlock)
        ]

        self.assertEqual(len(tables), 1)
        table = tables[0]
        self.assertEqual(table.page_number, 1)
        self.assertEqual(table.source_pages, (1, 2, 3))
        self.assertEqual(
            table.rows,
            (
                ("Item", "Amount"),
                ("Alpha", "10"),
                ("Beta", "20"),
                ("Gamma", "30"),
                ("Item", "Amount"),
                ("Delta", "40"),
                ("Epsilon", "50"),
                ("Zeta", "60"),
                ("Item", "Amount"),
                ("Eta", "70"),
                ("Theta", "80"),
            ),
        )
        self.assertEqual(
            table.row_page_numbers,
            (1, 1, 1, 1, 2, 2, 2, 2, 3, 3, 3),
        )
        self.assertIsNone(table.layout_bbox)
        self.assertIsNone(table.layout_page_size)

        serialized = structured_extraction.serialize_extraction(result)
        self.assertEqual(serialized.count("[TABLE 1:"), 1)
        self.assertIn("PDF pages 1–3, continued table", serialized)
        self.assertIn('"Column 1"="Theta" | "Column 2"="80"', serialized)

    def test_adjacent_page_tables_with_misaligned_columns_are_not_merged(self):
        path = self.root / "misaligned-page-tables.pdf"
        write_three_page_continued_table_pdf(path, edge_aligned=False)
        result = structured_extraction.extract_pdf(
            path,
            layout_adapter=pdf_adapters.get_layout_adapter("pdfplumber"),
        )
        tables = [
            block for block in result.blocks
            if isinstance(block, structured_extraction.TableBlock)
        ]
        self.assertEqual(len(tables), 3)
        self.assertEqual([table.source_pages for table in tables], [(1,), (2,), (3,)])

    def test_prose_between_page_tables_prevents_continuation_merge(self):
        path = self.root / "page-tables-with-footer.pdf"
        write_three_page_continued_table_pdf(path, separator_after_first=True)
        result = structured_extraction.extract_pdf(
            path,
            layout_adapter=pdf_adapters.get_layout_adapter("pdfplumber"),
        )
        tables = [
            block for block in result.blocks
            if isinstance(block, structured_extraction.TableBlock)
        ]
        self.assertEqual(len(tables), 2)
        self.assertEqual(tables[0].source_pages, (1,))
        self.assertEqual(tables[1].source_pages, (2, 3))
        self.assertIn(
            "Page one footer note.",
            structured_extraction.serialize_extraction(result),
        )

    def test_layout_adapter_preserves_spaces_in_native_prose_around_tables(self):
        path = self.root / "native-prose-and-table.pdf"
        write_ruled_three_column_pdf(path)
        result = structured_extraction.extract_pdf(
            path,
            layout_adapter=pdf_adapters.get_layout_adapter("pdfplumber"),
        )
        text = structured_extraction.serialize_extraction(result)

        self.assertIn("Intro paragraph before the ruled table.", text)
        self.assertIn("Closing paragraph after the ruled table.", text)
        self.assertNotIn("Introparagraphbeforetheruledtable", text)
        self.assertNotIn("Closingparagraphaftertheruledtable", text)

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

    def test_two_page_no_native_text_pdf_invokes_selected_ocr_adapter_and_keeps_page_provenance(self):
        from pypdf import PdfWriter

        path = self.root / "two-page-no-native-text.pdf"
        pages = [
            types.SimpleNamespace(
                extract_text=lambda: "",
                images={
                    "scan": types.SimpleNamespace(
                        data=b"x" * (8 * 1024),
                        name=f"scanned-page-{page_number}.png",
                    )
                },
            )
            for page_number in (1, 2)
        ]
        reader = types.SimpleNamespace(pages=pages)

        class FakeOcrSession(pdf_adapters.PdfOcrSession):
            def __init__(self):
                self.pages = []
                self.closed = False

            def recognize_page(self, page_number):
                self.pages.append(page_number)
                return pdf_adapters.PdfOcrResult(
                    text=(
                        "Scanned opening page content."
                        if page_number == 1
                        else "Scanned second page attendance details."
                    ),
                    mean_confidence=0.98,
                    engine="test-only-fake-ocr",
                )

            def close(self):
                self.closed = True

        class FakeOcrAdapter(pdf_adapters.PdfOcrAdapter):
            adapter_id = "two_page_test_ocr"
            display_name = "Two-page test OCR"

            def __init__(self, session):
                self.session = session

            def open_document(self, path, *, language, dpi, max_page_pixels):
                self.open_arguments = (language, dpi, max_page_pixels)
                return self.session

        session = FakeOcrSession()
        adapter = FakeOcrAdapter(session)
        result = structured_extraction.extract_pdf(
            path,
            reader_factory=lambda _path: reader,
            ocr_adapter=adapter,
            ocr_enabled=True,
            ocr_language="en",
            ocr_dpi=220,
            ocr_max_page_pixels=12_000_000,
        )
        ocr_blocks = [
            block for block in result.blocks
            if isinstance(block, structured_extraction.TextBlock)
            and block.kind == "ocr"
        ]
        self.assertEqual(session.pages, [1, 2])
        self.assertTrue(session.closed)
        self.assertEqual(adapter.open_arguments, ("en", 220, 12_000_000))
        self.assertEqual([block.page_number for block in ocr_blocks], [1, 2])
        self.assertIn("Scanned opening page content.", ocr_blocks[0].text)
        self.assertIn("Scanned second page attendance details.", ocr_blocks[1].text)
        self.assertEqual(
            structured_extraction.serialize_extraction(result).count("Scanned"),
            2,
        )

    def test_no_native_text_page_does_not_invoke_ocr_when_disabled(self):
        from pypdf import PdfWriter

        writer = PdfWriter()
        writer.add_blank_page(width=300, height=400)
        path = self.root / "ocr-disabled.pdf"
        with path.open("wb") as handle:
            writer.write(handle)

        class NeverOpenOcrAdapter(pdf_adapters.PdfOcrAdapter):
            adapter_id = "never_open_test_ocr"
            display_name = "Must remain disabled"

            def open_document(self, *args, **kwargs):
                raise AssertionError("OCR adapter must not run when OCR is disabled.")

        result = structured_extraction.extract_pdf(
            path,
            ocr_adapter=NeverOpenOcrAdapter(),
            ocr_enabled=False,
        )
        self.assertFalse(
            any(
                isinstance(block, structured_extraction.TextBlock)
                and block.kind == "ocr"
                for block in result.blocks
            )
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
