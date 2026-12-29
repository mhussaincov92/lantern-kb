"""Offline tests for native-first OCR fallback on scanned and mixed PDFs."""

from pathlib import Path
from types import SimpleNamespace
import unittest

import pdf_adapters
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


class PdfOcrFallbackTests(unittest.TestCase):
    @staticmethod
    def _page(text="", images=None):
        return SimpleNamespace(
            extract_text=lambda: text,
            images=images or {},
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

    def test_mixed_page_keeps_native_text_and_adds_only_new_ocr_lines(self):
        session = FakeOcrSession({
            1: SimpleNamespace(
                text="NATIVE HEADER\nScanned paragraph remains searchable.",
                mean_confidence=0.91,
                engine="fake-ocr",
            )
        })
        result, _calls = self._extract(
            [self._page("NATIVE HEADER")],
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
        self.assertEqual(warning.severity, "error")
        self.assertEqual(warning.location, "PDF page 1")
        self.assertEqual(result.blocks, ())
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
            warning.code == "pdf.ocr_failed"
            and warning.severity == "error"
            for warning in result.warnings
        ))
        self.assertTrue(session.closed)

    def test_ocr_deduplicates_rewrapped_native_text_and_short_ocr_fragments(self):
        native_text = (
            "School of Sanctuary concepts will be taught and promoted within the "
            "PSHE curriculum, throughout the year and to all year groups."
        )
        recognised_text = (
            "School of\n"
            "Sanctuary concepts\n"
            "will be\n"
            "taught and\n"
            "promoted within\n"
            "the PSHE\n"
            "curriculum, throughout the year and to all year groups."
        )

        self.assertEqual(
            extraction._pdf_ocr_additional_lines(native_text, recognised_text),
            "",
        )

    def test_ocr_deduplicates_a_small_recognition_error_without_bag_of_words_matching(self):
        native_text = (
            "The school's sanctuary concepts are actively promoted throughout "
            "the curriculum."
        )
        recognised_text = (
            "The school's sanctuary concepts are actively promotee throughout "
            "the curriculum."
        )

        self.assertEqual(
            extraction._pdf_ocr_additional_lines(native_text, recognised_text),
            "",
        )

    def test_ocr_group_matching_handles_small_errors_on_short_wrapped_fragments(self):
        native_text = (
            "School of Sanctuary concepts will be taught and promoted within "
            "the PSHE curriculum."
        )
        recognised_text = (
            "School of\n"
            "Sanctuary concepts will\n"
            "be taught and\n"
            "promotee\n"
            "within the PSHE\n"
            "curriculum."
        )

        self.assertEqual(
            extraction._pdf_ocr_additional_lines(native_text, recognised_text),
            "",
        )

    def test_ocr_preserves_a_similar_sentence_that_adds_new_meaning(self):
        native_text = (
            "School of Sanctuary concepts will be taught and promoted within "
            "the PSHE curriculum."
        )
        recognised_text = (
            "School of Sanctuary concepts will not be taught and promoted "
            "within the PSHE curriculum."
        )

        self.assertEqual(
            extraction._pdf_ocr_additional_lines(native_text, recognised_text),
            recognised_text,
        )

    def test_ocr_duplicate_detection_preserves_unicode_scripts_and_accents(self):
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
        for native_text, recognised_text in duplicate_pairs:
            with self.subTest(native_text=native_text):
                self.assertEqual(
                    extraction._pdf_ocr_additional_lines(
                        native_text, recognised_text
                    ),
                    "",
                )

        new_chinese_text = "学校将在星期五举办家庭阅读活动。"
        self.assertEqual(
            extraction._pdf_ocr_additional_lines(
                "学校尊重每一位学生。",
                new_chinese_text,
            ),
            new_chinese_text,
        )

    def test_ocr_preserves_new_multilingual_sentences_after_unicode_normalisation(self):
        examples = (
            (
                "L’école accueille les élèves à cœur ouvert.",
                "Les familles visiteront l’école vendredi après-midi.",
            ),
            (
                "Die Schülerinnen und Schüler lernen über Umwelt und Nachhaltigkeit.",
                "Die Schülerinnen besuchen am Freitag das Naturkundemuseum.",
            ),
            (
                "学校尊重每一位学生，并为所有孩子提供安全的学习环境。",
                "学校将在星期五举办家庭阅读活动。",
            ),
            (
                "すべての子どもが安心して学べる学校を目指します。",
                "来週、保護者向けの説明会を開催します。",
            ),
        )
        for native_text, new_text in examples:
            with self.subTest(native_text=native_text):
                self.assertEqual(
                    extraction._pdf_ocr_additional_lines(native_text, new_text),
                    new_text,
                )

    def test_image_context_deduplication_joins_native_blocks_with_real_newlines(self):
        first = "The first native block contains the school introduction."
        second = (
            "School of Sanctuary concepts will be taught and promoted within "
            "the PSHE curriculum."
        )
        result = extraction.ExtractionResult(
            (
                extraction.TextBlock(first),
                extraction.TextBlock(second),
                extraction.ImageBlock(
                    context_text=f"{first}\n{second}",
                    asset_id="a" * 64,
                    media_type="image/png",
                ),
            )
        )

        serialised = extraction.serialize_extraction(result)
        self.assertEqual(serialised.count("School of Sanctuary concepts"), 1)
        self.assertNotIn("Nearby source text:", serialised)

    def test_image_context_deduplication_preserves_unicode_matching(self):
        first = "L’école accueille les élèves à cœur ouvert."
        second = "学校尊重每一位学生，并为所有孩子提供安全的学习环境。"
        result = extraction.ExtractionResult(
            (
                extraction.TextBlock(first),
                extraction.TextBlock(second),
                extraction.ImageBlock(
                    context_text=f"{first}\n{second}",
                    asset_id="b" * 64,
                    media_type="image/png",
                ),
            )
        )

        serialised = extraction.serialize_extraction(result)
        self.assertNotIn("Nearby source text:", serialised)
        self.assertEqual(serialised.count("学校尊重每一位学生"), 1)

    def test_ocr_keeps_a_whole_new_sentence_when_its_first_line_matches_native_text(self):
        native_text = (
            "School of Sanctuary concepts will be taught and promoted within "
            "the PSHE curriculum."
        )
        recognised_text = (
            "School of Sanctuary concepts will\n"
            "not be taught and promoted within\n"
            "the PSHE curriculum."
        )

        self.assertEqual(
            extraction._pdf_ocr_additional_lines(native_text, recognised_text),
            recognised_text,
        )

    def test_ocr_sentence_groups_remove_long_reflowed_duplicate_but_keep_new_sentence(self):
        duplicate_sentence = (
            "School of Sanctuary concepts will be taught and promoted within "
            "the PSHE curriculum."
        )
        new_sentence = "Families will receive further information next week."
        native_text = duplicate_sentence
        recognised_text = (
            "School of Sanctuary\n"
            "concepts will be taught\n"
            "and promoted within the\n"
            "PSHE curriculum.\n"
            "Families will receive further information next week."
        )

        self.assertEqual(
            extraction._pdf_ocr_additional_lines(native_text, recognised_text),
            new_sentence,
        )

    def test_ocr_sentence_group_preserves_a_new_chinese_sentence(self):
        native_text = "学校尊重每一位学生。"
        recognised_text = (
            "学校尊重每一位学生，\n"
            "并为所有孩子提供安全的学习环境。"
        )

        self.assertEqual(
            extraction._pdf_ocr_additional_lines(native_text, recognised_text),
            recognised_text,
        )

    def test_ocr_sentence_group_removes_duplicate_chinese_sentence_before_new_content(self):
        duplicate_sentence = "学校尊重每一位学生，并为所有孩子提供安全的学习环境。"
        new_sentence = "学校将在星期五举办家庭阅读活动。"
        recognised_text = f"{duplicate_sentence}\n{new_sentence}"

        self.assertEqual(
            extraction._pdf_ocr_additional_lines(
                duplicate_sentence, recognised_text
            ),
            new_sentence,
        )

    def test_ocr_sentence_group_removes_duplicate_japanese_sentence_before_new_content(self):
        duplicate_sentence = "すべての子どもが安心して学べる学校を目指します。"
        new_sentence = "来週、保護者向けの説明会を開催します。"
        recognised_text = f"{duplicate_sentence}\n{new_sentence}"

        self.assertEqual(
            extraction._pdf_ocr_additional_lines(
                duplicate_sentence, recognised_text
            ),
            new_sentence,
        )

    def test_ocr_deduplication_uses_coordinate_ordered_native_lines(self):
        # Content-stream order can differ from the visual order used by both
        # the native TextBlocks and RapidOCR. Deduplication must compare the
        # OCR result with the native visual lines, not the stream-order text.
        content_stream_text = (
            "Footer first, then the school paragraph, then the heading."
        )
        visual_sentence = (
            "School of Sanctuary concepts will be taught and promoted within "
            "the PSHE curriculum."
        )
        native_lines = [
            extraction._PdfLine(
                y=200.0,
                fragments=(),
                cells=(),
                plain_text=(
                    "School of Sanctuary concepts will be taught and"
                ),
            ),
            extraction._PdfLine(
                y=180.0,
                fragments=(),
                cells=(),
                plain_text="promoted within the PSHE curriculum.",
            ),
        ]
        recognised_text = (
            "School of Sanctuary concepts will be taught and promoted within\n"
            "the PSHE curriculum."
        )

        comparison_text = extraction._native_pdf_text_for_ocr(
            content_stream_text, native_lines
        )
        self.assertEqual(
            comparison_text,
            "School of Sanctuary concepts will be taught and\n"
            "promoted within the PSHE curriculum.",
        )
        self.assertEqual(
            extraction._pdf_ocr_additional_lines(
                comparison_text, recognised_text
            ),
            "",
        )

    def test_pdf_image_context_is_preserved_in_metadata_but_not_serialized_twice(self):
        marker = (
            "School of Sanctuary concepts will be taught and promoted within "
            "the PSHE curriculum."
        )
        # PDF content-stream order differs from the coordinate/reading order
        # used by the native TextBlocks. Whole-page substring comparison cannot
        # recognise this as duplicate context, but the image still needs its
        # context stored for image retrieval and provenance.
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
