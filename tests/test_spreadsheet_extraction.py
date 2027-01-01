"""Offline regression and safety tests for XLSX and ODS extraction."""

from __future__ import annotations

import tempfile
import unittest
import warnings
import zipfile
from pathlib import Path
from unittest.mock import patch

import lantern_kb as kb
import spreadsheet_extraction as spreadsheets
import structured_extraction as structured


MAIN_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
TABLE_NS = "urn:oasis:names:tc:opendocument:xmlns:table:1.0"
OFFICE_NS = "urn:oasis:names:tc:opendocument:xmlns:office:1.0"
TEXT_NS = "urn:oasis:names:tc:opendocument:xmlns:text:1.0"
ODS_MIMETYPE = "application/vnd.oasis.opendocument.spreadsheet"


def write_xlsx(path: Path, *, unsafe_target: bool = False, external_link: bool = True) -> None:
    worksheet_one = f"""<?xml version="1.0" encoding="UTF-8"?>
    <worksheet xmlns="{MAIN_NS}">
      <sheetData>
        <row r="1">
          <c r="A1" t="s"><v>0</v></c>
          <c r="B1" t="inlineStr"><is><t>Quantity</t></is></c>
        </row>
        <row r="2">
          <c r="A2" t="s"><v>1</v></c>
          <c r="C2"><f>SUM(B2:B2)</f><v>12</v></c>
          <c r="D2" s="1"><v>45292</v></c>
        </row>
        <row r="3">
          <c r="A3" t="inlineStr"><is><t>Pears</t></is></c>
          <c r="B3" t="b"><v>1</v></c>
          <c r="C3" t="e"><v>#N/A</v></c>
        </row>
        <row r="4"><c r="A4" t="inlineStr"><is><t>Merged heading</t></is></c></row>
      </sheetData>
      <mergeCells count="1"><mergeCell ref="A4:B4"/></mergeCells>
    </worksheet>
    """
    worksheet_two = f"""<?xml version="1.0" encoding="UTF-8"?>
    <worksheet xmlns="{MAIN_NS}">
      <sheetData>
        <row r="1"><c r="A1" t="inlineStr"><is><t>Hidden sheet value</t></is></c></row>
      </sheetData>
    </worksheet>
    """
    workbook = f"""<?xml version="1.0" encoding="UTF-8"?>
    <workbook xmlns="{MAIN_NS}" xmlns:r="{REL_NS}">
      <workbookPr date1904="0"/>
      <sheets>
        <sheet name="Sales" sheetId="1" r:id="rId1"/>
        <sheet name="Internal" sheetId="2" state="hidden" r:id="rId2"/>
      </sheets>
    </workbook>
    """
    target_one = "../outside.xml" if unsafe_target else "worksheets/sheet1.xml"
    relationships = f"""<?xml version="1.0" encoding="UTF-8"?>
    <Relationships xmlns="{PKG_REL_NS}">
      <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="{target_one}"/>
      <Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet2.xml"/>
      {"<Relationship Id='rId3' Type='http://schemas.openxmlformats.org/officeDocument/2006/relationships/externalLink' Target='https://example.invalid/private.xlsx' TargetMode='External'/>" if external_link else ""}
    </Relationships>
    """
    shared_strings = f"""<?xml version="1.0" encoding="UTF-8"?>
    <sst xmlns="{MAIN_NS}" count="2" uniqueCount="2">
      <si><t>Product</t></si>
      <si><r><t>Apple</t></r><r><t>s &amp; pears</t></r></si>
    </sst>
    """
    styles = f"""<?xml version="1.0" encoding="UTF-8"?>
    <styleSheet xmlns="{MAIN_NS}">
      <numFmts count="1"><numFmt numFmtId="164" formatCode="yyyy-mm-dd"/></numFmts>
      <cellXfs count="2"><xf numFmtId="0"/><xf numFmtId="164"/></cellXfs>
    </styleSheet>
    """
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("xl/workbook.xml", workbook)
        archive.writestr("xl/_rels/workbook.xml.rels", relationships)
        archive.writestr("xl/sharedStrings.xml", shared_strings)
        archive.writestr("xl/styles.xml", styles)
        archive.writestr("xl/worksheets/sheet1.xml", worksheet_one)
        archive.writestr("xl/worksheets/sheet2.xml", worksheet_two)


def write_ods(path: Path, *, mimetype: str = ODS_MIMETYPE) -> None:
    content = f"""<?xml version="1.0" encoding="UTF-8"?>
    <office:document-content
      xmlns:office="{OFFICE_NS}"
      xmlns:table="{TABLE_NS}"
      xmlns:text="{TEXT_NS}">
      <office:body>
        <office:spreadsheet>
          <table:table table:name="Monthly">
            <table:table-row>
              <table:table-cell office:value-type="string"><text:p>Product</text:p></table:table-cell>
              <table:table-cell office:value-type="string"><text:p>Quantity</text:p></table:table-cell>
              <table:table-cell office:value-type="string"><text:p>Double</text:p></table:table-cell>
              <table:table-cell office:value-type="string"><text:p>Date</text:p></table:table-cell>
            </table:table-row>
            <table:table-row>
              <table:table-cell office:value-type="string"><text:p>Banana<text:s text:c="2"/>fruit</text:p></table:table-cell>
              <table:table-cell office:value-type="float" office:value="5"/>
              <table:table-cell table:formula="of:=[.B2]*2" office:value-type="float" office:value="10"/>
              <table:table-cell office:value-type="date" office:date-value="2026-12-31"/>
            </table:table-row>
            <table:table-row>
              <table:table-cell table:number-columns-spanned="2" office:value-type="string">
                <text:p>Merged ODS title</text:p>
              </table:table-cell>
              <table:covered-table-cell/>
              <table:table-cell office:value-type="string" office:string-value="Tail"/>
            </table:table-row>
            <table:table-row table:number-rows-repeated="2">
              <table:table-cell office:value-type="string" office:string-value="Repeated row"
                table:number-columns-repeated="2"/>
            </table:table-row>
          </table:table>
          <table:table table:name="Hidden" table:display="false">
            <table:table-row>
              <table:table-cell office:value-type="string"><text:p>Hidden ODS sheet</text:p></table:table-cell>
            </table:table-row>
          </table:table>
        </office:spreadsheet>
      </office:body>
    </office:document-content>
    """
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("mimetype", mimetype, compress_type=zipfile.ZIP_STORED)
        archive.writestr("content.xml", content)


def find_table(result, location_fragment: str) -> structured.TableBlock:
    for block in result.blocks:
        if isinstance(block, structured.TableBlock) and location_fragment in block.location:
            return block
    raise AssertionError(f"No table block found for {location_fragment!r}")


class SpreadsheetExtractionTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)

    def tearDown(self):
        self.temporary.cleanup()

    def test_xlsx_workbook_order_blank_cells_formula_cache_date_and_merges(self):
        path = self.root / "inventory.xlsx"
        write_xlsx(path)

        result = spreadsheets.extract_xlsx(path)
        text = structured.serialize_extraction(result)
        tables = [
            block for block in result.blocks
            if isinstance(block, structured.TableBlock)
        ]
        self.assertEqual(len(tables), 2)
        self.assertEqual(tables[0].section_path, ("Workbook", "Sales"))
        self.assertEqual(tables[0].rows[0], ("Product", "Quantity", "", ""))
        self.assertEqual(
            tables[0].rows[1],
            ("Apples & pears", "", "=SUM(B2:B2) [cached value: 12]", "2024-01-01"),
        )
        self.assertEqual(tables[0].rows[2], ("Pears", "TRUE", "#N/A", ""))
        self.assertEqual(tables[0].rows[3], ("Merged heading", "", "", ""))
        self.assertEqual(tables[0].headers, ())
        self.assertEqual(tables[0].header_source, "")
        self.assertEqual(tables[0].merged_cells, ((3, 0, 1, 2),))
        self.assertLess(text.index("Worksheet: Sales"), text.index("Worksheet: Internal"))
        self.assertIn("Worksheet: Internal (hidden worksheet; indexed)", text)
        self.assertIn("Hidden sheet value", text)
        self.assertIn("spreadsheet.hidden_sheet_included", {item.code for item in result.warnings})
        self.assertIn("spreadsheet.external_relationship_ignored", {item.code for item in result.warnings})

    def test_xlsx_excel_1900_leap_day_compatibility_is_explicit(self):
        self.assertEqual(spreadsheets._format_excel_date("60", False), "1900-02-29")
        self.assertEqual(spreadsheets._format_excel_date("61", False), "1900-03-01")
        self.assertEqual(spreadsheets._format_excel_date("0", True), "1904-01-01")

    def test_xlsx_skips_external_relationships_and_rejects_traversal_targets(self):
        path = self.root / "unsafe-target.xlsx"
        write_xlsx(path, unsafe_target=True)
        with self.assertRaisesRegex(ValueError, "relationship escapes"):
            spreadsheets.extract_xlsx(path)

    def test_xlsx_rejects_dtd_and_entity_declarations(self):
        path = self.root / "entity.xlsx"
        malicious_workbook = (
            f'<!DOCTYPE workbook [<!ENTITY secret "expanded">]>'
            f'<workbook xmlns="{MAIN_NS}"><sheets/></workbook>'
        )
        relationships = (
            f'<Relationships xmlns="{PKG_REL_NS}"/>'
        )
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("xl/workbook.xml", malicious_workbook)
            archive.writestr("xl/_rels/workbook.xml.rels", relationships)
        with self.assertRaisesRegex(ValueError, "DTD and entity"):
            spreadsheets.extract_xlsx(path)

    def test_xlsx_rejects_archive_member_path_traversal(self):
        path = self.root / "traversal.xlsx"
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("../outside.xml", "private data")
            archive.writestr("xl/workbook.xml", "<workbook/>")
        with self.assertRaisesRegex(ValueError, "unsafe member path"):
            spreadsheets.extract_xlsx(path)

    def test_xlsx_rejects_duplicate_archive_members(self):
        path = self.root / "duplicate.xlsx"
        write_xlsx(path, external_link=False)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            with zipfile.ZipFile(path, "a") as archive:
                archive.writestr("xl/workbook.xml", "<workbook/>")
        with self.assertRaisesRegex(ValueError, "duplicate member"):
            spreadsheets.extract_xlsx(path)

    def test_xlsx_rejects_compression_ratio_above_the_limit(self):
        class FakeMember:
            filename = "xl/workbook.xml"
            file_size = 2_000_000
            compress_size = 1_000
            flag_bits = 0

        class FakeArchive:
            def infolist(self):
                return [FakeMember()]

        with self.assertRaisesRegex(ValueError, "compression ratio"):
            spreadsheets._validate_archive(FakeArchive(), "XLSX")

    def test_xlsx_rejects_invalid_zip_file(self):
        path = self.root / "not-a-workbook.xlsx"
        path.write_text("not a zip", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "valid ZIP"):
            spreadsheets.extract_xlsx(path)

    def test_ods_repeats_rows_and_cells_and_preserves_formula_date_merge(self):
        path = self.root / "monthly.ods"
        write_ods(path)

        result = spreadsheets.extract_ods(path)
        text = structured.serialize_extraction(result)
        monthly = find_table(result, "Worksheet 'Monthly'")
        self.assertEqual(monthly.rows[0], ("Product", "Quantity", "Double", "Date"))
        self.assertEqual(
            monthly.rows[1],
            ("Banana  fruit", "5", "=[.B2]*2 [cached value: 10]", "2026-12-31"),
        )
        self.assertEqual(monthly.rows[2], ("Merged ODS title", "", "Tail", ""))
        self.assertEqual(monthly.merged_cells, ((2, 0, 1, 2),))
        self.assertEqual(monthly.rows[3], ("Repeated row", "Repeated row", "", ""))
        self.assertEqual(monthly.rows[4], ("Repeated row", "Repeated row", "", ""))
        self.assertIn("Hidden ODS sheet", text)
        self.assertIn("spreadsheet.hidden_sheet_included", {item.code for item in result.warnings})

    def test_ods_rejects_unexpected_mimetype(self):
        path = self.root / "wrong-mime.ods"
        write_ods(path, mimetype="application/zip")
        with self.assertRaisesRegex(ValueError, "unexpected mimetype"):
            spreadsheets.extract_ods(path)

    def test_ods_rejects_dtd_and_entity_declarations(self):
        path = self.root / "entity.ods"
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("mimetype", ODS_MIMETYPE, compress_type=zipfile.ZIP_STORED)
            archive.writestr(
                "content.xml",
                f'<!DOCTYPE office:document-content [<!ENTITY secret "expanded">]><office:document-content xmlns:office="{OFFICE_NS}"><office:body>&secret;</office:body></office:document-content>',
            )
        with self.assertRaisesRegex(ValueError, "DTD and entity"):
            spreadsheets.extract_ods(path)

    def test_profile_fingerprint_changes_only_for_spreadsheet_formats(self):
        before_xlsx = kb.extraction_profile_fingerprint(".xlsx")
        before_ods = kb.extraction_profile_fingerprint(".ods")
        before_text = kb.extraction_profile_fingerprint(".txt")
        with patch.object(kb.spreadsheet_extraction, "PIPELINE_VERSION", 2):
            self.assertNotEqual(before_xlsx, kb.extraction_profile_fingerprint(".xlsx"))
            self.assertNotEqual(before_ods, kb.extraction_profile_fingerprint(".ods"))
            self.assertEqual(before_text, kb.extraction_profile_fingerprint(".txt"))
        self.assertIn(".xlsx", kb.SUPPORTED_EXTS)
        self.assertIn(".ods", kb.SUPPORTED_EXTS)
        self.assertNotIn(".xls", kb.SUPPORTED_EXTS)
        self.assertNotIn(".xlsm", kb.SUPPORTED_EXTS)

    def test_importer_dispatch_attaches_source_provenance_for_both_formats(self):
        xlsx = self.root / "inventory.xlsx"
        ods = self.root / "monthly.ods"
        write_xlsx(xlsx, external_link=False)
        write_ods(ods)

        xlsx_result = kb.extract_file_result(xlsx)
        ods_result = kb.extract_file_result(ods)
        xlsx_text = structured.serialize_extraction(xlsx_result)
        ods_text = structured.serialize_extraction(ods_result)

        self.assertEqual(len(xlsx_result.source_sha256), 64)
        self.assertEqual(len(ods_result.source_sha256), 64)
        self.assertIn("=SUM(B2:B2) [cached value: 12]", xlsx_text)
        self.assertIn("Worksheet: Sales", xlsx_text)
        self.assertIn("=[.B2]*2 [cached value: 10]", ods_text)
        self.assertIn("Worksheet: Monthly", ods_text)

    def test_uncompressed_archive_total_is_bounded(self):
        class FakeMember:
            compress_size = 100_000
            flag_bits = 0

            def __init__(self, name, size):
                self.filename = name
                self.file_size = size

        class FakeArchive:
            def infolist(self):
                return [
                    FakeMember("part0.xml", spreadsheets.ARCHIVE_MAX_MEMBER_BYTES),
                    FakeMember("part1.xml", spreadsheets.ARCHIVE_MAX_MEMBER_BYTES),
                    FakeMember("part2.xml", spreadsheets.ARCHIVE_MAX_MEMBER_BYTES),
                    FakeMember("part3.xml", spreadsheets.ARCHIVE_MAX_MEMBER_BYTES),
                    FakeMember("part4.xml", 1),
                ]

        with self.assertRaisesRegex(ValueError, "uncompressed size limit"):
            spreadsheets._validate_archive(FakeArchive(), "ODS")


if __name__ == "__main__":
    unittest.main()
