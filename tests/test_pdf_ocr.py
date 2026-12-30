"""Offline tests for native-first OCR fallback on scanned and mixed PDFs."""

from pathlib import Path
from types import SimpleNamespace
import unittest

from PIL import Image

import pdf_adapters
import pdf_ocr
import structured_extraction as extraction


class FakeOcrSession(pdf_adapters.PdfOcrSession):
    def __init__(self, results=None, error=None):
        self.results = dict(results or {})
        self.error = error
        self.pages_seen = []
        self.closed = False

    def recognize_page(self, page_number):
        self.pages_seen.append(page_number)
        if self.error is not None:
            raise self.error
        result = self.results.get(
            page_number,
            SimpleNamespace(text="", mean_confidence=None, engine="fake-ocr"),
        )
        return pdf_adapters.PdfOcrResult(
            text=result.text,
            mean_confidence=result.mean_confidence,
            engine=result.engine,
            corrections=getattr(result, "corrections", ()),
        )

    def close(self):
        self.closed = True


class FakeOcrAdapter(pdf_adapters.PdfOcrAdapter):
    adapter_id = "fake-ocr"
    display_name = "Fake OCR adapter"
    adapter_version = "test"

    def __init__(self, session, calls):
        self.session = session
        self.calls = calls

    def open_document(self, path, *, language, dpi, max_page_pixels):
        self.calls.append((Path(path), {
            "language": language,
            "dpi": dpi,
            "max_page_pixels": max_page_pixels,
        }))
        return self.session


class OcrReadingOrderTests(unittest.TestCase):
    @staticmethod
    def _box(left, top, width=120, height=16):
        return (
            (left, top),
            (left + width, top),
            (left + width, top + height),
            (left, top + height),
        )

    def test_multi_column_prose_is_read_down_each_column(self):
        left = [
            "Left column paragraph line number one.",
            "Left column paragraph line number two.",
            "Left column paragraph line number three.",
            "Left column paragraph line number four.",
            "Left column paragraph line number five.",
            "Left column paragraph line number six.",
        ]
        right = [
            "Right column paragraph line number one.",
            "Right column paragraph line number two.",
            "Right column paragraph line number three.",
            "Right column paragraph line number four.",
            "Right column paragraph line number five.",
            "Right column paragraph line number six.",
        ]
        texts = []
        boxes = []
        scores = []
        # Input is visually row-interleaved, with small baseline differences.
        for row in range(6):
            texts.extend((left[row], right[row]))
            boxes.extend((
                self._box(20, 20 + row * 28),
                self._box(520, 23 + row * 28),
            ))
            scores.extend((0.9, 0.8))

        ordered, ordered_scores, adjustment = pdf_ocr._ordered_ocr_text(
            texts, scores, boxes, (1000, 1400)
        )

        self.assertEqual(ordered, left + right)
        self.assertEqual(ordered_scores, [0.9] * 6 + [0.8] * 6)
        self.assertEqual(adjustment, "reading_order_columns_2")

    def test_three_panel_columns_merge_indented_bullet_markers(self):
        columns = (70, 370, 670)
        texts = []
        boxes = []
        scores = []
        expected = []

        # Each visual panel has a narrow bullet-number gutter followed by
        # paragraph text. The OCR engine emits all three panels row by row.
        for column, left in enumerate(columns, start=1):
            expected_column = []
            for row in range(5):
                marker = f"{row + 1:02d}."
                paragraph = (
                    f"Panel {column} paragraph {row + 1} contains enough descriptive "
                    "text to be treated as a full reading-order line."
                )
                expected_column.extend((marker, paragraph))

        for row in range(5):
            for column, left in enumerate(columns, start=1):
                marker = f"{row + 1:02d}."
                paragraph = (
                    f"Panel {column} paragraph {row + 1} contains enough descriptive "
                    "text to be treated as a full reading-order line."
                )
                texts.extend((marker, paragraph))
                boxes.extend((
                    self._box(left, 30 + row * 48, 18, 16),
                    self._box(left + 28, 30 + row * 48, 220, 16),
                ))
                scores.extend((0.91, 0.96))

        expected = []
        for column in range(1, 4):
            for row in range(5):
                expected.extend((
                    f"{row + 1:02d}.",
                    f"Panel {column} paragraph {row + 1} contains enough descriptive "
                    "text to be treated as a full reading-order line.",
                ))

        ordered, ordered_scores, adjustment = pdf_ocr._ordered_ocr_text(
            texts, scores, boxes, (900, 1200)
        )

        self.assertEqual(ordered, expected)
        self.assertEqual(len(ordered_scores), len(expected))
        self.assertEqual(adjustment, "reading_order_columns_3")

    def test_two_columns_and_a_sidebar_are_separate_reading_regions(self):
        region_lefts = (40, 420, 680)
        region_texts = [
            [f"Left article paragraph {row} continues with its complete sentence." for row in range(1, 7)],
            [f"Right article paragraph {row} continues with its complete sentence." for row in range(1, 7)],
            [
                "TODAY ONLY: use the temporary minibus stop.",
                "The ramp remains closed until inspection.",
                "CHECK THE BADGE: 06-18 and 06-I8 are distinct.",
                "Do not merge the separate badge records.",
                "CONTACT: duty office extension 247.",
                "Quote bulletin AB-27-14 when calling.",
            ],
        ]
        texts = []
        boxes = []
        scores = []
        for row in range(6):
            for region, left in enumerate(region_lefts):
                texts.append(region_texts[region][row])
                boxes.append(self._box(left, 40 + row * 38, 220, 16))
                scores.append(0.9)

        expected = [item for region in region_texts for item in region]
        ordered, _ordered_scores, adjustment = pdf_ocr._ordered_ocr_text(
            texts, scores, boxes, (1000, 1400)
        )

        self.assertEqual(ordered, expected)
        self.assertEqual(adjustment, "reading_order_columns_3")

    def test_short_numbered_policy_panels_are_read_one_column_at_a_time(self):
        columns = (
            (79, 105),
            (364, 390),
            (650, 676),
        )
        panel_lines = (
            (
                ("01.", "Report path hazards"),
                ("", "blocked path to the nearest"),
                ("", "marshal. Use route code P-04 for"),
                ("", "the east gate and P-09 for the"),
                ("", "nursery lane."),
                ("02.", "Children should wait inside the"),
                ("", "marked yellow box, not beside the"),
                ("", "delivery bay. The safe waiting point"),
                ("", "opens at 08:05 and closes at 08:55."),
                ("03.", "If an alarm sounds, follow the green"),
                ("", "arrows to Assembly Point 3. Do not"),
                ("", "return to the classroom for bags or"),
                ("", "coats."),
                ("04.", "A pupil who needs a quiet route"),
                ("", "may use Corridor Q, provided a"),
                ("", "member of staff is present."),
            ),
            (
                ("01.", "Check the family notice"),
                ("", "Read the weekly notice"),
                ("", "Collection is at 15:05"),
                ("", "15:05, not 15:50."),
                ("02.", "Please use family code FAM-205"),
                ("", "when requesting the alternate"),
                ("", "collection point. Code FAM-250"),
                ("", "belongs to a different household"),
                ("", "record."),
                ("03.", "A late collection after 16:30 is"),
                ("", "logged against record LATE-16-30."),
                ("", "The office must record who"),
                ("", "collected the pupil and the time."),
                ("04.", "Contact the transport desk on"),
                ("", "extension 214 if the marked bus"),
                ("", "stop is inaccessible."),
            ),
            (
                ("01.", "We would like our staff to complete"),
                ("", "the access checklist before the first"),
                ("", "lesson. Form ACC-07 must be"),
                ("", "signed by the site lead."),
                ("02.", "Review the governor log"),
                ("", "incident trend for October and"),
                ("", "November; a count of 09 must not"),
                ("", "be read as 90."),
                ("03.", "The maintenance contractor arrives."),
                ("", "at 09:15 and must leave by 09:25."),
                ("", "Permit code PER-004 uses a capital"),
                ("", "O in its final position. Permit"),
                ("", "PER-004 is the separate calibration"),
                ("", "record."),
                ("04.", "Lock the upper gate"),
                ("", "the site is unattended. Record any"),
                ("", "exception in register R-27-11."),
            ),
        )

        expected = []
        records = []
        y = 30
        for panel_index, panel in enumerate(panel_lines):
            marker_left, body_left = columns[panel_index]
            expected_column = []
            for marker, line in panel:
                if marker:
                    expected_column.append(marker)
                    records.append((y, marker_left, marker))
                expected_column.append(line)
                records.append((y, body_left, line))
                y += 18
            expected.extend(expected_column)
            y = 30

        # The recogniser returns boxes in visual row order, interleaving all
        # three panels. The expected result is each complete panel in turn.
        records.sort(key=lambda item: (item[0], item[1]))
        texts = [item[2] for item in records]
        boxes = [self._box(item[1], item[0], width=210, height=15) for item in records]
        scores = [0.93] * len(texts)

        median_characters = sorted(
            sum(character.isalnum() for character in value) for value in texts
        )[len(texts) // 2]
        self.assertLess(median_characters, 24)

        ordered, _ordered_scores, adjustment = pdf_ocr._ordered_ocr_text(
            texts, scores, boxes, (900, 1287)
        )

        self.assertEqual(ordered, expected)
        self.assertEqual(adjustment, "reading_order_columns_3")

    def test_three_columns_tolerate_one_detached_ocr_fragment(self):
        columns = (20, 300, 580)
        texts = []
        boxes = []
        scores = []
        panel_lines = {
            1: [f"Left article paragraph number {i} has enough words to represent a complete line." for i in range(1, 6)],
            2: [f"Middle article paragraph number {i} has enough words to represent a complete line." for i in range(1, 6)],
            3: [f"Right panel paragraph number {i} has enough words to represent a complete line." for i in range(1, 6)],
        }

        # Simulate the OCR engine returning ordinary rows across all three
        # panels, followed by one short sidebar marker at a detached x edge.
        for row in range(5):
            for panel, left in enumerate(columns, start=1):
                texts.append(panel_lines[panel][row])
                boxes.append(self._box(left, 30 + row * 30, 230, 16))
                scores.append(0.94)
        detached_text = "P-04"
        texts.append(detached_text)
        boxes.append(self._box(855, 75, 32, 16))
        scores.append(0.99)

        expected = (
            panel_lines[1]
            + panel_lines[2]
            + [
                panel_lines[3][0],
                panel_lines[3][1],
                detached_text,
                *panel_lines[3][2:],
            ]
        )
        ordered, _ordered_scores, adjustment = pdf_ocr._ordered_ocr_text(
            texts, scores, boxes, (900, 1200)
        )

        self.assertEqual(ordered, expected)
        self.assertEqual(adjustment, "reading_order_columns_3")

    def test_dense_table_is_grouped_into_rows_before_left_to_right_sort(self):
        columns = (20, 180, 340, 500)
        texts = []
        boxes = []
        scores = []
        # Simulate a recogniser that emits each table column from top to bottom.
        for column, left in enumerate(columns):
            for row in range(4):
                texts.append(f"R{row + 1}C{column + 1}")
                boxes.append(self._box(left, 30 + row * 32 + (column % 2) * 2, 55, 14))
                scores.append(round(0.8 + column * 0.01, 2))

        ordered, ordered_scores, adjustment = pdf_ocr._ordered_ocr_text(
            texts, scores, boxes, (900, 1200)
        )

        expected = [
            f"R{row + 1}C{column + 1}"
            for row in range(4)
            for column in range(4)
        ]
        self.assertEqual(ordered, expected)
        self.assertEqual(
            ordered_scores,
            [round(0.8 + column * 0.01, 2) for _row in range(4) for column in range(4)],
        )
        self.assertEqual(adjustment, "reading_order_rows_4")

    def test_short_three_column_tiles_remain_row_oriented(self):
        columns = (20, 320, 620)
        texts = []
        boxes = []
        scores = []
        for column, left in enumerate(columns):
            for row in range(2):
                texts.append(f"Tile {row + 1}-{column + 1}")
                boxes.append(self._box(left, 40 + row * 100, 90, 16))
                scores.append(0.9)

        ordered, _scores, adjustment = pdf_ocr._ordered_ocr_text(
            texts, scores, boxes, (900, 1200)
        )

        self.assertEqual(
            ordered,
            ["Tile 1-1", "Tile 1-2", "Tile 1-3", "Tile 2-1", "Tile 2-2", "Tile 2-3"],
        )
        self.assertEqual(adjustment, "reading_order_rows_3")

    def test_missing_or_mismatched_boxes_preserve_engine_order(self):
        texts = ["second", "first"]
        scores = [0.8, 0.9]
        ordered, ordered_scores, adjustment = pdf_ocr._ordered_ocr_text(
            texts, scores, [self._box(20, 40)], (900, 1200)
        )
        self.assertEqual(ordered, texts)
        self.assertEqual(ordered_scores, scores)
        self.assertIsNone(adjustment)


class VerticalRegionRecoveryTests(unittest.TestCase):
    @staticmethod
    def _vertical_boxes():
        return [
            ((40, 90), (52, 90), (52, 160), (40, 160)),
            ((75, 110), (87, 110), (87, 180), (75, 180)),
            ((110, 130), (122, 130), (122, 200), (110, 200)),
        ]

    def test_vertical_region_detector_finds_compact_sideways_text_cluster(self):
        bounds = pdf_ocr._vertical_text_region(
            self._vertical_boxes(), (300, 500)
        )
        self.assertIsNotNone(bounds)
        left, top, right, bottom = bounds
        self.assertLess(left, 40)
        self.assertLess(top, 90)
        self.assertGreater(right, 122)
        self.assertGreater(bottom, 200)

    def test_vertical_region_detector_ignores_horizontal_text(self):
        horizontal = [
            ((10, 10), (110, 10), (110, 28), (10, 28)),
            ((10, 40), (110, 40), (110, 58), (10, 58)),
            ((10, 70), (110, 70), (110, 88), (10, 88)),
        ]
        self.assertIsNone(
            pdf_ocr._vertical_text_region(horizontal, (300, 500))
        )

    def test_rotated_crop_replaces_bad_vertical_lines_and_keeps_upright_text(self):
        class FakeEngine:
            def __init__(self):
                self.calls = 0
                self.rotated_sizes = []

            def __call__(self, image):
                self.calls += 1
                if self.calls == 1:
                    return SimpleNamespace(
                        txts=("x", "y", "z", "Page heading"),
                        scores=(0.31, 0.32, 0.30, 0.96),
                        boxes=(
                            VerticalRegionRecoveryTests._vertical_boxes()
                            + [((10, 10), (180, 10), (180, 34), (10, 34))]
                        ),
                    )
                self.rotated_sizes.append(image.size)
                if self.calls == 2:
                    return SimpleNamespace(
                        txts=("ZONE | ASSET | VALUE", "PMP-1O | 0.84 bar | 06:15"),
                        scores=(0.96, 0.94),
                        boxes=(),
                    )
                return SimpleNamespace(
                    txts=("no useful text",),
                    scores=(0.30,),
                    boxes=(),
                )

        image = Image.new("RGB", (300, 500), "white")
        engine = FakeEngine()
        try:
            text, confidence, corrections = pdf_ocr._recognise_page_image(
                engine, image
            )
        finally:
            image.close()

        self.assertEqual(engine.calls, 3)
        self.assertEqual(engine.rotated_sizes[0], engine.rotated_sizes[1])
        self.assertIn("Page heading", text)
        self.assertIn("PMP-1O", text)
        self.assertNotIn("\nx\n", text)
        self.assertNotIn("\ny\n", text)
        self.assertNotIn("\nz\n", text)
        self.assertEqual(corrections, ("vertical_region_rotation_90",))
        self.assertIsNotNone(confidence)

    def test_rotated_table_crop_uses_geometry_to_restore_row_order(self):
        headers = ["Zone", "Asset", "Value", "Inspection", "Next action"]
        rows = [
            ["A-1", "PMP-1O", "0.84 bar", "06:15", "RECHECK"],
            ["A-2", "PMP-10", "0.48 bar", "06:45", "RELEASE"],
            ["B-4", "VAL-08", "1,204.50 L", "07:10", "HOLD"],
            ["C-2", "VAL-0B", "1,204.05 L", "07:25", "REVIEW"],
            ["D-7", "SEN-17", "18.6 C", "08:00", "SIGN OFF"],
        ]
        expected_lines = headers + [
            value
            for row in rows
            for value in row
        ]

        # Simulate a sideways register. The page pass sees tall boxes, while
        # each rotated crop returns its cells in column-major detector order.
        vertical_boxes = [
            ((100, 200), (112, 200), (112, 800), (100, 800)),
            ((300, 220), (312, 220), (312, 820), (300, 820)),
            ((500, 240), (512, 240), (512, 840), (500, 840)),
            ((700, 260), (712, 260), (712, 860), (700, 860)),
        ]
        crop_texts = []
        crop_boxes = []
        for column, values in enumerate(zip(headers, *rows)):
            for row, value in enumerate(values):
                left = 12 + column * 138
                top = 18 + row * 30
                crop_texts.append(value)
                crop_boxes.append((
                    (left, top),
                    (left + 112, top),
                    (left + 112, top + 17),
                    (left, top + 17),
                ))

        class FakeEngine:
            def __init__(self):
                self.calls = 0
                self.rotated_sizes = []

            def __call__(self, image):
                self.calls += 1
                if self.calls == 1:
                    return SimpleNamespace(
                        txts=("x", "y", "z", "w", "Page heading"),
                        scores=(0.31, 0.32, 0.30, 0.33, 0.96),
                        boxes=(
                            *vertical_boxes,
                            ((10, 10), (260, 10), (260, 34), (10, 34)),
                        ),
                    )
                self.rotated_sizes.append(image.size)
                return SimpleNamespace(
                    txts=tuple(crop_texts),
                    scores=(0.95,) * len(crop_texts),
                    boxes=tuple(crop_boxes),
                )

        image = Image.new("RGB", (900, 1400), "white")
        engine = FakeEngine()
        try:
            text, confidence, corrections = pdf_ocr._recognise_page_image(
                engine, image
            )
        finally:
            image.close()

        self.assertEqual(engine.calls, 3)
        self.assertEqual(engine.rotated_sizes[0], engine.rotated_sizes[1])
        self.assertEqual(text.splitlines(), ["Page heading", *expected_lines])
        self.assertEqual(
            corrections,
            (
                "vertical_region_rotation_90",
                "vertical_region_reading_order_rows_5",
            ),
        )
        self.assertIsNotNone(confidence)

    def test_horizontal_page_uses_only_one_ocr_pass(self):
        class FakeEngine:
            def __init__(self):
                self.calls = 0

            def __call__(self, image):
                self.calls += 1
                return SimpleNamespace(
                    txts=("Ordinary horizontal page text.",),
                    scores=(0.94,),
                    boxes=(
                        ((10, 10), (200, 10), (200, 35), (10, 35)),
                    ),
                )

        image = Image.new("RGB", (300, 500), "white")
        engine = FakeEngine()
        try:
            text, confidence, corrections = pdf_ocr._recognise_page_image(
                engine, image
            )
        finally:
            image.close()

        self.assertEqual(engine.calls, 1)
        self.assertEqual(text, "Ordinary horizontal page text.")
        self.assertAlmostEqual(confidence, 0.94)
        self.assertEqual(corrections, ())


class PdfOcrFallbackTests(unittest.TestCase):
    @staticmethod
    def _page(text="", images=None):
        if images is None:
            images = (
                {"scan": SimpleNamespace(data=b"x" * (8 * 1024), name="scan.png")}
                if not text.strip()
                else {}
            )
        return SimpleNamespace(
            extract_text=lambda: text,
            images=images,
        )

    def _extract(self, pages, session, **kwargs):
        factory_calls = []

        adapter = FakeOcrAdapter(session, factory_calls)
        reader = SimpleNamespace(pages=list(pages))
        result = extraction.extract_pdf(
            Path("synthetic-scanned.pdf"),
            reader_factory=lambda _path: reader,
            ocr_enabled=True,
            ocr_adapter=adapter,
            **kwargs,
        )
        return result, factory_calls

    def test_image_only_page_becomes_searchable_ocr_text_with_page_provenance(self):
        session = FakeOcrSession({
            1: SimpleNamespace(
                text="School dinners must be ordered in advance.",
                mean_confidence=0.94,
                engine="fake-ocr",
            )
        })
        result, calls = self._extract([self._page()], session)

        self.assertEqual(len(calls), 1)
        self.assertEqual(session.pages_seen, [1])
        self.assertTrue(session.closed)
        ocr_blocks = [
            block for block in result.blocks
            if isinstance(block, extraction.TextBlock) and block.kind == "ocr"
        ]
        self.assertEqual(len(ocr_blocks), 1)
        self.assertEqual(ocr_blocks[0].page_number, 1)
        self.assertIn("fake-ocr", ocr_blocks[0].location)
        self.assertIn("0.94", ocr_blocks[0].location)
        self.assertIn(
            "School dinners must be ordered in advance.",
            extraction.serialize_extraction(result),
        )

    def test_ocr_correction_provenance_is_persisted_in_page_location(self):
        session = FakeOcrSession({
            1: SimpleNamespace(
                text="Page heading. Recovered sideways table row PMP-1O 0.84 bar.",
                mean_confidence=0.91,
                engine="fake-ocr",
                corrections=("vertical_region_rotation_90",),
            )
        })
        result, _calls = self._extract([self._page()], session)
        block = next(
            item for item in result.blocks
            if isinstance(item, extraction.TextBlock) and item.kind == "ocr"
        )
        self.assertIn("vertical_region_rotation_90", block.location)

    def test_mixed_page_keeps_native_text_and_adds_only_new_ocr_lines(self):
        session = FakeOcrSession({
            1: SimpleNamespace(
                text="NATIVE HEADER\nScanned paragraph remains searchable.",
                mean_confidence=0.91,
                engine="fake-ocr",
            )
        })
        result, _calls = self._extract(
            [self._page(
                "NATIVE HEADER",
                images={
                    "scan": SimpleNamespace(
                        data=b"x" * (8 * 1024),
                        name="mixed-page-scan.png",
                    )
                },
            )],
            session,
        )
        text = extraction.serialize_extraction(result)

        self.assertEqual(text.count("NATIVE HEADER"), 1)
        self.assertEqual(text.count("Scanned paragraph remains searchable."), 1)
        self.assertTrue(any(
            isinstance(block, extraction.TextBlock)
            and block.kind == "ocr"
            and block.page_number == 1
            for block in result.blocks
        ))
        self.assertTrue(session.closed)

    def test_large_embedded_image_triggers_ocr_even_with_long_native_text(self):
        image = SimpleNamespace(data=b"x" * (16 * 1024), name="scan.bin")
        session = FakeOcrSession({
            1: SimpleNamespace(
                text="Text inside the scanned figure.",
                mean_confidence=0.88,
                engine="fake-ocr",
            )
        })
        native_text = "Selectable page introduction. " * 8
        result, _calls = self._extract(
            [self._page(native_text, images={"/Im0": image})],
            session,
        )

        self.assertEqual(session.pages_seen, [1])
        text = extraction.serialize_extraction(result)
        self.assertIn("Selectable page introduction.", text)
        self.assertIn("Text inside the scanned figure.", text)
        self.assertTrue(any(
            warning.code == "pdf.image_extraction_failed"
            for warning in result.warnings
        ))

    def test_small_embedded_scan_triggers_ocr_beside_long_native_text(self):
        image = SimpleNamespace(data=b"x" * (8 * 1024), name="small-scan.bin")
        session = FakeOcrSession({
            1: SimpleNamespace(
                text="Small scanned annotation recovered.",
                mean_confidence=0.87,
                engine="fake-ocr",
            )
        })
        native_text = "A long selectable introduction remains untouched. " * 5
        result, _calls = self._extract(
            [self._page(native_text, images={"/Im0": image})],
            session,
        )

        self.assertEqual(session.pages_seen, [1])
        text = extraction.serialize_extraction(result)
        self.assertIn("A long selectable introduction remains untouched.", text)
        self.assertIn("Small scanned annotation recovered.", text)

    def test_pdf_image_does_not_duplicate_the_page_native_text(self):
        native_text = (
            "School of Sanctuary concepts will be taught and promoted within "
            "the PSHE curriculum."
        )
        image = SimpleNamespace(
            data=b"\\x89PNG\\r\\n\\x1a\\n" + b"test-image-bytes",
            name="school-logo.png",
        )
        session = FakeOcrSession()
        result, _calls = self._extract(
            [self._page(native_text, images={"/Im0": image})],
            session,
        )

        serialised = extraction.serialize_extraction(result)
        self.assertEqual(serialised.count(native_text), 1)
        self.assertNotIn("Nearby source text:", serialised)
        image_blocks = [
            block for block in result.blocks
            if isinstance(block, extraction.ImageBlock)
        ]
        self.assertEqual(len(image_blocks), 1)
        self.assertIn(native_text, image_blocks[0].context_text)
        self.assertEqual(image_blocks[0].page_number, 1)

    def test_blank_separator_page_does_not_start_ocr(self):
        session = FakeOcrSession()
        result, calls = self._extract(
            [self._page("", images={})],
            session,
        )

        self.assertEqual(calls, [])
        self.assertEqual(session.pages_seen, [])
        self.assertEqual(result.blocks, ())
        self.assertFalse(session.closed)

    def test_native_text_page_is_not_sent_to_ocr(self):
        native_text = "Selectable text is already available on this page. " * 4
        session = FakeOcrSession()
        result, calls = self._extract([self._page(native_text)], session)

        self.assertEqual(calls, [])
        self.assertEqual(session.pages_seen, [])
        self.assertFalse(session.closed)
        self.assertIn(native_text.strip(), extraction.serialize_extraction(result))

    def test_ocr_failure_is_reported_and_session_is_closed(self):
        session = FakeOcrSession(error=RuntimeError("injected OCR failure"))
        result, _calls = self._extract([self._page()], session)

        warning = next(
            warning for warning in result.warnings
            if warning.code == "pdf.ocr_failed"
        )
        self.assertEqual(warning.severity, "warning")
        self.assertEqual(warning.location, "PDF page 1")
        self.assertFalse(any(
            isinstance(block, extraction.TextBlock) and block.kind == "ocr"
            for block in result.blocks
        ))
        self.assertTrue(any(
            isinstance(block, extraction.ImageBlock)
            for block in result.blocks
        ))
        self.assertTrue(session.closed)

    def test_ocr_page_limit_stops_further_page_rendering(self):
        session = FakeOcrSession({
            1: SimpleNamespace(
                text="Recovered first page.",
                mean_confidence=0.9,
                engine="fake-ocr",
            )
        })
        result, _calls = self._extract(
            [self._page(), self._page()],
            session,
            ocr_max_pages=1,
        )

        self.assertEqual(session.pages_seen, [1])
        self.assertTrue(any(
            warning.code == "pdf.ocr_page_limit"
            for warning in result.warnings
        ))
        self.assertIn("Recovered first page.", extraction.serialize_extraction(result))
        self.assertTrue(session.closed)

    def test_ocr_text_obeys_existing_document_text_byte_limit(self):
        session = FakeOcrSession({
            1: SimpleNamespace(
                text="This OCR result is deliberately longer than the limit.",
                mean_confidence=0.9,
                engine="fake-ocr",
            )
        })
        result, _calls = self._extract(
            [self._page()],
            session,
            max_bytes=12,
        )

        self.assertFalse(any(
            isinstance(block, extraction.TextBlock) and block.kind == "ocr"
            for block in result.blocks
        ))
        self.assertTrue(any(
            warning.code == "pdf.ocr_text_limit"
            and warning.severity == "warning"
            for warning in result.warnings
        ))
        self.assertTrue(session.closed)


    def test_shared_dedup_removes_rewrapped_native_passage(self):
        native = (
            "The native PDF passage explains why families should check "
            "the gate before leaving."
        )
        recognised = (
            "The native PDF passage explains why families should\n"
            "check the gate before leaving.\n"
            "A handwritten note says return tomorrow."
        )
        self.assertEqual(
            pdf_adapters.deduplicate_ocr_text(native, recognised),
            "A handwritten note says return tomorrow.",
        )

    def test_shared_dedup_handles_unicode_accents_and_cjk(self):
        duplicate_pairs = (
            (
                "L’école accueille les élèves à cœur ouvert.",
                "L’ÉCOLE accueille les élèves à cœur ouvert !",
            ),
            (
                "Die Schülerinnen und Schüler lernen über Umwelt und Nachhaltigkeit.",
                "DIE SCHÜLERINNEN UND SCHÜLER LERNEN ÜBER UMWELT UND NACHHALTIGKEIT!",
            ),
            (
                "学校尊重每一位学生，并为所有孩子提供安全的学习环境。",
                "学校尊重每一位学生，并为所有孩子提供安全的学习环境！",
            ),
            (
                "すべての子どもが安心して学べる学校を目指します。",
                "すべての子どもが安心して学べる学校を目指します！",
            ),
        )
        for native, recognised in duplicate_pairs:
            with self.subTest(native=native):
                self.assertEqual(
                    pdf_adapters.deduplicate_ocr_text(native, recognised),
                    "",
                )

    def test_shared_dedup_keeps_sentence_that_adds_a_negation(self):
        native = (
            "School of Sanctuary concepts will be taught and promoted "
            "within the PSHE curriculum."
        )
        recognised = (
            "School of Sanctuary concepts will not be taught and promoted "
            "within the PSHE curriculum."
        )
        self.assertEqual(
            pdf_adapters.deduplicate_ocr_text(native, recognised),
            recognised,
        )

    def test_shared_dedup_keeps_new_multilingual_sentences_after_duplicates(self):
        cases = (
            (
                "学校尊重每一位学生，并为所有孩子提供安全的学习环境。",
                "学校尊重每一位学生，并为所有孩子提供安全的学习环境。\n"
                "学校将在星期五举办家庭阅读活动。",
                "学校将在星期五举办家庭阅读活动。",
            ),
            (
                "すべての子どもが安心して学べる学校を目指します。",
                "すべての子どもが安心して学べる学校を目指します。\n"
                "来週、保護者向けの説明会を開催します。",
                "来週、保護者向けの説明会を開催します。",
            ),
        )
        for native, recognised, expected in cases:
            with self.subTest(native=native):
                self.assertEqual(
                    pdf_adapters.deduplicate_ocr_text(native, recognised),
                    expected,
                )

    def test_pdf_image_context_is_preserved_in_metadata_but_not_serialized_twice(self):
        marker = (
            "School of Sanctuary concepts will be taught and promoted within "
            "the PSHE curriculum."
        )
        native_visual_text = (
            "School policy heading\n"
            f"{marker}\n"
            "Footer and page number"
        )
        content_stream_context = (
            "Footer and page number\n"
            "School policy heading\n"
            f"{marker}"
        )
        image = extraction.ImageBlock(
            context_text=content_stream_context,
            asset_id="c" * 64,
            media_type="image/png",
            location="PDF page 1, image resource /Im0",
            page_number=1,
        )
        result = extraction.ExtractionResult(
            (
                extraction.TextBlock(
                    native_visual_text,
                    location="PDF page 1",
                    page_number=1,
                ),
                image,
            )
        )
        serialised, _block_spans, occurrences = (
            extraction.serialize_extraction_with_block_spans(result)
        )
        self.assertEqual(serialised.count(marker), 1)
        self.assertNotIn("Nearby source text:", serialised)
        self.assertEqual(len(occurrences), 1)
        self.assertEqual(
            occurrences[0].block.context_text,
            content_stream_context,
        )


if __name__ == "__main__":
    unittest.main()
