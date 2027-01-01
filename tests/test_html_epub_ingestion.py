"""HTML and EPUB extraction tests using only local, synthetic fixtures."""

import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import lantern_kb as kb


class HTMLAndEPUBIngestionTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_html_extracts_title_headings_and_readable_content(self):
        source = self.root / "article.html"
        source.write_text(
            """<!doctype html>
            <html><head><title>Useful Article</title>
            <style>.hidden { display: none }</style>
            <script>secret_script_payload()</script></head>
            <body><nav>Navigation clutter</nav>
            <main><h1>Chapter Heading</h1>
            <p>The main article contains searchable information.</p>
            <p>Visit <a href="https://example.invalid">the reference</a>.</p>
            </main><footer>Cookie settings and footer clutter</footer></body></html>""",
            encoding="utf-8",
        )

        extracted = kb.extract_file_text(source)
        self.assertIn("Useful Article", extracted)
        self.assertIn("Chapter Heading", extracted)
        self.assertIn("The main article contains searchable information.", extracted)
        self.assertIn("the reference", extracted)
        self.assertNotIn("secret_script_payload", extracted)
        self.assertNotIn("Navigation clutter", extracted)
        self.assertNotIn("Cookie settings", extracted)
        self.assertNotIn(".hidden", extracted)

    def test_html_extracted_text_is_bounded_during_parsing(self):
        source = self.root / "large.html"
        source.write_text(
            "<html><body><p>" + ("readable " * 20) + "</p></body></html>",
            encoding="utf-8",
        )

        with patch.object(kb, "MAX_EXTRACTED_TEXT_BYTES", 32):
            with self.assertRaisesRegex(ValueError, "Extracted text exceeds"):
                kb.extract_file_text(source)

    def test_plain_text_file_is_read_with_the_extracted_text_budget(self):
        source = self.root / "large.txt"
        source.write_text("A" * 100, encoding="utf-8")

        with patch.object(kb, "MAX_EXTRACTED_TEXT_BYTES", 16):
            with self.assertRaisesRegex(ValueError, "Extracted text exceeds"):
                kb.extract_file_text(source)

    def test_json_is_imported_as_original_text_without_building_object_graph(self):
        source = self.root / "sample.json"
        original = '{ "items": [1, 2, 3], "name": "Lantern" }\n'
        source.write_text(original, encoding="utf-8")

        with patch.object(
            kb.json, "loads", side_effect=AssertionError("JSON should stay as text")
        ):
            extracted = kb.extract_file_text(source)

        self.assertEqual(extracted, original)

    def test_epub_combined_chapter_text_is_bounded(self):
        source = self.root / "large-text.epub"
        with zipfile.ZipFile(source, "w", compression=zipfile.ZIP_DEFLATED) as book:
            book.writestr(
                "META-INF/container.xml",
                """<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
                <rootfiles><rootfile full-path="OPS/package.opf"/></rootfiles></container>""",
            )
            book.writestr(
                "OPS/package.opf",
                """<package xmlns="http://www.idpf.org/2007/opf">
                <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
                <dc:title>Book</dc:title></metadata>
                <manifest>
                  <item id="one" href="one.xhtml" media-type="application/xhtml+xml"/>
                  <item id="two" href="two.xhtml" media-type="application/xhtml+xml"/>
                </manifest>
                <spine><itemref idref="one"/><itemref idref="two"/></spine></package>""",
            )
            for name in ("one.xhtml", "two.xhtml"):
                book.writestr(
                    f"OPS/{name}",
                    "<html><body><p>" + ("x" * 100) + "</p></body></html>",
                )

        with patch.object(kb, "MAX_EXTRACTED_TEXT_BYTES", 160):
            with self.assertRaisesRegex(ValueError, "Extracted text exceeds"):
                kb.extract_file_text(source)

    def test_epub_extracts_metadata_chapters_and_ignores_non_content(self):
        source = self.root / "handbook.epub"
        with zipfile.ZipFile(source, "w", compression=zipfile.ZIP_DEFLATED) as book:
            book.writestr(
                "META-INF/container.xml",
                """<?xml version="1.0"?>
                <container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
                  <rootfiles><rootfile full-path="OPS/package.opf"
                    media-type="application/oebps-package+xml"/></rootfiles>
                </container>""",
            )
            book.writestr(
                "OPS/package.opf",
                """<?xml version="1.0"?>
                <package xmlns="http://www.idpf.org/2007/opf" version="3.0">
                  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
                    <dc:title>Lantern Handbook</dc:title>
                    <dc:creator>Example Author</dc:creator>
                  </metadata>
                  <manifest>
                    <item id="chapter1" href="text/chapter%20one.xhtml?view=reader#start"
                      media-type="application/xhtml+xml"/>
                    <item id="chapter2" href="text/chapter2.xhtml"
                      media-type="application/xhtml+xml"/>
                  </manifest>
                  <spine><itemref idref="chapter1"/><itemref idref="chapter2"/></spine>
                </package>""",
            )
            book.writestr(
                "OPS/text/chapter one.xhtml",
                """<html xmlns="http://www.w3.org/1999/xhtml"><head>
                <title>Getting Started</title></head><body><h1>First Chapter</h1>
                <p>EPUB chapter one contains searchable knowledge.</p>
                <script>do_not_import_this()</script></body></html>""",
            )
            book.writestr(
                "OPS/text/chapter2.xhtml",
                """<html xmlns="http://www.w3.org/1999/xhtml"><body>
                <h1>Second Chapter</h1><p>EPUB chapter two is in spine order.</p>
                </body></html>""",
            )

        extracted = kb.extract_file_text(source)
        self.assertIn("Title: Lantern Handbook", extracted)
        self.assertIn("Author: Example Author", extracted)
        self.assertIn("First Chapter", extracted)
        self.assertIn("EPUB chapter one contains searchable knowledge.", extracted)
        self.assertIn("Second Chapter", extracted)
        self.assertIn("EPUB chapter two is in spine order.", extracted)
        self.assertNotIn("do_not_import_this", extracted)

    def test_epub_rejects_traversal_in_package_document_path(self):
        source = self.root / "traversal-package.epub"
        with zipfile.ZipFile(source, "w", compression=zipfile.ZIP_DEFLATED) as book:
            book.writestr(
                "META-INF/container.xml",
                """<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
                <rootfiles><rootfile full-path="../outside.opf"/></rootfiles></container>""",
            )
            book.writestr("outside.opf", "<package/>")

        with self.assertRaisesRegex(ValueError, "package path escapes"):
            kb.extract_file_text(source)

    def test_epub_rejects_traversal_in_chapter_path(self):
        source = self.root / "traversal-chapter.epub"
        with zipfile.ZipFile(source, "w", compression=zipfile.ZIP_DEFLATED) as book:
            book.writestr(
                "META-INF/container.xml",
                """<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
                <rootfiles><rootfile full-path="OPS/package.opf"/></rootfiles></container>""",
            )
            book.writestr(
                "OPS/package.opf",
                """<package xmlns="http://www.idpf.org/2007/opf">
                <manifest><item id="chapter" href="../../outside.xhtml"
                media-type="application/xhtml+xml"/></manifest>
                <spine><itemref idref="chapter"/></spine></package>""",
            )
            book.writestr("outside.xhtml", "<html><body>outside</body></html>")

        with self.assertRaisesRegex(ValueError, "chapter path is invalid"):
            kb.extract_file_text(source)

    def test_epub_rejects_suspicious_compression_ratio(self):
        source = self.root / "high-ratio.epub"
        with zipfile.ZipFile(source, "w", compression=zipfile.ZIP_DEFLATED) as book:
            book.writestr("META-INF/container.xml", "A" * (1024 * 1024))
        with zipfile.ZipFile(source) as archive:
            with self.assertRaisesRegex(ValueError, "compression ratio"):
                kb._safe_epub_member(archive, "META-INF/container.xml")


    def test_epub_archive_preflight_rejects_duplicate_member_names(self):
        source = self.root / "duplicate-member.epub"
        with zipfile.ZipFile(source, "w", compression=zipfile.ZIP_DEFLATED) as book:
            book.writestr("mimetype", "application/epub+zip")
            book.writestr("mimetype", "application/epub+zip")
        with zipfile.ZipFile(source) as archive:
            with self.assertRaisesRegex(ValueError, "duplicate member"):
                kb._validate_epub_archive(archive)

    def test_epub_archive_preflight_rejects_encrypted_members(self):
        from types import SimpleNamespace

        encrypted = SimpleNamespace(
            filename="OPS/chapter.xhtml",
            file_size=20,
            compress_size=10,
            flag_bits=0x1,
        )
        archive = SimpleNamespace(infolist=lambda: [encrypted])
        with self.assertRaisesRegex(ValueError, "Encrypted EPUB"):
            kb._validate_epub_archive(archive)

    def test_epub_archive_preflight_rejects_unsafe_member_paths(self):
        from types import SimpleNamespace

        unsafe = SimpleNamespace(
            filename="OPS/../outside.xhtml",
            file_size=20,
            compress_size=10,
            flag_bits=0,
        )
        archive = SimpleNamespace(infolist=lambda: [unsafe])
        with self.assertRaisesRegex(ValueError, "member path is unsafe"):
            kb._validate_epub_archive(archive)

    def test_epub_member_reader_checks_actual_read_size(self):
        from types import SimpleNamespace

        class OversizedStream:
            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, traceback):
                return False

            def read(self, size):
                return b"x" * size

        member = SimpleNamespace(
            filename="OPS/chapter.xhtml",
            file_size=kb.EPUB_ARCHIVE_MAX_MEMBER_BYTES,
            compress_size=kb.EPUB_ARCHIVE_MAX_MEMBER_BYTES,
            flag_bits=0,
        )
        archive = SimpleNamespace(
            getinfo=lambda name: member,
            open=lambda info, mode: OversizedStream(),
        )
        with self.assertRaisesRegex(ValueError, "too large"):
            kb._safe_epub_member(archive, "OPS/chapter.xhtml")

    def test_epub_rejects_utf16_dtd_and_entity_declarations(self):
        malicious_xml = (
            '<!DOCTYPE container [<!ENTITY x "expanded">]>'
            '<container><rootfiles/></container>'
        ).encode("utf-16")

        with self.assertRaisesRegex(ValueError, "DTD/entity"):
            kb._parse_epub_xml(malicious_xml, "META-INF/container.xml")

    def test_epub_rejects_dtd_and_entity_declarations(self):
        source = self.root / "unsafe.epub"
        with zipfile.ZipFile(source, "w", compression=zipfile.ZIP_DEFLATED) as book:
            book.writestr(
                "META-INF/container.xml",
                """<!DOCTYPE container [<!ENTITY x "expanded">]>
                <container><rootfiles><rootfile full-path="OPS/package.opf"/>
                </rootfiles></container>""",
            )
            book.writestr("OPS/package.opf", "<package/>")

        with self.assertRaisesRegex(ValueError, "DTD/entity"):
            kb.extract_file_text(source)


if __name__ == "__main__":
    unittest.main()
