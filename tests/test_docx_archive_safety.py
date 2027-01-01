"""Security tests for DOCX ZIP archive expansion limits."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from docx import Document

import lantern_kb as kb


class FakeZipArchive:
    def __init__(self, members):
        self.members = members

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False

    def infolist(self):
        return self.members


def zip_member(name, uncompressed, compressed, flag_bits=0):
    return SimpleNamespace(
        filename=name,
        file_size=uncompressed,
        compress_size=compressed,
        flag_bits=flag_bits,
    )


class DocxArchiveSafetyTests(unittest.TestCase):
    def validate_members(self, members):
        fake_archive = FakeZipArchive(members)
        with patch.object(kb.zipfile, "ZipFile", return_value=fake_archive):
            kb._validate_docx_archive(Path("sample.docx"))

    def test_valid_docx_archive_is_still_readable(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "safe.docx"
            doc = Document()
            doc.add_paragraph("DOCX text remains available after archive checks.")
            doc.save(path)

            extracted = kb.extract_file_text(path)

        self.assertIn("DOCX text remains available after archive checks.", extracted)

    def test_docx_extracted_text_is_bounded_while_collecting_paragraphs(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "large-text.docx"
            doc = Document()
            doc.add_paragraph("12345")
            doc.add_paragraph("67890")
            doc.save(path)

            with patch.object(kb, "MAX_EXTRACTED_TEXT_BYTES", 8):
                with self.assertRaisesRegex(ValueError, "Extracted text exceeds"):
                    kb.extract_file_text(path)

    def test_archive_member_count_is_bounded(self):
        members = [
            zip_member(f"word/part-{index}.xml", 0, 0)
            for index in range(kb.DOCX_ARCHIVE_MAX_MEMBERS + 1)
        ]
        with self.assertRaisesRegex(ValueError, "members"):
            self.validate_members(members)

    def test_single_uncompressed_member_size_is_bounded(self):
        member = zip_member(
            "word/document.xml",
            kb.DOCX_ARCHIVE_MAX_MEMBER_BYTES + 1,
            kb.DOCX_ARCHIVE_MAX_MEMBER_BYTES + 1,
        )
        with self.assertRaisesRegex(ValueError, "member is too large"):
            self.validate_members([member])

    def test_total_uncompressed_archive_size_is_bounded(self):
        size = 48 * 1024 * 1024
        members = [
            zip_member(f"word/part-{index}.xml", size, 64 * 1024)
            for index in range(3)
        ]
        with self.assertRaisesRegex(ValueError, "uncompressed import limit"):
            self.validate_members(members)

    def test_extreme_member_compression_ratio_is_rejected(self):
        member = zip_member("word/document.xml", 2 * 1024 * 1024, 1024)
        with self.assertRaisesRegex(ValueError, "suspicious compression ratio"):
            self.validate_members([member])

    def test_encrypted_members_are_rejected(self):
        member = zip_member("word/document.xml", 10, 10, flag_bits=0x1)
        with self.assertRaisesRegex(ValueError, "Encrypted DOCX"):
            self.validate_members([member])

    def test_duplicate_archive_member_names_are_rejected(self):
        members = [
            zip_member("word/document.xml", 100, 80),
            zip_member("word/document.xml", 120, 90),
        ]
        with self.assertRaisesRegex(ValueError, "duplicate member"):
            self.validate_members(members)

    def test_archive_preflight_runs_before_python_docx_parser(self):
        path = Path("blocked.docx")
        with patch.object(
            kb, "_validate_docx_archive", side_effect=ValueError("archive rejected")
        ), patch.object(kb, "Document") as parser:
            with self.assertRaisesRegex(ValueError, "archive rejected"):
                kb.extract_file_text(path)

        parser.assert_not_called()


if __name__ == "__main__":
    unittest.main()
