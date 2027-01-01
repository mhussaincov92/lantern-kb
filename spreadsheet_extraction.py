"""Safe, offline XLSX and ODS readers built only on Python's standard library.

The readers preserve workbook and worksheet order, positional cells, formulas,
cached formula values, dates, merged-cell relationships and hidden sheets.
They never evaluate formulas, follow external relationships, or extract ZIP
members to the filesystem.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import math
import posixpath
import re
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Iterable

import structured_extraction as structured


PIPELINE_ID = "lanternkb-stdlib-spreadsheet"
PIPELINE_VERSION = 1

ARCHIVE_MAX_MEMBERS = 10_000
ARCHIVE_MAX_TOTAL_BYTES = 128 * 1024 * 1024
ARCHIVE_MAX_MEMBER_BYTES = 32 * 1024 * 1024
ARCHIVE_MAX_COMPRESSION_RATIO = 1_000
MAX_SHEETS = 256
MAX_ROWS_PER_SHEET = 10_000
MAX_COLUMNS_PER_SHEET = 256
MAX_CELLS_PER_SHEET = 250_000
MAX_TABLE_BLOCKS_PER_SHEET = 5_000
MAX_SHARED_STRINGS = 500_000
MAX_WARNINGS = 100

_OFFICE_REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_TABLE_NS = "urn:oasis:names:tc:opendocument:xmlns:table:1.0"
_OFFICE_NS = "urn:oasis:names:tc:opendocument:xmlns:office:1.0"
_TEXT_NS = "urn:oasis:names:tc:opendocument:xmlns:text:1.0"

_CELL_REFERENCE = re.compile(r"^\$?([A-Za-z]{1,3})\$?([1-9][0-9]*)$")
_RANGE_REFERENCE = re.compile(
    r"^\$?([A-Za-z]{1,3})\$?([1-9][0-9]*):\$?([A-Za-z]{1,3})\$?([1-9][0-9]*)$"
)
_BUILTIN_DATE_FORMATS = frozenset((*range(14, 23), *range(45, 48), *range(50, 59)))


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _warning(
    warnings: list[structured.ExtractionWarning],
    code: str,
    message: str,
    location: str = "",
) -> None:
    if len(warnings) < MAX_WARNINGS and not any(
        item.code == code and item.location == location for item in warnings
    ):
        warnings.append(structured.ExtractionWarning(code, message, location=location))


def _validate_archive(archive: zipfile.ZipFile, kind: str) -> set[str]:
    """Preflight ZIP metadata before reading any member."""
    try:
        members = archive.infolist()
    except (OSError, zipfile.BadZipFile) as exc:
        raise ValueError(f"Invalid {kind} ZIP archive.") from exc
    if not members or len(members) > ARCHIVE_MAX_MEMBERS:
        raise ValueError(
            f"{kind} archive must contain 1 to {ARCHIVE_MAX_MEMBERS} members."
        )

    names: set[str] = set()
    total_size = 0
    for member in members:
        name = member.filename
        parts = name.replace("\\", "/").split("/")
        if (
            not name
            or name.startswith("/")
            or "\\" in name
            or any(part in {".", ".."} for part in parts)
        ):
            raise ValueError(f"{kind} archive contains an unsafe member path.")
        if name in names:
            raise ValueError(f"{kind} archive contains a duplicate member.")
        names.add(name)

        if member.flag_bits & 0x1:
            raise ValueError(f"Encrypted {kind} archive members are not supported.")
        if member.file_size < 0 or member.compress_size < 0:
            raise ValueError(f"{kind} archive contains invalid member sizes.")
        if member.file_size > ARCHIVE_MAX_MEMBER_BYTES:
            raise ValueError(f"{kind} archive member exceeds the size limit.")
        if member.file_size and not member.compress_size:
            raise ValueError(f"{kind} archive contains an invalid compressed member.")
        if (
            member.compress_size
            and member.file_size / member.compress_size > ARCHIVE_MAX_COMPRESSION_RATIO
        ):
            raise ValueError(f"{kind} archive contains a suspicious compression ratio.")
        total_size += member.file_size
        if total_size > ARCHIVE_MAX_TOTAL_BYTES:
            raise ValueError(f"{kind} archive exceeds the uncompressed size limit.")
    return names


def _read_member(
    archive: zipfile.ZipFile,
    names: set[str],
    member_name: str,
    kind: str,
) -> bytes:
    if member_name not in names:
        raise ValueError(f"{kind} archive is missing a required part.")
    info = archive.getinfo(member_name)
    if info.file_size > ARCHIVE_MAX_MEMBER_BYTES:
        raise ValueError(f"{kind} archive member exceeds the size limit.")
    with archive.open(info, "r") as stream:
        data = stream.read(ARCHIVE_MAX_MEMBER_BYTES + 1)
    if len(data) > ARCHIVE_MAX_MEMBER_BYTES:
        raise ValueError(f"{kind} archive member expanded beyond the size limit.")
    return data


def _parse_xml(data: bytes, kind: str, member: str) -> ET.Element:
    upper = data.upper()
    if b"<!DOCTYPE" in upper or b"<!ENTITY" in upper:
        raise ValueError(f"DTD and entity declarations are not allowed in {kind} XML.")
    try:
        return ET.fromstring(data)
    except ET.ParseError as exc:
        raise ValueError(f"Invalid XML in {kind} archive part {member}.") from exc


def _column_number(letters: str) -> int:
    result = 0
    for character in letters.upper():
        if not ("A" <= character <= "Z"):
            raise ValueError("Invalid spreadsheet column reference.")
        result = result * 26 + ord(character) - ord("A") + 1
    return result


def _cell_reference(value: str) -> tuple[int, int] | None:
    match = _CELL_REFERENCE.fullmatch(str(value or "").strip())
    if not match:
        return None
    try:
        return int(match.group(2)), _column_number(match.group(1))
    except ValueError:
        return None


def _range_reference(value: str) -> tuple[int, int, int, int] | None:
    match = _RANGE_REFERENCE.fullmatch(str(value or "").strip())
    if not match:
        return None
    try:
        first_row, first_column = int(match.group(2)), _column_number(match.group(1))
        last_row, last_column = int(match.group(4)), _column_number(match.group(3))
    except ValueError:
        return None
    if last_row < first_row or last_column < first_column:
        return None
    return first_row, first_column, last_row, last_column


def _safe_relationship_target(target: str) -> str:
    raw = str(target or "")
    if not raw or raw.startswith("/") or "\\" in raw or "://" in raw:
        raise ValueError("Workbook relationship contains an unsafe target.")
    resolved = posixpath.normpath(posixpath.join("xl", raw))
    if resolved in {".", "xl"} or not resolved.startswith("xl/"):
        raise ValueError("Workbook relationship escapes the XLSX package.")
    return resolved


def _xml_text(element: ET.Element) -> str:
    """Join rich-text runs in source order, excluding phonetic guide text."""
    pieces: list[str] = []

    def visit(node: ET.Element, phonetic: bool = False) -> None:
        local = _local_name(node.tag)
        phonetic = phonetic or local == "rPh"
        if local == "t" and not phonetic:
            pieces.append(node.text or "")
            return
        for child in node:
            visit(child, phonetic)

    visit(element)
    return "".join(pieces)


def _shared_strings(root: ET.Element, warnings: list[structured.ExtractionWarning]) -> list[str]:
    values: list[str] = []
    for item in root:
        if _local_name(item.tag) != "si":
            continue
        if len(values) >= MAX_SHARED_STRINGS:
            _warning(
                warnings,
                "spreadsheet.shared_string_limit",
                "The workbook contains more shared strings than the extraction limit; later strings were not read.",
            )
            break
        values.append(_xml_text(item))
    return values


def _is_date_format(value: str) -> bool:
    cleaned = re.sub(
        r'"[^"]*"|\\.|(?<!\\)\[[^\]]*\]|_.|\*.',
        "",
        str(value or ""),
    )
    return bool(re.search(r"[ymdhs]", cleaned, flags=re.IGNORECASE))


def _date_style_ids(root: ET.Element | None) -> set[int]:
    if root is None:
        return set()
    custom_formats: dict[int, str] = {}
    style_formats: list[int] = []
    for node in root.iter():
        local = _local_name(node.tag)
        if local == "numFmt":
            try:
                custom_formats[int(node.attrib.get("numFmtId", ""))] = node.attrib.get(
                    "formatCode", ""
                )
            except ValueError:
                continue
        elif local == "cellXfs":
            for style in node:
                try:
                    style_formats.append(int(style.attrib.get("numFmtId", "0")))
                except ValueError:
                    style_formats.append(0)
    return {
        style_index
        for style_index, format_id in enumerate(style_formats)
        if format_id in _BUILTIN_DATE_FORMATS
        or _is_date_format(custom_formats.get(format_id, ""))
    }


def _format_excel_date(value: str, date_1904: bool) -> str:
    try:
        serial = float(value)
        if not math.isfinite(serial) or abs(serial) > 2_958_466:
            return value
        if not date_1904 and 60 <= serial < 61:
            seconds = round((serial - 60) * 86400)
            hours, remainder = divmod(seconds, 3600)
            minutes, seconds = divmod(remainder, 60)
            return (
                f"1900-02-29 {hours:02d}:{minutes:02d}:{seconds:02d}"
                if seconds or hours or minutes
                else "1900-02-29"
            )
        if date_1904:
            origin = datetime(1904, 1, 1)
        else:
            origin = datetime(1899, 12, 31) if serial < 60 else datetime(1899, 12, 30)
        result = origin + timedelta(days=serial)
        if result.time() == datetime.min.time():
            return result.date().isoformat()
        return result.isoformat(sep=" ", timespec="seconds")
    except (OverflowError, TypeError, ValueError):
        return value


def _xlsx_cell_value(
    cell: ET.Element,
    shared: list[str],
    date_styles: set[int],
    date_1904: bool,
    warnings: list[structured.ExtractionWarning],
    location: str,
) -> str:
    cell_type = cell.attrib.get("t", "")
    value_node = next((child for child in cell if _local_name(child.tag) == "v"), None)
    raw_value = value_node.text if value_node is not None and value_node.text else ""
    value = raw_value

    if cell_type == "inlineStr":
        inline = next((child for child in cell if _local_name(child.tag) == "is"), None)
        value = _xml_text(inline) if inline is not None else ""
    elif cell_type == "s":
        try:
            value = shared[int(raw_value)]
        except (IndexError, ValueError):
            value = ""
            _warning(
                warnings,
                "spreadsheet.shared_string_reference_invalid",
                "A cell refers to a missing shared-string entry.",
                location,
            )
    elif cell_type == "b":
        value = "TRUE" if raw_value == "1" else "FALSE" if raw_value == "0" else raw_value
    elif cell_type == "e":
        value = raw_value or "#ERROR!"
    elif cell_type in {"", "n"}:
        try:
            style_index = int(cell.attrib.get("s", "0"))
        except ValueError:
            style_index = 0
        if style_index in date_styles:
            value = _format_excel_date(raw_value, date_1904)
    elif cell_type == "d":
        value = raw_value

    formula_node = next((child for child in cell if _local_name(child.tag) == "f"), None)
    if formula_node is not None:
        formula = (formula_node.text or "").strip()
        formula_text = "=" + formula if formula else "=[shared formula]"
        return f"{formula_text} [cached value: {value}]" if value else formula_text
    return value


def _emit_sheet_blocks(
    sheet_name: str,
    records: list[tuple[int, tuple[str, ...]]],
    merged_ranges: Iterable[tuple[int, int, int, int]],
    *,
    hidden: bool,
    warnings: list[structured.ExtractionWarning],
) -> list[structured.TextBlock | structured.TableBlock]:
    """Emit a sheet heading followed by position-preserving row groups."""
    section = ("Workbook", sheet_name)
    label = f"Worksheet: {sheet_name}{' (hidden worksheet; indexed)' if hidden else ''}"
    result: list[structured.TextBlock | structured.TableBlock] = [
        structured.TextBlock(
            label,
            kind="heading",
            location=f"Worksheet {sheet_name!r}",
            section_path=section,
        )
    ]
    if hidden:
        _warning(
            warnings,
            "spreadsheet.hidden_sheet_included",
            "A hidden worksheet was included in the index.",
            f"Worksheet {sheet_name}",
        )
    if not records:
        result.append(
            structured.TextBlock(
                "This worksheet contains no stored cell rows.",
                kind="metadata",
                location=f"Worksheet {sheet_name!r}",
                section_path=section,
            )
        )
        return result

    groups: list[list[tuple[int, tuple[str, ...]]]] = []
    for record in records:
        if not groups or record[0] != groups[-1][-1][0] + 1:
            groups.append([record])
        else:
            groups[-1].append(record)
        if len(groups) > MAX_TABLE_BLOCKS_PER_SHEET:
            _warning(
                warnings,
                "spreadsheet.table_block_limit",
                "The worksheet contains more separate row groups than the extraction limit; later groups were omitted.",
                f"Worksheet {sheet_name}",
            )
            groups = groups[:MAX_TABLE_BLOCKS_PER_SHEET]
            break

    merges = tuple(merged_ranges)
    for group in groups:
        first_row, last_row = group[0][0], group[-1][0]
        contained_merges = [
            merge for merge in merges
            if first_row <= merge[0] <= merge[2] <= last_row
        ]
        width = max(
            max((len(row) for _, row in group), default=0),
            max((merge[3] for merge in contained_merges), default=0),
        )
        if width <= 0:
            continue
        rows = tuple(tuple(row) + ("",) * (width - len(row)) for _, row in group)
        relative_merges = tuple(
            (
                merge[0] - first_row,
                merge[1] - 1,
                merge[2] - merge[0] + 1,
                merge[3] - merge[1] + 1,
            )
            for merge in contained_merges
            if merge[1] >= 1 and merge[3] <= width
        )
        result.append(
            structured.TableBlock(
                rows=rows,
                caption=f"Worksheet: {sheet_name}",
                location=f"Worksheet {sheet_name!r}, source rows {first_row}-{last_row}",
                section_path=section,
                merged_cells=relative_merges,
            )
        )
    return result


def extract_xlsx(path: Path) -> structured.ExtractionResult:
    """Extract XLSX sheets in workbook order; formulas are never evaluated."""
    warnings: list[structured.ExtractionWarning] = []
    blocks: list[structured.TextBlock | structured.TableBlock] = []
    try:
        archive_context = zipfile.ZipFile(path, "r")
    except (OSError, zipfile.BadZipFile) as exc:
        raise ValueError("The XLSX file is not a valid ZIP-based workbook.") from exc

    with archive_context as archive:
        names = _validate_archive(archive, "XLSX")
        workbook_name = "xl/workbook.xml"
        relationships_name = "xl/_rels/workbook.xml.rels"
        workbook = _parse_xml(
            _read_member(archive, names, workbook_name, "XLSX"), "XLSX", workbook_name
        )
        relationships = _parse_xml(
            _read_member(archive, names, relationships_name, "XLSX"),
            "XLSX",
            relationships_name,
        )

        relationship_targets: dict[str, tuple[str, bool, str]] = {}
        for relationship in relationships:
            if _local_name(relationship.tag) != "Relationship":
                continue
            relation_id = relationship.attrib.get("Id", "")
            if not relation_id:
                continue
            external = relationship.attrib.get("TargetMode", "").casefold() == "external"
            relation_type = relationship.attrib.get("Type", "").rsplit("/", 1)[-1]
            if external:
                relationship_targets[relation_id] = ("", True, relation_type)
                _warning(
                    warnings,
                    "spreadsheet.external_relationship_ignored",
                    "An external workbook relationship was ignored; no network or external file was accessed.",
                )
                continue
            target = _safe_relationship_target(relationship.attrib.get("Target", ""))
            relationship_targets[relation_id] = (target, False, relation_type)

        shared: list[str] = []
        if "xl/sharedStrings.xml" in names:
            shared_root = _parse_xml(
                _read_member(archive, names, "xl/sharedStrings.xml", "XLSX"),
                "XLSX",
                "xl/sharedStrings.xml",
            )
            shared = _shared_strings(shared_root, warnings)

        style_root = None
        if "xl/styles.xml" in names:
            style_root = _parse_xml(
                _read_member(archive, names, "xl/styles.xml", "XLSX"),
                "XLSX",
                "xl/styles.xml",
            )
        date_styles = _date_style_ids(style_root)
        workbook_properties = next(
            (node for node in workbook.iter() if _local_name(node.tag) == "workbookPr"),
            None,
        )
        date_1904 = bool(
            workbook_properties is not None
            and workbook_properties.attrib.get("date1904", "").casefold() in {"1", "true"}
        )

        sheets_parent = next(
            (node for node in workbook.iter() if _local_name(node.tag) == "sheets"),
            None,
        )
        sheets = (
            [node for node in sheets_parent if _local_name(node.tag) == "sheet"]
            if sheets_parent is not None else []
        )
        if len(sheets) > MAX_SHEETS:
            _warning(
                warnings,
                "spreadsheet.sheet_limit",
                "The workbook has more worksheets than the extraction limit; later worksheets were omitted.",
            )
            sheets = sheets[:MAX_SHEETS]

        for sheet in sheets:
            name = (sheet.attrib.get("name") or "Unnamed worksheet").strip()
            relation_id = sheet.attrib.get(f"{{{_OFFICE_REL_NS}}}id", "")
            target_info = relationship_targets.get(relation_id)
            hidden = sheet.attrib.get("state", "visible").casefold() in {"hidden", "veryhidden"}
            if target_info is None or target_info[1] or target_info[2] != "worksheet":
                _warning(
                    warnings,
                    "spreadsheet.worksheet_relationship_missing",
                    "A worksheet relationship was unavailable; that worksheet was skipped.",
                    f"Worksheet {name}",
                )
                continue
            member_name = target_info[0]
            if member_name not in names:
                _warning(
                    warnings,
                    "spreadsheet.worksheet_part_missing",
                    "A worksheet XML part was missing; that worksheet was skipped.",
                    f"Worksheet {name}",
                )
                continue

            worksheet = _parse_xml(
                _read_member(archive, names, member_name, "XLSX"),
                "XLSX",
                member_name,
            )
            sheet_data = next(
                (node for node in worksheet.iter() if _local_name(node.tag) == "sheetData"),
                None,
            )
            records: list[tuple[int, tuple[str, ...]]] = []
            merged_ranges: list[tuple[int, int, int, int]] = []
            stored_cells = 0
            expanded_cells = 0
            widest_row = 0
            previous_row = 0
            if sheet_data is not None:
                for row_element in sheet_data:
                    if _local_name(row_element.tag) != "row":
                        continue
                    try:
                        row_number = int(row_element.attrib.get("r", previous_row + 1))
                    except ValueError:
                        row_number = previous_row + 1
                        _warning(
                            warnings,
                            "spreadsheet.row_reference_invalid",
                            "A worksheet row had an invalid source row number; sequential order was used.",
                            f"Worksheet {name}",
                        )
                    if row_number <= previous_row:
                        _warning(
                            warnings,
                            "spreadsheet.row_order_invalid",
                            "A worksheet contained duplicate or out-of-order row numbers; the affected row was skipped.",
                            f"Worksheet {name}",
                        )
                        continue
                    if row_number > MAX_ROWS_PER_SHEET:
                        _warning(
                            warnings,
                            "spreadsheet.row_limit",
                            "The worksheet exceeds the maximum source row number; later rows were omitted.",
                            f"Worksheet {name}",
                        )
                        break

                    columns: dict[int, str] = {}
                    next_column = 1
                    for cell in row_element:
                        if _local_name(cell.tag) != "c":
                            continue
                        reference = _cell_reference(cell.attrib.get("r", ""))
                        if reference is None:
                            column_number = next_column
                            _warning(
                                warnings,
                                "spreadsheet.cell_reference_missing",
                                "A worksheet cell had no valid coordinate; sequential column order was used.",
                                f"Worksheet {name}, row {row_number}",
                            )
                        else:
                            cell_row, column_number = reference
                            if cell_row != row_number:
                                _warning(
                                    warnings,
                                    "spreadsheet.cell_row_mismatch",
                                    "A cell coordinate did not match its containing row; the containing row number was retained.",
                                    f"Worksheet {name}, row {row_number}",
                                )
                        next_column = column_number + 1
                        if column_number > MAX_COLUMNS_PER_SHEET:
                            _warning(
                                warnings,
                                "spreadsheet.column_limit",
                                "The worksheet exceeds the maximum supported column; later columns were omitted.",
                                f"Worksheet {name}, row {row_number}",
                            )
                            continue
                        stored_cells += 1
                        if stored_cells > MAX_CELLS_PER_SHEET:
                            _warning(
                                warnings,
                                "spreadsheet.cell_limit",
                                "The worksheet exceeds the maximum extracted cell count; later rows were omitted.",
                                f"Worksheet {name}",
                            )
                            break
                        columns[column_number] = _xlsx_cell_value(
                            cell,
                            shared,
                            date_styles,
                            date_1904,
                            warnings,
                            f"Worksheet {name}, cell {cell.attrib.get('r', '')}",
                        )
                    if stored_cells > MAX_CELLS_PER_SHEET:
                        break
                    width = max(columns, default=0)
                    candidate_width = max(widest_row, width)
                    candidate_expanded_cells = (len(records) + 1) * candidate_width
                    if candidate_expanded_cells > MAX_CELLS_PER_SHEET:
                        _warning(
                            warnings,
                            "spreadsheet.cell_limit",
                            "The worksheet exceeds the expanded table-size limit; later rows were omitted.",
                            f"Worksheet {name}",
                        )
                        break
                    widest_row = candidate_width
                    expanded_cells = candidate_expanded_cells
                    row = tuple(columns.get(column, "") for column in range(1, width + 1))
                    records.append((row_number, row or ("",)))
                    previous_row = row_number

            for merge_node in worksheet.iter():
                if _local_name(merge_node.tag) != "mergeCell":
                    continue
                merge = _range_reference(merge_node.attrib.get("ref", ""))
                if merge is None:
                    _warning(
                        warnings,
                        "spreadsheet.merge_reference_invalid",
                        "An invalid merged-cell range was ignored.",
                        f"Worksheet {name}",
                    )
                    continue
                if (
                    merge[2] <= MAX_ROWS_PER_SHEET
                    and merge[3] <= MAX_COLUMNS_PER_SHEET
                    and len(merged_ranges) < MAX_CELLS_PER_SHEET
                ):
                    merged_ranges.append(merge)
                else:
                    _warning(
                        warnings,
                        "spreadsheet.merge_limit",
                        "A merged-cell range exceeds the supported sheet bounds and was ignored.",
                        f"Worksheet {name}",
                    )

            blocks.extend(
                _emit_sheet_blocks(
                    name, records, merged_ranges, hidden=hidden, warnings=warnings
                )
            )

    return structured.ExtractionResult(tuple(blocks), warnings=tuple(warnings))


def _bounded_positive_integer(
    value: str | None,
    default: int,
    maximum: int,
) -> tuple[int, bool]:
    try:
        parsed = int(value or default)
    except (TypeError, ValueError):
        return default, True
    if parsed < 1:
        return default, True
    if parsed > maximum:
        return maximum, True
    return parsed, False


def _ods_cell_text(cell: ET.Element) -> str:
    """Read ODF paragraph text while preserving spaces, tabs and line breaks."""
    paragraphs: list[str] = []

    def visit(node: ET.Element, pieces: list[str]) -> None:
        local = _local_name(node.tag)
        if local == "s":
            try:
                count = max(1, min(1000, int(node.attrib.get(f"{{{_TEXT_NS}}}c", "1"))))
            except ValueError:
                count = 1
            pieces.append(" " * count)
            return
        if local == "tab":
            pieces.append("\t")
            return
        if local == "line-break":
            pieces.append("\n")
            return
        if node.text:
            pieces.append(node.text)
        for child in node:
            visit(child, pieces)
            if child.tail:
                pieces.append(child.tail)

    for paragraph in cell.iter():
        if _local_name(paragraph.tag) == "p":
            pieces: list[str] = []
            visit(paragraph, pieces)
            paragraphs.append("".join(pieces))
    return "\n".join(paragraphs)


def _ods_cell_value(cell: ET.Element) -> str:
    value_type = cell.attrib.get(f"{{{_OFFICE_NS}}}value-type", "")
    if value_type in {"float", "currency", "percentage"}:
        value = cell.attrib.get(f"{{{_OFFICE_NS}}}value", "")
    elif value_type == "date":
        value = cell.attrib.get(f"{{{_OFFICE_NS}}}date-value", "")
    elif value_type == "time":
        value = cell.attrib.get(f"{{{_OFFICE_NS}}}time-value", "")
    elif value_type == "boolean":
        raw = cell.attrib.get(f"{{{_OFFICE_NS}}}boolean-value", "")
        value = "TRUE" if raw == "true" else "FALSE" if raw == "false" else raw
    elif value_type == "string":
        value = cell.attrib.get(f"{{{_OFFICE_NS}}}string-value", "")
        if not value:
            value = _ods_cell_text(cell)
    elif value_type == "void":
        value = ""
    else:
        value = _ods_cell_text(cell)

    formula = cell.attrib.get(f"{{{_TABLE_NS}}}formula", "").strip()
    if formula:
        formula_text = "=" + formula[4:] if formula.startswith("of:=") else formula
        return f"{formula_text} [cached value: {value}]" if value else formula_text
    return value


def _ods_rows(sheet: ET.Element) -> Iterable[ET.Element]:
    """Walk row containers in order without entering nested tables."""
    row_containers = {"table-header-rows", "table-rows", "table-row-group"}

    def visit(parent: ET.Element):
        for child in parent:
            local = _local_name(child.tag)
            if local == "table":
                continue
            if local == "table-row":
                yield child
            elif local in row_containers:
                yield from visit(child)

    yield from visit(sheet)


def extract_ods(path: Path) -> structured.ExtractionResult:
    """Extract ODS sheets, repeated cells, formulas and cached values."""
    warnings: list[structured.ExtractionWarning] = []
    blocks: list[structured.TextBlock | structured.TableBlock] = []
    try:
        archive_context = zipfile.ZipFile(path, "r")
    except (OSError, zipfile.BadZipFile) as exc:
        raise ValueError("The ODS file is not a valid ZIP-based spreadsheet.") from exc

    with archive_context as archive:
        names = _validate_archive(archive, "ODS")
        if "mimetype" not in names:
            raise ValueError("The ODS archive is missing its mimetype part.")
        mimetype = _read_member(archive, names, "mimetype", "ODS").decode(
            "ascii", errors="replace"
        ).strip()
        if mimetype != "application/vnd.oasis.opendocument.spreadsheet":
            raise ValueError("The ODS archive has an unexpected mimetype.")
        content_name = "content.xml"
        content = _parse_xml(
            _read_member(archive, names, content_name, "ODS"),
            "ODS",
            content_name,
        )
        spreadsheet = next(
            (node for node in content.iter() if _local_name(node.tag) == "spreadsheet"),
            None,
        )
        if spreadsheet is None:
            raise ValueError("ODS content.xml does not contain a spreadsheet.")

        sheets = [node for node in spreadsheet if _local_name(node.tag) == "table"]
        if len(sheets) > MAX_SHEETS:
            _warning(
                warnings,
                "spreadsheet.sheet_limit",
                "The workbook has more worksheets than the extraction limit; later worksheets were omitted.",
            )
            sheets = sheets[:MAX_SHEETS]

        for sheet in sheets:
            name = (
                sheet.attrib.get(f"{{{_TABLE_NS}}}name") or "Unnamed worksheet"
            ).strip()
            hidden = sheet.attrib.get(f"{{{_TABLE_NS}}}display", "true").casefold() == "false"
            records: list[tuple[int, tuple[str, ...]]] = []
            merged_ranges: list[tuple[int, int, int, int]] = []
            row_number = 1
            stored_cells = 0
            stopped = False

            for row_element in _ods_rows(sheet):
                repeat_rows, row_repeat_clamped = _bounded_positive_integer(
                    row_element.attrib.get(f"{{{_TABLE_NS}}}number-rows-repeated"),
                    1,
                    MAX_ROWS_PER_SHEET,
                )
                if row_repeat_clamped:
                    _warning(
                        warnings,
                        "spreadsheet.row_repeat_limit",
                        "A repeated ODS row was bounded by the row safety limit.",
                        f"Worksheet {name}, row {row_number}",
                    )
                available_rows = MAX_ROWS_PER_SHEET - row_number + 1
                if available_rows <= 0:
                    _warning(
                        warnings,
                        "spreadsheet.row_limit",
                        "The worksheet exceeds the maximum row count; later rows were omitted.",
                        f"Worksheet {name}",
                    )
                    break
                if repeat_rows > available_rows:
                    repeat_rows = available_rows
                    stopped = True
                    _warning(
                        warnings,
                        "spreadsheet.row_limit",
                        "The worksheet exceeds the maximum row count; later rows were omitted.",
                        f"Worksheet {name}",
                    )

                columns: list[str] = []
                for cell in row_element:
                    cell_kind = _local_name(cell.tag)
                    if cell_kind not in {"table-cell", "covered-table-cell"}:
                        continue
                    repeat_columns, column_repeat_clamped = _bounded_positive_integer(
                        cell.attrib.get(f"{{{_TABLE_NS}}}number-columns-repeated"),
                        1,
                        MAX_COLUMNS_PER_SHEET,
                    )
                    if column_repeat_clamped:
                        _warning(
                            warnings,
                            "spreadsheet.column_repeat_limit",
                            "A repeated ODS cell was bounded by the column safety limit.",
                            f"Worksheet {name}, row {row_number}",
                        )
                    available_columns = MAX_COLUMNS_PER_SHEET - len(columns)
                    if available_columns <= 0:
                        _warning(
                            warnings,
                            "spreadsheet.column_limit",
                            "The worksheet exceeds the maximum supported column; later columns were omitted.",
                            f"Worksheet {name}, row {row_number}",
                        )
                        break
                    if repeat_columns > available_columns:
                        repeat_columns = available_columns
                        _warning(
                            warnings,
                            "spreadsheet.column_limit",
                            "The worksheet exceeds the maximum supported column; later columns were omitted.",
                            f"Worksheet {name}, row {row_number}",
                        )
                    start_column = len(columns) + 1
                    cell_value = "" if cell_kind == "covered-table-cell" else _ods_cell_value(cell)
                    needed_cells = repeat_columns * repeat_rows
                    if stored_cells + needed_cells > MAX_CELLS_PER_SHEET:
                        allowed = max(
                            0,
                            (MAX_CELLS_PER_SHEET - stored_cells) // max(1, repeat_rows),
                        )
                        repeat_columns = min(repeat_columns, allowed)
                        stopped = True
                        _warning(
                            warnings,
                            "spreadsheet.cell_limit",
                            "The worksheet exceeds the maximum extracted cell count; later cells and rows were omitted.",
                            f"Worksheet {name}",
                        )
                        if not repeat_columns:
                            break
                    columns.extend([cell_value] * repeat_columns)
                    stored_cells += repeat_columns * repeat_rows

                    try:
                        column_span = int(
                            cell.attrib.get(f"{{{_TABLE_NS}}}number-columns-spanned", "1")
                        )
                        row_span = int(
                            cell.attrib.get(f"{{{_TABLE_NS}}}number-rows-spanned", "1")
                        )
                    except ValueError:
                        column_span, row_span = 1, 1
                    if (
                        column_span > 1 or row_span > 1
                    ) and len(merged_ranges) < MAX_CELLS_PER_SHEET:
                        merged_ranges.append((
                            row_number,
                            start_column,
                            min(MAX_ROWS_PER_SHEET, row_number + max(1, row_span) - 1),
                            min(MAX_COLUMNS_PER_SHEET, start_column + max(1, column_span) - 1),
                        ))

                if columns:
                    record = tuple(columns)
                    if (len(records) + repeat_rows) * len(record) > MAX_CELLS_PER_SHEET:
                        repeat_rows = max(
                            0,
                            (MAX_CELLS_PER_SHEET // max(1, len(record))) - len(records),
                        )
                        stopped = True
                        _warning(
                            warnings,
                            "spreadsheet.cell_limit",
                            "The worksheet exceeds the expanded table-size limit; later rows were omitted.",
                            f"Worksheet {name}",
                        )
                    for offset in range(repeat_rows):
                        records.append((row_number + offset, record))
                    row_number += repeat_rows
                else:
                    row_number += repeat_rows
                if stopped:
                    break

            blocks.extend(
                _emit_sheet_blocks(
                    name, records, merged_ranges, hidden=hidden, warnings=warnings
                )
            )

    return structured.ExtractionResult(tuple(blocks), warnings=tuple(warnings))


def extract_spreadsheet(path: Path) -> structured.ExtractionResult:
    """Dispatch supported spreadsheet formats by their extension."""
    extension = Path(path).suffix.casefold()
    if extension == ".xlsx":
        return extract_xlsx(Path(path))
    if extension == ".ods":
        return extract_ods(Path(path))
    raise ValueError(f"Unsupported spreadsheet extension: {extension or '(none)'}")
