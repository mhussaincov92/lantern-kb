"""PDF extraction resource-bound regression tests."""

import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import lantern_kb as kb


class PDFSafetyTests(unittest.TestCase):
    def test_pdf_page_count_is_checked_before_extracting_page_text(self):
        page = Mock()
        reader = SimpleNamespace(pages=[page] * (kb.PDF_MAX_PAGES + 1), close=Mock())

        with patch.object(kb, "PdfReader", return_value=reader):
            with self.assertRaisesRegex(ValueError, "10,000-page extraction limit"):
                kb.extract_file_text(Path("very-large.pdf"))

        page.extract_text.assert_not_called()
        reader.close.assert_called_once_with()

    def test_pdf_extracted_text_is_bounded_as_pages_are_processed(self):
        pages = [
            SimpleNamespace(extract_text=Mock(return_value="12345678")),
            SimpleNamespace(extract_text=Mock(return_value="abcdefgh")),
        ]
        reader = SimpleNamespace(pages=pages)

        with patch.object(kb, "PdfReader", return_value=reader), patch.object(
            kb, "MAX_EXTRACTED_TEXT_BYTES", 12
        ):
            with self.assertRaisesRegex(ValueError, "Extracted text exceeds"):
                kb.extract_file_text(Path("large-text.pdf"))

        for page in pages:
            page.extract_text.assert_called_once_with()

    def test_pdf_reader_is_closed_when_page_extraction_fails(self):
        page = SimpleNamespace(
            extract_text=Mock(side_effect=ValueError("damaged page content"))
        )
        reader = SimpleNamespace(pages=[page], close=Mock())

        with patch.object(kb, "PdfReader", return_value=reader):
            with self.assertRaisesRegex(ValueError, "damaged page content"):
                kb.extract_file_text(Path("damaged-page.pdf"))

        reader.close.assert_called_once_with()

    def test_pdf_within_page_limit_keeps_text_extraction_compatible(self):
        pages = [
            SimpleNamespace(extract_text=Mock(return_value="First PDF page.")),
            SimpleNamespace(extract_text=Mock(return_value="Second PDF page.")),
        ]
        reader = SimpleNamespace(pages=pages, close=Mock())

        with patch.object(kb, "PdfReader", return_value=reader):
            extracted = kb.extract_file_text(Path("ordinary.pdf"))

        self.assertEqual(extracted, "First PDF page.\nSecond PDF page.")
        for page in pages:
            page.extract_text.assert_called_once_with()
        reader.close.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
