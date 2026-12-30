"""Unit checks for the V2 OCR benchmark scoring helpers."""

import unittest

import structured_extraction as extraction
from tools.evaluate_ocr_benchmark import _error_rates, _page_texts


class OcrBenchmarkEvaluatorTests(unittest.TestCase):
    def test_page_spans_rebuild_native_text_and_keep_ocr_on_its_page(self):
        result = extraction.ExtractionResult(
            blocks=(
                extraction.TextBlock("Native page one.\nNative page two."),
                extraction.TextBlock(
                    "Scanned page two supplement.",
                    kind="ocr",
                    location="PDF page 2, OCR RapidOCR, mean confidence 0.91",
                    page_number=2,
                ),
                extraction.ImageBlock(
                    asset_id="a" * 64,
                    media_type="image/png",
                    location="PDF page 2, image resource",
                    page_number=2,
                ),
            ),
            page_spans=(
                extraction.PageSpan(1, 0, 16, "PDF page 1"),
                extraction.PageSpan(2, 17, 33, "PDF page 2"),
            ),
        )

        pages = _page_texts(result, 2)
        self.assertEqual(pages[1], "Native page one.")
        self.assertIn("Native page two.", pages[2])
        self.assertIn("Scanned page two supplement.", pages[2])

    def test_page_numbered_native_and_table_blocks_are_preserved(self):
        result = extraction.ExtractionResult(
            blocks=(
                extraction.TextBlock(
                    "Native heading", page_number=1, location="PDF page 1"
                ),
                extraction.TableBlock(
                    rows=(("A-1", "06:45"),),
                    page_number=2,
                    location="PDF page 2",
                ),
            )
        )
        pages = _page_texts(result, 2)
        self.assertIn("Native heading", pages[1])
        self.assertIn("A-1", pages[2])
        self.assertIn("06:45", pages[2])

    def test_continued_table_rows_are_attributed_to_their_source_pages(self):
        result = extraction.ExtractionResult(
            blocks=(
                extraction.TableBlock(
                    rows=(
                        ("A-1", "Page one value"),
                        ("B-2", "Page two value"),
                    ),
                    headers=("Record", "Value"),
                    header_source="repeated native table header",
                    header_rows=(("Record", "Value"),),
                    page_number=1,
                    location="PDF pages 1-2, continued table",
                    source_pages=(1, 2),
                    row_page_numbers=(1, 2),
                ),
            )
        )

        pages = _page_texts(result, 2)
        self.assertIn("A-1", pages[1])
        self.assertIn("Page one value", pages[1])
        self.assertNotIn("B-2", pages[1])
        self.assertNotIn("Page two value", pages[1])
        self.assertIn("B-2", pages[2])
        self.assertIn("Page two value", pages[2])
        self.assertNotIn("A-1", pages[2])
        self.assertNotIn("Page one value", pages[2])

    def test_error_rates_ignore_case_and_whitespace_but_keep_token_errors(self):
        cer, wer = _error_rates(
            "PMP-1O   -0.08 kPa",
            "pmp-1o\n-0.08   KPA",
        )
        self.assertEqual(cer, 0.0)
        self.assertEqual(wer, 0.0)

        cer, wer = _error_rates("PMP-1O", "PMP-10")
        self.assertGreater(cer, 0.0)
        self.assertGreater(wer, 0.0)


if __name__ == "__main__":
    unittest.main()
