"""Structured, source-faithful extraction for LanternKB.

All parsers produce ordered blocks. Tables preserve cell positions and only
claim headers when the source format explicitly identifies them (or the user
explicitly configures CSV's first row as a header). The deterministic serializer
keeps the existing single-text-column/offset-based SQLite design unchanged.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import re
from dataclasses import asdict, dataclass, replace
from html.parser import HTMLParser
from pathlib import Path
from statistics import median
from typing import Callable, TypeAlias


EXTRACTION_BLOCK_SCHEMA_VERSION = 1
CANONICAL_TEXT_SERIALIZER_VERSION = 3


def _normalise_section_path(value: tuple[str, ...] | list[str] | str) -> tuple[str, ...]:
    """Return a clean, immutable section path without splitting a single title."""
    if isinstance(value, str):
        values = (value,)
    else:
        values = tuple(value or ())
    return tuple(str(item).strip() for item in values if str(item).strip())


def _validate_page_number(value: int | None) -> None:
    if value is not None and (
        isinstance(value, bool) or not isinstance(value, int) or value < 1
    ):
        raise ValueError("Page numbers must be positive, one-based integers.")


@dataclass(frozen=True)
class TextBlock:
    """Text in source reading order with common source-location metadata."""

    text: str
    kind: str = "paragraph"
    location: str = ""
    page_number: int | None = None
    section_path: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _validate_page_number(self.page_number)
        object.__setattr__(self, "section_path", _normalise_section_path(self.section_path))


@dataclass(frozen=True)
class TableBlock:
    """A table retaining row/column positions and only source-confirmed headers."""

    rows: tuple[tuple[str, ...], ...]
    headers: tuple[str, ...] = ()
    caption: str = ""
    header_source: str = ""
    location: str = ""
    header_rows: tuple[tuple[str, ...], ...] = ()
    merged_cells: tuple[tuple[int, int, int, int], ...] = ()
    alignments: tuple[str, ...] = ()
    page_number: int | None = None
    section_path: tuple[str, ...] = ()
    # PDF-only continuation provenance. Row page numbers align one-to-one with
    # data rows; transient layout geometry is cleared before the result returns.
    source_pages: tuple[int, ...] = ()
    row_page_numbers: tuple[int, ...] = ()
    layout_bbox: tuple[float, float, float, float] | None = None
    layout_page_size: tuple[float, float] | None = None

    def __post_init__(self) -> None:
        _validate_page_number(self.page_number)
        rows = tuple(tuple("" if cell is None else str(cell) for cell in row) for row in self.rows)
        object.__setattr__(self, "rows", rows)
        object.__setattr__(self, "headers", tuple("" if cell is None else str(cell) for cell in self.headers))
        object.__setattr__(
            self, "header_rows",
            tuple(tuple("" if cell is None else str(cell) for cell in row) for row in self.header_rows),
        )
        object.__setattr__(self, "section_path", _normalise_section_path(self.section_path))

        source_pages = tuple(self.source_pages)
        for page in source_pages:
            _validate_page_number(page)
        if source_pages and tuple(sorted(set(source_pages))) != source_pages:
            raise ValueError("Table source pages must be unique and in ascending order.")
        if source_pages and self.page_number is not None and source_pages[0] != self.page_number:
            raise ValueError("Table page_number must identify its first source page.")

        row_page_numbers = tuple(self.row_page_numbers)
        for page in row_page_numbers:
            _validate_page_number(page)
        if row_page_numbers:
            if len(row_page_numbers) != len(rows):
                raise ValueError("Table row_page_numbers must map one page to each data row.")
            if not source_pages or any(page not in source_pages for page in row_page_numbers):
                raise ValueError("Table row page numbers must belong to its source_pages.")
            if tuple(sorted(row_page_numbers)) != row_page_numbers:
                raise ValueError("Table row page numbers must follow source reading order.")
        object.__setattr__(self, "source_pages", source_pages)
        object.__setattr__(self, "row_page_numbers", row_page_numbers)

        if (self.layout_bbox is None) != (self.layout_page_size is None):
            raise ValueError("PDF table layout_bbox and layout_page_size must be supplied together.")
        if self.layout_bbox is not None:
            if self.page_number is None:
                raise ValueError("PDF table layout geometry requires a source page number.")
            bbox = tuple(float(value) for value in self.layout_bbox)
            size = tuple(float(value) for value in self.layout_page_size)
            if len(bbox) != 4 or len(size) != 2:
                raise ValueError("PDF table layout geometry has an invalid shape.")
            if not all(math.isfinite(value) for value in (*bbox, *size)):
                raise ValueError("PDF table layout geometry must be finite.")
            x0, top, x1, bottom = bbox
            width, height = size
            if x0 < 0 or top < 0 or x1 <= x0 or bottom <= top or width <= 0 or height <= 0:
                raise ValueError("PDF table layout geometry must have positive page-relative area.")
            if x1 > width + 2 or bottom > height + 2:
                raise ValueError("PDF table layout geometry extends beyond its page.")
            object.__setattr__(self, "layout_bbox", bbox)
            object.__setattr__(self, "layout_page_size", size)


@dataclass(frozen=True)
class ImageAsset:
    """Original image bytes identified by their SHA-256 content hash."""

    asset_id: str
    media_type: str
    data: bytes


@dataclass(frozen=True)
class ImageBlock:
    """One image occurrence in source reading order, separate from its asset."""

    alt_text: str = ""
    caption: str = ""
    ocr_text: str = ""
    asset_id: str = ""
    media_type: str = ""
    location: str = ""
    ocr_engine: str = ""
    ocr_confidence: float | None = None
    source_member: str = ""
    section: str = ""
    context_text: str = ""
    page_number: int | None = None
    section_path: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _validate_page_number(self.page_number)
        section_path = _normalise_section_path(self.section_path)
        if not section_path and self.section.strip():
            section_path = (self.section.strip(),)
        if section_path and not self.section:
            object.__setattr__(self, "section", section_path[-1])
        object.__setattr__(self, "section_path", section_path)


ExtractionBlock: TypeAlias = TextBlock | TableBlock | ImageBlock


@dataclass(frozen=True)
class ExtractionWarning:
    """A stable diagnostic code paired with a human-readable message."""

    code: str
    message: str
    severity: str = "warning"
    location: str = ""

    def __post_init__(self) -> None:
        code = str(self.code).strip().lower()
        message = str(self.message).strip()
        severity = str(self.severity).strip().lower()
        if not code or not message:
            raise ValueError("Extraction warnings require a stable code and message.")
        if severity not in {"warning", "error"}:
            raise ValueError("Extraction warning severity must be 'warning' or 'error'.")
        object.__setattr__(self, "code", code)
        object.__setattr__(self, "message", message)
        object.__setattr__(self, "severity", severity)
        object.__setattr__(self, "location", str(self.location or "").strip())

    def __str__(self) -> str:
        return self.message


@dataclass(frozen=True)
class PageSpan:
    """Character offsets for one source page inside canonical extracted text."""

    page_number: int
    start_offset: int
    end_offset: int
    location: str = ""

    def __post_init__(self) -> None:
        _validate_page_number(self.page_number)
        if self.start_offset < 0 or self.end_offset < self.start_offset:
            raise ValueError("Page spans require non-negative, ordered character offsets.")


@dataclass(frozen=True)
class ExtractionResult:
    """Immutable output ordered exactly as it should be read.

    Warnings have stable codes. Assets are unique originals; image occurrences
    live in blocks. Page spans are in-memory provenance only.
    """

    blocks: tuple[ExtractionBlock, ...]
    warnings: tuple[ExtractionWarning, ...] = ()
    assets: tuple[ImageAsset, ...] = ()
    page_spans: tuple[PageSpan, ...] = ()
    source_identity: str = ""
    source_sha256: str = ""
    block_schema_version: int = EXTRACTION_BLOCK_SCHEMA_VERSION
    serializer_version: int = CANONICAL_TEXT_SERIALIZER_VERSION

    def __post_init__(self) -> None:
        blocks = tuple(self.blocks)
        if any(not isinstance(block, (TextBlock, TableBlock, ImageBlock)) for block in blocks):
            raise TypeError("ExtractionResult blocks must be TextBlock, TableBlock, or ImageBlock values.")
        normalized_warnings = tuple(
            warning if isinstance(warning, ExtractionWarning)
            else ExtractionWarning("extraction.general_warning", str(warning))
            for warning in self.warnings
        )
        unique_assets: dict[str, ImageAsset] = {}
        for asset in self.assets:
            if not isinstance(asset, ImageAsset):
                raise TypeError("ExtractionResult assets must be ImageAsset values.")
            unique_assets.setdefault(asset.asset_id, asset)
        page_spans = tuple(self.page_spans)
        if any(not isinstance(span, PageSpan) for span in page_spans):
            raise TypeError("ExtractionResult page_spans must contain PageSpan values.")
        if tuple(sorted(page_spans, key=lambda span: span.page_number)) != page_spans:
            raise ValueError("ExtractionResult page spans must be in source page order.")
        source_identity = str(self.source_identity or "").strip()
        source_sha256 = str(self.source_sha256 or "").strip().lower()
        if source_sha256 and re.fullmatch(r"[0-9a-f]{64}", source_sha256) is None:
            raise ValueError("ExtractionResult source_sha256 must be a 64-character SHA-256 hex digest.")
        for label, version in (
            ("block_schema_version", self.block_schema_version),
            ("serializer_version", self.serializer_version),
        ):
            if isinstance(version, bool) or not isinstance(version, int) or version < 1:
                raise ValueError(f"ExtractionResult {label} must be a positive integer.")
        object.__setattr__(self, "blocks", blocks)
        object.__setattr__(self, "warnings", normalized_warnings)
        object.__setattr__(self, "assets", tuple(unique_assets.values()))
        object.__setattr__(self, "page_spans", page_spans)
        object.__setattr__(self, "source_identity", source_identity)
        object.__setattr__(self, "source_sha256", source_sha256)


def attach_source_provenance(
    path: Path,
    result: ExtractionResult,
) -> ExtractionResult:
    """Attach in-memory source identity/hash and contract versions.

    The digest is computed incrementally to avoid loading a large source file
    into memory. This metadata is not persisted or used as a reprocessing
    fingerprint; durable extraction profiles are a separate roadmap priority.
    """
    source_path = Path(path)
    try:
        source_identity = source_path.resolve(strict=False).as_posix()
    except OSError:
        source_identity = source_path.as_posix()

    digest = hashlib.sha256()
    try:
        with source_path.open("rb") as source_file:
            for chunk in iter(lambda: source_file.read(1024 * 1024), b""):
                digest.update(chunk)
    except OSError as exc:
        warning = ExtractionWarning(
            "source.sha256_unavailable",
            f"Could not calculate the source SHA-256 digest ({type(exc).__name__}).",
            location=source_path.name or source_identity,
        )
        return replace(
            result,
            source_identity=source_identity,
            source_sha256="",
            block_schema_version=EXTRACTION_BLOCK_SCHEMA_VERSION,
            serializer_version=CANONICAL_TEXT_SERIALIZER_VERSION,
            warnings=(*result.warnings, warning),
        )

    return replace(
        result,
        source_identity=source_identity,
        source_sha256=digest.hexdigest(),
        block_schema_version=EXTRACTION_BLOCK_SCHEMA_VERSION,
        serializer_version=CANONICAL_TEXT_SERIALIZER_VERSION,
    )


@dataclass(frozen=True)
class SerializedImageOccurrence:
    """Character offsets for the serialized marker of one image occurrence."""

    block_index: int
    start_offset: int
    end_offset: int
    block: ImageBlock

@dataclass(frozen=True)
class SerializedBlockSpan:
    """Canonical-text offsets for one non-empty ordered extraction block."""

    block_index: int
    start_offset: int
    end_offset: int
    block: ExtractionBlock


def detect_image_media_type(data: bytes, media_type_hint: str = "") -> str:
    """Identify common raster/vector formats from bytes, not an untrusted filename."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data.startswith(b"BM"):
        return "image/bmp"
    if data.startswith((b"II*\x00", b"MM\x00*")):
        return "image/tiff"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    prefix = data[:2048].lstrip(b"\xef\xbb\xbf\x00\t\r\n ")
    if b"<svg" in prefix.lower():
        return "image/svg+xml"
    hint = str(media_type_hint or "").split(";", 1)[0].strip().lower()
    return hint if hint.startswith("image/") else ""


def make_image_asset(data: bytes, media_type_hint: str = "") -> ImageAsset:
    """Create a content-addressed asset while retaining the source image bytes."""
    raw = bytes(data)
    if not raw:
        raise ValueError("Image asset is empty.")
    media_type = detect_image_media_type(raw, media_type_hint)
    if not media_type:
        raise ValueError("Image bytes do not match a supported image format.")
    return ImageAsset(
        asset_id=hashlib.sha256(raw).hexdigest(),
        media_type=media_type,
        data=raw,
    )


def _quote(value: str) -> str:
    """JSON-quote one cell so delimiters and embedded newlines stay unambiguous."""
    return json.dumps(str(value), ensure_ascii=False)


def _table_header_rows(table: TableBlock) -> tuple[tuple[str, ...], ...]:
    """Return header rows only when the extractor records their source provenance."""
    if not str(table.header_source or "").strip():
        return ()
    if table.header_rows:
        return table.header_rows
    return (table.headers,) if table.headers else ()


def serialize_table_for_chunking(
    table: TableBlock,
    number: int,
) -> tuple[str, str, tuple[tuple[int, int], ...], str]:
    """Return the unchanged canonical table text and exact data-row spans.

    The returned prefix contains the table caption, source-confirmed headers
    (or the explicit headerless/column-position notice), and other pre-row
    metadata. The suffix contains merged-cell relationships and table location.
    Row offsets are relative to the returned full text and point only at the
    actual serialized row lines.
    """
    header_rows = _table_header_rows(table)
    all_rows = [*header_rows, *table.rows]
    if not all_rows:
        return "", "", (), ""

    column_count = max((len(row) for row in all_rows), default=0)
    if column_count == 0:
        return "", "", (), ""

    labels_by_column: list[str] = []
    for column in range(column_count):
        labels = []
        for header_row in header_rows:
            value = header_row[column].strip() if column < len(header_row) else ""
            if value and value not in labels:
                labels.append(value)
        labels_by_column.append(" / ".join(labels) if labels else f"Column {column + 1}")

    prefix_lines = [
        f"[TABLE {number}: {len(table.rows)} data rows x {column_count} columns]"
    ]
    if table.caption.strip():
        prefix_lines.append(f"Caption: {table.caption.strip()}")

    if header_rows:
        source = str(table.header_source).strip()
        prefix_lines.append(f"Headers (source-confirmed: {source}):")
        for index, header_row in enumerate(header_rows, start=1):
            cells = [
                _quote(header_row[column] if column < len(header_row) else "")
                for column in range(column_count)
            ]
            prefix_lines.append(f"Header row {index}: " + " | ".join(cells))
    else:
        prefix_lines.append(
            "No source-confirmed header row; cells are identified by column position."
        )

    prefix_lines.append('Empty cells are represented by "" and retain their column positions.')

    if table.alignments:
        alignment_names = [
            table.alignments[index] if index < len(table.alignments) else "unspecified"
            for index in range(column_count)
        ]
        prefix_lines.append(
            "Column alignment: "
            + " | ".join(
                f"Column {index + 1}={alignment}"
                for index, alignment in enumerate(alignment_names)
            )
        )

    row_lines: list[str] = []
    for row_number, row in enumerate(table.rows, start=1):
        cells = []
        for index, label in enumerate(labels_by_column):
            value = row[index] if index < len(row) else ""
            cells.append(f"{_quote(label)}={_quote(value)}")
        row_lines.append(f"Row {row_number}: " + " | ".join(cells))

    suffix_lines: list[str] = []
    if table.merged_cells:
        merge_descriptions = []
        for row, column, rowspan, colspan in table.merged_cells:
            merge_descriptions.append(
                f"row {row + 1}, column {column + 1}, "
                f"spans {rowspan} row(s) x {colspan} column(s)"
            )
        suffix_lines.append("Merged cells: " + "; ".join(merge_descriptions))

    if table.location:
        suffix_lines.append(f"Table location: {table.location}")

    line_separator = "\n"
    prefix_text = line_separator.join(prefix_lines)
    suffix_text = line_separator.join(suffix_lines)
    all_lines = [*prefix_lines, *row_lines, *suffix_lines]
    full_text = line_separator.join(all_lines)

    row_spans: list[tuple[int, int]] = []
    cursor = len(prefix_text) + (
        len(line_separator) if prefix_lines and row_lines else 0
    )
    for row_line in row_lines:
        row_spans.append((cursor, cursor + len(row_line)))
        cursor += len(row_line) + len(line_separator)

    return full_text, prefix_text, tuple(row_spans), suffix_text


def _decode_json_string_sequence(value: str) -> tuple[str, ...]:
    """Decode the pipe-separated JSON string cells used by canonical tables."""
    decoder = json.JSONDecoder()
    result: list[str] = []
    cursor = 0
    while cursor < len(value):
        item, end = decoder.raw_decode(value, cursor)
        if not isinstance(item, str):
            raise ValueError("Canonical table cells must be JSON strings.")
        result.append(item)
        if end == len(value):
            cursor = end
            break
        if not value.startswith(" | ", end):
            raise ValueError("Canonical table cell separator is invalid.")
        cursor = end + 3
    return tuple(result)


def _decode_json_cell_pairs(value: str) -> tuple[tuple[str, str], ...]:
    """Decode the label=value cell pairs used by canonical data-row lines."""
    decoder = json.JSONDecoder()
    result: list[tuple[str, str]] = []
    cursor = 0
    while cursor < len(value):
        label, label_end = decoder.raw_decode(value, cursor)
        if not isinstance(label, str) or label_end >= len(value) or value[label_end] != "=":
            raise ValueError("Canonical table row has an invalid column label.")
        cell, cell_end = decoder.raw_decode(value, label_end + 1)
        if not isinstance(cell, str):
            raise ValueError("Canonical table row cells must be JSON strings.")
        result.append((label, cell))
        if cell_end == len(value):
            cursor = cell_end
            break
        if not value.startswith(" | ", cell_end):
            raise ValueError("Canonical table row separator is invalid.")
        cursor = cell_end + 3
    return tuple(result)


def compact_table_metadata(table: TableBlock) -> dict[str, object]:
    """Return table metadata without copying cell text already stored canonically.

    The row and header values are recovered from the canonical table range.
    Only shape information and non-textual provenance remain in this payload.
    """
    canonical_header_rows = _table_header_rows(table)
    headers_use_serialized_row = bool(
        table.headers
        and canonical_header_rows
        and table.headers == canonical_header_rows[0]
    )
    header_rows_use_serialized = bool(
        table.header_rows
        and table.header_source.strip()
        and table.header_rows == canonical_header_rows
    )
    payload: dict[str, object] = {
        "type": "table",
        "storage_format": 2,
        "row_lengths": [len(row) for row in table.rows],
        "header_row_lengths": [len(row) for row in table.header_rows],
        "headers_use_serialized_row": headers_use_serialized_row,
        "header_rows_use_serialized": header_rows_use_serialized,
        "header_source": table.header_source,
        "merged_cells": [list(item) for item in table.merged_cells],
        "alignments": list(table.alignments),
        "source_pages": list(table.source_pages),
        "row_page_numbers": list(table.row_page_numbers),
        "layout_bbox": list(table.layout_bbox) if table.layout_bbox is not None else None,
        "layout_page_size": (
            list(table.layout_page_size) if table.layout_page_size is not None else None
        ),
    }
    if not headers_use_serialized_row and table.headers:
        payload["headers"] = list(table.headers)
    if not header_rows_use_serialized and table.header_rows:
        payload["header_rows"] = [list(row) for row in table.header_rows]
    # Captions are already in canonical text. Preserve an unusual original
    # leading/trailing whitespace form only when stripping would change it.
    if table.caption != table.caption.strip() or "\n" in table.caption or "\r" in table.caption:
        payload["caption_exact"] = table.caption
    return payload


def restore_compact_table(
    canonical_text: str,
    payload: dict[str, object],
    *,
    page_number: int | None = None,
    section_path: tuple[str, ...] = (),
    location: str = "",
) -> TableBlock:
    """Rebuild a compact table block from its canonical text range and metadata."""
    lines = canonical_text.split("\n")
    if not lines:
        raise ValueError("Canonical table range is empty.")
    marker_match = re.fullmatch(
        r"\[TABLE \d+: (\d+) data rows x (\d+) columns\]", lines[0]
    )
    if marker_match is None:
        raise ValueError("Canonical table marker is missing or malformed.")
    expected_rows = int(marker_match.group(1))
    expected_columns = int(marker_match.group(2))

    parsed_header_rows: list[tuple[str, ...]] = []
    parsed_rows: list[tuple[str, ...]] = []
    caption = ""
    for line in lines[1:]:
        if line.startswith("Caption: "):
            caption = line[len("Caption: "):]
        elif line.startswith("Header row "):
            _prefix, separator, cells = line.partition(": ")
            if not separator:
                raise ValueError("Canonical table header row is malformed.")
            parsed_header_rows.append(_decode_json_string_sequence(cells))
        elif line.startswith("Row "):
            _prefix, separator, cells = line.partition(": ")
            if not separator:
                raise ValueError("Canonical table data row is malformed.")
            parsed_rows.append(tuple(cell for _label, cell in _decode_json_cell_pairs(cells)))

    if len(parsed_rows) != expected_rows:
        raise ValueError("Canonical table data-row count does not match its marker.")
    if any(len(row) != expected_columns for row in parsed_rows):
        raise ValueError("Canonical table data-row width does not match its marker.")

    raw_row_lengths = payload.get("row_lengths")
    if not isinstance(raw_row_lengths, list) or len(raw_row_lengths) != expected_rows:
        raise ValueError("Compact table row-shape metadata is missing or invalid.")
    row_lengths = [int(value) for value in raw_row_lengths]
    if any(value < 0 or value > expected_columns for value in row_lengths):
        raise ValueError("Compact table row-shape metadata is out of range.")
    rows = tuple(
        tuple(row[:row_lengths[index]])
        for index, row in enumerate(parsed_rows)
    )

    if bool(payload.get("header_rows_use_serialized")):
        raw_header_lengths = payload.get("header_row_lengths")
        if (
            not isinstance(raw_header_lengths, list)
            or len(raw_header_lengths) != len(parsed_header_rows)
        ):
            raise ValueError("Compact table header-shape metadata is missing or invalid.")
        header_lengths = [int(value) for value in raw_header_lengths]
        header_rows = tuple(
            tuple(row[:header_lengths[index]])
            for index, row in enumerate(parsed_header_rows)
        )
    else:
        raw_header_rows = payload.get("header_rows", [])
        if not isinstance(raw_header_rows, list):
            raise ValueError("Compact table header rows are invalid.")
        header_rows = tuple(
            tuple(str(cell) for cell in row)
            for row in raw_header_rows
            if isinstance(row, list)
        )

    if bool(payload.get("headers_use_serialized_row")):
        if not parsed_header_rows:
            raise ValueError("Compact table expects a serialized header row.")
        headers = header_rows[0] if header_rows else parsed_header_rows[0]
    else:
        raw_headers = payload.get("headers", [])
        if not isinstance(raw_headers, list):
            raise ValueError("Compact table headers are invalid.")
        headers = tuple(str(cell) for cell in raw_headers)

    raw_merged_cells = payload.get("merged_cells", [])
    raw_alignments = payload.get("alignments", [])
    raw_source_pages = payload.get("source_pages", [])
    raw_row_pages = payload.get("row_page_numbers", [])
    if not all(isinstance(value, list) for value in (
        raw_merged_cells, raw_alignments, raw_source_pages, raw_row_pages
    )):
        raise ValueError("Compact table metadata arrays are invalid.")

    caption_exact = payload.get("caption_exact")
    if caption_exact is not None:
        if not isinstance(caption_exact, str):
            raise ValueError("Compact table caption metadata is invalid.")
        caption = caption_exact

    return TableBlock(
        rows=rows,
        headers=headers,
        caption=caption,
        header_source=str(payload.get("header_source", "")),
        location=location,
        header_rows=header_rows,
        merged_cells=tuple(tuple(int(value) for value in item) for item in raw_merged_cells),
        alignments=tuple(str(value) for value in raw_alignments),
        page_number=page_number,
        section_path=section_path,
        source_pages=tuple(int(value) for value in raw_source_pages),
        row_page_numbers=tuple(int(value) for value in raw_row_pages),
        layout_bbox=(
            tuple(float(value) for value in payload["layout_bbox"])
            if isinstance(payload.get("layout_bbox"), list)
            else None
        ),
        layout_page_size=(
            tuple(float(value) for value in payload["layout_page_size"])
            if isinstance(payload.get("layout_page_size"), list)
            else None
        ),
    )


def _serialize_table(table: TableBlock, number: int) -> str:
    """Serialize a table using the stable canonical text representation."""
    return serialize_table_for_chunking(table, number)[0]


def _render_image_block(block: ImageBlock, number: int) -> str:
    lines = [f"[IMAGE {number}]"]
    if block.alt_text.strip():
        lines.append(f"Alternative text: {block.alt_text.strip()}")
    if block.caption.strip():
        lines.append(f"Caption: {block.caption.strip()}")
    if block.section.strip():
        lines.append(f"Section: {block.section.strip()}")
    context_text = block.context_text.strip()
    if context_text and not block.location.startswith("PDF page "):
        lines.append(f"Nearby source text: {context_text}")
    # PDF page context remains in ImageBlock/source-block metadata and the
    # image_occurrences table. Native PDF text is already emitted separately
    # as text/table blocks, so serialising the complete page context here can
    # duplicate an entire page (including passages reflowed into table cells).
    if block.ocr_text.strip():
        lines.append(f"Recognised text (OCR): {block.ocr_text.strip()}")
    if block.asset_id:
        lines.append(f"Image asset SHA-256: {block.asset_id}")
    if block.media_type:
        lines.append(f"Media type: {block.media_type}")
    if block.source_member:
        lines.append(f"Source member: {block.source_member}")
    if block.location:
        lines.append(f"Image location: {block.location}")
    if block.ocr_engine:
        lines.append(f"OCR engine: {block.ocr_engine}")
    if block.ocr_confidence is not None:
        lines.append(f"OCR confidence: {block.ocr_confidence:.3f}")
    return "\n".join(lines)


_IMAGE_CANONICAL_TEXT_FIELDS = {
    "alt_text": "Alternative text: ",
    "caption": "Caption: ",
    "section": "Section: ",
    "context_text": "Nearby source text: ",
    "ocr_text": "Recognised text (OCR): ",
}


def _image_field_span(
    canonical_block: str,
    prefix: str,
    original_value: str,
) -> tuple[int, int] | None:
    """Find a field's exact trimmed value after its unambiguous image label."""
    value = str(original_value)
    trimmed = value.strip()
    if not trimmed:
        return None
    marker = "\n" + prefix
    marker_start = canonical_block.find(marker)
    if marker_start < 0:
        if not canonical_block.startswith(prefix):
            return None
        value_start = len(prefix)
    else:
        value_start = marker_start + len(marker)
    value_end = value_start + len(trimmed)
    if canonical_block[value_start:value_end] != trimmed:
        return None
    return value_start, value_end


def image_text_field_span(
    canonical_block: str,
    field: str,
    original_value: str,
    *,
    minimum_field_bytes: int = 128,
) -> tuple[tuple[int, int], str, str] | None:
    """Return a verified range for a labelled image-text field.

    The exact trimmed value must appear after the serializer's own label.
    Callers retain the original string inline whenever no range is proven.
    """
    if field not in _IMAGE_CANONICAL_TEXT_FIELDS:
        raise ValueError(f"Unsupported canonical image text field: {field}")
    if (
        isinstance(minimum_field_bytes, bool)
        or not isinstance(minimum_field_bytes, int)
        or minimum_field_bytes < 0
    ):
        raise ValueError("minimum_field_bytes must be a non-negative integer")
    value = str(original_value or "")
    if not value or len(value.encode("utf-8")) < minimum_field_bytes:
        return None
    span = _image_field_span(
        canonical_block, _IMAGE_CANONICAL_TEXT_FIELDS[field], value
    )
    if span is None:
        return None
    leading = value[:len(value) - len(value.lstrip())]
    trailing = value[len(value.rstrip()):]
    return span, leading, trailing


def compact_image_metadata(
    block: ImageBlock,
    canonical_block: str,
    *,
    minimum_field_bytes: int = 128,
) -> dict[str, object]:
    """Store long image text once, using offsets into the canonical image block.

    A field is compacted only when the serializer's labelled value can be
    matched byte-for-byte (as Python characters) inside the canonical block.
    PDF page context and any other unmatched values remain inline. This is a
    preservation-first optimisation: inability to prove a range never drops
    metadata.
    """
    if (
        isinstance(minimum_field_bytes, bool)
        or not isinstance(minimum_field_bytes, int)
        or minimum_field_bytes < 0
    ):
        raise ValueError("minimum_field_bytes must be a non-negative integer")

    payload: dict[str, object] = asdict(block)
    for field, prefix in _IMAGE_CANONICAL_TEXT_FIELDS.items():
        original_value = str(getattr(block, field) or "")
        if len(original_value.encode("utf-8")) < minimum_field_bytes:
            continue
        compacted_field = image_text_field_span(
            canonical_block,
            field,
            original_value,
            minimum_field_bytes=minimum_field_bytes,
        )
        if compacted_field is None:
            continue
        span, leading, trailing = compacted_field
        payload.pop(field, None)
        payload[f"{field}_range"] = [span[0], span[1]]
        if leading:
            payload[f"{field}_leading_whitespace"] = leading
        if trailing:
            payload[f"{field}_trailing_whitespace"] = trailing
    return payload


def restore_compact_image(
    canonical_block: str,
    payload: dict[str, object],
) -> ImageBlock:
    """Rehydrate compact image text fields from their validated canonical ranges."""
    restored = dict(payload)
    for field in _IMAGE_CANONICAL_TEXT_FIELDS:
        raw_span = restored.pop(f"{field}_range", None)
        leading = restored.pop(f"{field}_leading_whitespace", "")
        trailing = restored.pop(f"{field}_trailing_whitespace", "")
        if raw_span is None:
            continue
        if (
            not isinstance(raw_span, list)
            or len(raw_span) != 2
            or any(isinstance(value, bool) or not isinstance(value, int) for value in raw_span)
        ):
            raise ValueError(f"Compact image {field} range is malformed.")
        start, end = raw_span
        if start < 0 or end <= start or end > len(canonical_block):
            raise ValueError(f"Compact image {field} range is outside canonical text.")
        if not isinstance(leading, str) or not isinstance(trailing, str):
            raise ValueError(f"Compact image {field} whitespace metadata is malformed.")
        canonical_value = canonical_block[start:end]
        if _image_field_span(
            canonical_block,
            _IMAGE_CANONICAL_TEXT_FIELDS[field],
            canonical_value,
        ) != (start, end):
            raise ValueError(f"Compact image {field} range does not match its canonical label.")
        restored[field] = leading + canonical_value + trailing

    restored.pop("type", None)
    restored.pop("storage_format", None)
    return ImageBlock(**restored)


def serialize_extraction_with_block_spans(
    result: ExtractionResult,
    max_bytes: int | None = None,
) -> tuple[
    str,
    tuple[SerializedBlockSpan, ...],
    tuple[SerializedImageOccurrence, ...],
]:
    """Serialize ordered blocks and return canonical offsets for every block.

    The text and offset rules are shared with the legacy image-occurrence
    serializer, so stored spans always point into the exact canonical text
    used by the existing character-based chunker.
    """
    parts: list[str] = []
    block_spans: list[SerializedBlockSpan] = []
    occurrences: list[SerializedImageOccurrence] = []
    bytes_written = 0
    character_length = 0
    table_number = 0
    image_number = 0

    def append_block(value: str) -> tuple[int, int] | None:
        nonlocal bytes_written, character_length
        value = value.strip()
        if not value:
            return None
        separator = "\n\n" if parts else ""
        addition = separator + value
        addition_bytes = len(addition.encode("utf-8"))
        if max_bytes is not None and bytes_written + addition_bytes > max_bytes:
            raise ValueError(
                "Extracted text exceeds the configured per-document limit "
                f"of {max_bytes} UTF-8 bytes."
            )
        start_offset = character_length + len(separator)
        end_offset = start_offset + len(value)
        parts.append(addition)
        bytes_written += addition_bytes
        character_length += len(addition)
        return start_offset, end_offset

    for block_index, block in enumerate(result.blocks):
        value = ""
        if isinstance(block, TextBlock):
            value = block.text
        elif isinstance(block, TableBlock):
            table_number += 1
            value = _serialize_table(block, table_number)
        elif isinstance(block, ImageBlock):
            image_number += 1
            value = _render_image_block(block, image_number)

        span = append_block(value)
        if span is None:
            continue
        block_spans.append(
            SerializedBlockSpan(
                block_index=block_index,
                start_offset=span[0],
                end_offset=span[1],
                block=block,
            )
        )
        if isinstance(block, ImageBlock):
            occurrences.append(
                SerializedImageOccurrence(
                    block_index=block_index,
                    start_offset=span[0],
                    end_offset=span[1],
                    block=block,
                )
            )

    return "".join(parts).strip(), tuple(block_spans), tuple(occurrences)


def serialize_extraction_with_occurrences(
    result: ExtractionResult,
    max_bytes: int | None = None,
) -> tuple[str, tuple[SerializedImageOccurrence, ...]]:
    """Backward-compatible serializer that returns only image occurrence spans."""
    text, _block_spans, image_occurrences = serialize_extraction_with_block_spans(
        result, max_bytes=max_bytes
    )
    return text, image_occurrences

def serialize_extraction(
    result: ExtractionResult,
    max_bytes: int | None = None,
) -> str:
    """Serialize blocks deterministically, enforcing the UTF-8 limit incrementally."""
    return serialize_extraction_with_occurrences(result, max_bytes=max_bytes)[0]


def _docx_row_is_header(row) -> bool:
    """Return true only when DOCX explicitly marks this row as a table header."""
    properties = row._tr.trPr
    if properties is None:
        return False
    return any(child.tag.rsplit("}", 1)[-1] == "tblHeader" for child in properties)


def _docx_paragraph_images(
    paragraph,
    *,
    location_prefix: str,
    section: str,
    context_text: str,
    section_path: tuple[str, ...] = (),
) -> tuple[list[ImageBlock], dict[str, ImageAsset], list[ExtractionWarning]]:
    """Extract image relationship bytes and alt text from a DOCX paragraph."""
    from docx.oxml.ns import qn

    blocks: list[ImageBlock] = []
    assets: dict[str, ImageAsset] = {}
    warnings: list[ExtractionWarning] = []
    relationships = paragraph.part.related_parts

    for image_number, blip in enumerate(paragraph._p.iter(qn("a:blip")), start=1):
        relationship_id = blip.get(qn("r:embed")) or blip.get(qn("r:link"))
        image_location = f"{location_prefix}, image {image_number}"
        if not relationship_id:
            warnings.append(
                ExtractionWarning(
                    "docx.image_relationship_missing",
                    "An embedded image has no usable relationship identifier and was skipped.",
                    location=image_location,
                )
            )
            continue
        part = relationships.get(relationship_id)
        if part is None:
            warnings.append(
                ExtractionWarning(
                    "docx.image_part_missing",
                    "An embedded image relationship points to a missing document part.",
                    location=image_location,
                )
            )
            continue
        try:
            asset = make_image_asset(part.blob, getattr(part, "content_type", ""))
        except (ValueError, OSError) as exc:
            warnings.append(
                ExtractionWarning(
                    "docx.image_unreadable",
                    f"An embedded image could not be retained ({type(exc).__name__}).",
                    location=image_location,
                )
            )
            continue

        alt_text = ""
        drawing = blip
        while drawing is not None and drawing.tag.rsplit("}", 1)[-1] not in {"inline", "anchor"}:
            drawing = drawing.getparent()
        if drawing is not None:
            for properties in drawing.iter():
                if properties.tag.rsplit("}", 1)[-1] == "docPr":
                    alt_text = (
                        properties.get("descr", "").strip()
                        or properties.get("title", "").strip()
                    )
                    break

        part_name = str(getattr(part, "partname", ""))
        blocks.append(
            ImageBlock(
                alt_text=alt_text,
                asset_id=asset.asset_id,
                media_type=asset.media_type,
                location=f"{location_prefix}, image {image_number}",
                source_member=part_name,
                section=section,
                section_path=section_path,
                context_text=context_text,
            )
        )
        assets.setdefault(asset.asset_id, asset)

    return blocks, assets, warnings


def _docx_table_grid(table) -> tuple[
    tuple[tuple[str, ...], ...],
    tuple[tuple[int, int, int, int], ...],
    dict[int, tuple[int, int]],
]:
    """Return a positional DOCX grid without repeating merged-cell values.

    python-docx exposes the same underlying cell object for grid positions
    covered by a horizontal or vertical merge. The first position keeps the
    source text; covered positions remain empty and the merge geometry is
    reported separately.
    """
    rows: list[tuple[str, ...]] = []
    positions: dict[object, list[tuple[int, int]]] = {}
    first_positions: dict[object, tuple[int, int]] = {}

    for row_index, row in enumerate(table.rows):
        values: list[str] = []
        for column_index, cell in enumerate(row.cells):
            cell_key = cell._tc
            positions.setdefault(cell_key, []).append((row_index, column_index))
            if cell_key in first_positions:
                values.append("")
            else:
                first_positions[cell_key] = (row_index, column_index)
                values.append(cell.text.strip())
        rows.append(tuple(values))

    merged: list[tuple[int, int, int, int]] = []
    for coordinates in positions.values():
        if len(coordinates) < 2:
            continue
        min_row = min(row for row, _column in coordinates)
        max_row = max(row for row, _column in coordinates)
        min_column = min(column for _row, column in coordinates)
        max_column = max(column for _row, column in coordinates)
        expected = {
            (row, column)
            for row in range(min_row, max_row + 1)
            for column in range(min_column, max_column + 1)
        }
        if expected.issubset(set(coordinates)):
            merged.append(
                (min_row, min_column, max_row - min_row + 1, max_column - min_column + 1)
            )

    merged.sort()
    return tuple(rows), tuple(merged), first_positions


def extract_docx(path: Path) -> ExtractionResult:
    """Extract DOCX paragraphs, tables, and embedded pictures in body reading order."""
    from docx import Document
    from docx.oxml.ns import qn
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    document = Document(str(path))
    blocks: list[ExtractionBlock] = []
    assets: dict[str, ImageAsset] = {}
    paragraph_number = 0
    table_number = 0
    section_stack: list[tuple[int, str]] = []
    current_section_path: tuple[str, ...] = ()
    last_context = ""
    warnings: list[ExtractionWarning] = []

    def append_nested_tables(parent_table, parent_location: str) -> None:
        """Retain nested DOCX tables as located blocks and report ordering limits."""
        nonlocal table_number
        visited_cells: set[object] = set()
        for row_index, row in enumerate(parent_table.rows, start=1):
            for column_index, cell in enumerate(row.cells, start=1):
                cell_key = cell._tc
                if cell_key in visited_cells:
                    continue
                visited_cells.add(cell_key)

                for nested_index, nested_table in enumerate(cell.tables, start=1):
                    table_number += 1
                    nested_location = (
                        f"{parent_location}, row {row_index}, column {column_index}, "
                        f"nested table {nested_index}"
                    )
                    nested_rows, nested_merges, _nested_positions = _docx_table_grid(
                        nested_table
                    )
                    if nested_rows:
                        has_nested_header = _docx_row_is_header(nested_table.rows[0])
                        nested_headers = nested_rows[0] if has_nested_header else ()
                        nested_data_rows = (
                            nested_rows[1:] if has_nested_header else nested_rows
                        )
                        blocks.append(
                            TextBlock(
                                f"Nested table within {parent_location}, row "
                                f"{row_index}, column {column_index}",
                                kind="table_context",
                                location=nested_location,
                                section_path=current_section_path,
                            )
                        )
                        blocks.append(
                            TableBlock(
                                rows=nested_data_rows,
                                headers=nested_headers,
                                header_source=(
                                    "source-marked" if has_nested_header else ""
                                ),
                                location=nested_location,
                                merged_cells=nested_merges,
                                section_path=current_section_path,
                            )
                        )
                        warnings.append(
                            ExtractionWarning(
                                "docx.nested_table_order_approximated",
                                "Nested table cells are retained as a separate block at "
                                "their parent-cell location; exact interleaving with "
                                "surrounding paragraphs inside that cell is not represented.",
                                location=nested_location,
                            )
                        )

                    # Retain pictures inside nested table cells too. Merged grid
                    # positions can expose the same XML cell more than once.
                    nested_visited_cells: set[object] = set()
                    for nested_row_index, nested_row in enumerate(
                        nested_table.rows, start=1
                    ):
                        for nested_column_index, nested_cell in enumerate(
                            nested_row.cells, start=1
                        ):
                            nested_cell_key = nested_cell._tc
                            if nested_cell_key in nested_visited_cells:
                                continue
                            nested_visited_cells.add(nested_cell_key)
                            for nested_paragraph_index, nested_paragraph in enumerate(
                                nested_cell.paragraphs, start=1
                            ):
                                nested_images, nested_assets, nested_warnings = (
                                    _docx_paragraph_images(
                                        nested_paragraph,
                                        location_prefix=(
                                            f"{nested_location}, row {nested_row_index}, "
                                            f"column {nested_column_index}, "
                                            f"paragraph {nested_paragraph_index}"
                                        ),
                                        section=(
                                            current_section_path[-1]
                                            if current_section_path else ""
                                        ),
                                        section_path=current_section_path,
                                        context_text=nested_cell.text.strip(),
                                    )
                                )
                                blocks.extend(nested_images)
                                assets.update(nested_assets)
                                warnings.extend(nested_warnings)

                    append_nested_tables(nested_table, nested_location)

    for child in document.element.body.iterchildren():
        if child.tag == qn("w:p"):
            paragraph_number += 1
            paragraph = Paragraph(child, document)
            text = paragraph.text.strip()
            style_name = getattr(paragraph.style, "name", "") or ""
            heading_match = re.match(r"^heading\s+(\d+)", style_name.casefold())
            kind = "heading" if heading_match else "paragraph"

            if text and kind == "heading":
                level = int(heading_match.group(1))
                section_stack = [item for item in section_stack if item[0] < level]
                section_stack.append((level, text))
                current_section_path = tuple(title for _level, title in section_stack)

            if text:
                blocks.append(
                    TextBlock(
                        text=text,
                        kind=kind,
                        location=f"paragraph {paragraph_number}",
                        section_path=current_section_path,
                    )
                )
                if kind != "heading" and style_name.casefold() != "caption":
                    last_context = text

            images, paragraph_assets, paragraph_warnings = _docx_paragraph_images(
                paragraph,
                location_prefix=f"paragraph {paragraph_number}",
                section=current_section_path[-1] if current_section_path else "",
                context_text=last_context,
                section_path=current_section_path,
            )

            if style_name.casefold() == "caption" and text:
                for index in range(len(blocks) - 1, -1, -1):
                    if isinstance(blocks[index], ImageBlock) and not blocks[index].caption:
                        blocks[index] = replace(blocks[index], caption=text)
                        break

            blocks.extend(images)
            assets.update(paragraph_assets)
            warnings.extend(paragraph_warnings)
            if text and style_name.casefold() == "caption":
                last_context = text

        elif child.tag == qn("w:tbl"):
            table_number += 1
            table = Table(child, document)
            source_rows, merged_cells, first_cell_positions = _docx_table_grid(table)
            if source_rows:
                has_header = _docx_row_is_header(table.rows[0])
                headers = source_rows[0] if has_header else ()
                data_rows = source_rows[1:] if has_header else source_rows
                blocks.append(
                    TableBlock(
                        rows=tuple(data_rows),
                        headers=tuple(headers),
                        header_source="source-marked" if has_header else "",
                        location=f"table {table_number}",
                        merged_cells=merged_cells,
                        section_path=current_section_path,
                    )
                )

            # Pictures inside table cells keep their original cell coordinates.
            # A merged cell appears at several grid positions; visit its source
            # cell once so an image is not duplicated for every covered slot.
            seen_cells: set[object] = set()
            for row_index, row in enumerate(table.rows, start=1):
                for column_index, cell in enumerate(row.cells, start=1):
                    cell_key = cell._tc
                    if cell_key in seen_cells:
                        continue
                    seen_cells.add(cell_key)
                    first_row, first_column = first_cell_positions[cell_key]
                    row_label = first_row + 1
                    column_label = first_column + 1
                    for paragraph_index, paragraph in enumerate(cell.paragraphs, start=1):
                        images, paragraph_assets, paragraph_warnings = _docx_paragraph_images(
                            paragraph,
                            location_prefix=(
                                f"table {table_number}, row {row_label}, "
                                f"column {column_label}, paragraph {paragraph_index}"
                            ),
                            section=current_section_path[-1] if current_section_path else "",
                            context_text=cell.text.strip() or last_context,
                            section_path=current_section_path,
                        )
                        blocks.extend(images)
                        assets.update(paragraph_assets)
                        warnings.extend(paragraph_warnings)

            append_nested_tables(table, f"table {table_number}")

    # Headers and footers have their own package parts and relationships.
    seen_header_parts: set[str] = set()
    for section_index, section in enumerate(document.sections, start=1):
        for label in (
            "header", "first_page_header", "even_page_header",
            "footer", "first_page_footer", "even_page_footer",
        ):
            part_container = getattr(section, label, None)
            if part_container is None:
                continue
            part_name = str(getattr(part_container.part, "partname", ""))
            if part_name in seen_header_parts:
                continue
            seen_header_parts.add(part_name)
            for paragraph_index, paragraph in enumerate(part_container.paragraphs, start=1):
                images, paragraph_assets, paragraph_warnings = _docx_paragraph_images(
                    paragraph,
                    location_prefix=f"section {section_index} {label}, paragraph {paragraph_index}",
                    section="Document header/footer",
                    context_text=paragraph.text.strip(),
                    section_path=("Document header/footer",),
                )
                blocks.extend(images)
                assets.update(paragraph_assets)
                warnings.extend(paragraph_warnings)

    return ExtractionResult(
        tuple(blocks),
        tuple(warnings),
        tuple(assets.values()),
    )


def _positive_span(value: str | None, default: int = 1, maximum: int = 256) -> int:
    try:
        parsed = int(value or default)
    except (TypeError, ValueError):
        return default
    return parsed if 1 <= parsed <= maximum else default


def _expand_html_table_rows(source_rows: list[dict]) -> tuple[
    tuple[tuple[str, ...], ...],
    tuple[tuple[int, int, int, int], ...],
    tuple[int, ...],
]:
    """Expand rowspan/colspan into a rectangular positional cell grid.

    A merged cell's text appears once in its upper-left position. Occupied
    continuation positions are explicit empty strings, and span geometry is
    emitted separately so a consumer cannot mistake the placeholders as data.
    """
    active_spans: dict[int, int] = {}
    expanded_rows: list[list[str]] = []
    merged: list[tuple[int, int, int, int]] = []
    header_indices: list[int] = []

    for row_index, source_row in enumerate(source_rows):
        grid: dict[int, str] = {}
        next_active: dict[int, int] = {}
        for column, remaining in active_spans.items():
            grid[column] = ""
            if remaining > 1:
                next_active[column] = remaining - 1

        cursor = 0
        for cell in source_row["cells"]:
            colspan = _positive_span(cell.get("colspan"))
            rowspan = _positive_span(cell.get("rowspan"))

            positions: list[int] = []
            while len(positions) < colspan:
                while cursor in grid:
                    cursor += 1
                positions.append(cursor)
                cursor += 1

            grid[positions[0]] = cell["text"]
            for column in positions[1:]:
                grid[column] = ""
            if rowspan > 1 or colspan > 1:
                merged.append((row_index, positions[0], rowspan, colspan))
            if rowspan > 1:
                for column in positions:
                    next_active[column] = max(
                        next_active.get(column, 0), rowspan - 1
                    )

        width = max(grid, default=-1) + 1
        expanded_rows.append([grid.get(column, "") for column in range(width)])
        active_spans = next_active
        if source_row["is_header"]:
            header_indices.append(row_index)

    column_count = max((len(row) for row in expanded_rows), default=0)
    rectangular = tuple(
        tuple(row + [""] * (column_count - len(row)))
        for row in expanded_rows
    )
    return rectangular, tuple(merged), tuple(header_indices)


class _StructuredHTMLParser(HTMLParser):
    """Extract readable text, semantic tables, and source-linked images."""

    _ignored = {"script", "style", "noscript", "svg", "canvas", "nav", "footer", "aside", "form"}
    _block_tags = {
        "address", "article", "blockquote", "br", "dd", "div", "dl", "dt",
        "h1", "h2", "h3", "h4", "h5", "h6", "li", "main", "ol", "p",
        "pre", "section", "ul",
    }

    def __init__(
        self,
        image_resolver: Callable[[str], ImageAsset | None] | None = None,
        location_prefix: str = "",
    ):
        super().__init__(convert_charrefs=True)
        self.blocks: list[ExtractionBlock] = []
        self.normal_parts: list[str] = []
        self.table: dict | None = None
        self.current_row: dict | None = None
        self.current_cell: dict | None = None
        self.in_caption = False
        self.in_thead = False
        self.ignored_depth = 0
        self.nested_table_depth = 0
        self.image_resolver = image_resolver
        self.location_prefix = location_prefix.strip()
        self.assets: dict[str, ImageAsset] = {}
        self.warnings: list[ExtractionWarning] = []
        self.image_number = 0
        self.text_block_number = 0
        self.current_section = ""
        self.section_stack: list[tuple[int, str]] = []
        self.heading_tag = ""
        self.heading_parts: list[str] = []
        self.figure_depth = 0
        self.figure_image_indexes: list[int] = []
        self.figure_caption_parts: list[str] = []
        self.in_figcaption = False
        self.last_context = ""

    @staticmethod
    def _collapse(value: str) -> str:
        return re.sub(r"\s+", " ", value).strip()

    def _section_path(self) -> tuple[str, ...]:
        return tuple(title for _level, title in self.section_stack)

    def _source_location(self, label: str) -> str:
        return f"{self.location_prefix}, {label}" if self.location_prefix else label

    def _flush_normal(self) -> None:
        value = self._collapse("".join(self.normal_parts))
        self.normal_parts.clear()
        if value:
            self.text_block_number += 1
            self.blocks.append(
                TextBlock(
                    value,
                    location=self._source_location(f"HTML text block {self.text_block_number}"),
                    section_path=self._section_path(),
                )
            )
            self.last_context = value
    def _flush_cell(self) -> None:
        if self.current_row is None or self.current_cell is None:
            return
        self.current_cell["text"] = self._collapse("".join(self.current_cell["parts"]))
        self.current_cell.pop("parts", None)
        self.current_row["cells"].append(self.current_cell)
        self.current_cell = None

    def _flush_row(self) -> None:
        if self.current_row is None:
            return
        self._flush_cell()
        if self.current_row["cells"]:
            self.current_row["is_header"] = (
                self.current_row["in_thead"]
                or all(cell["tag"] == "th" for cell in self.current_row["cells"])
            )
            self.table["rows"].append(self.current_row)
        self.current_row = None

    def _finish_table(self) -> None:
        if self.table is None:
            return
        self._flush_row()
        source_rows = self.table["rows"]
        if source_rows:
            rows, merged, header_indices = _expand_html_table_rows(source_rows)
            header_rows = tuple(rows[index] for index in header_indices)
            header_index_set = set(header_indices)
            data_rows = tuple(
                row for index, row in enumerate(rows) if index not in header_index_set
            )
            self.blocks.append(
                TableBlock(
                    rows=data_rows,
                    headers=header_rows[0] if len(header_rows) == 1 else (),
                    header_rows=header_rows if len(header_rows) > 1 else (),
                    header_source="html-thead-or-th" if header_rows else "",
                    caption=self._collapse("".join(self.table["caption"])),
                    merged_cells=merged,
                    location=self._source_location(f"HTML table {self.table['number']}"),
                    section_path=self._section_path(),
                )
            )
            self.blocks.extend(self.table.get("images", ()))
        self.table = None
        self.current_row = None
        self.current_cell = None
        self.in_caption = False
        self.in_thead = False
        self.nested_table_depth = 0

    def _add_image(self, attributes: dict[str, str]) -> None:
        self.image_number += 1
        source = (attributes.get("src") or attributes.get("href") or "").strip()
        asset = None
        if source and self.image_resolver is not None:
            try:
                asset = self.image_resolver(source)
            except Exception as exc:
                self.warnings.append(
                    ExtractionWarning(
                        "html.image_resolution_failed",
                        f"Could not extract embedded image {source!r} ({type(exc).__name__}).",
                        location=self._source_location(f"image {self.image_number}"),
                    )
                )
        if asset is not None:
            self.assets.setdefault(asset.asset_id, asset)

        if self.table is not None:
            row_number = len(self.table["rows"]) + (1 if self.current_row is not None else 0)
            cell_number = (
                len(self.current_row["cells"]) + (1 if self.current_cell is not None else 0)
                if self.current_row else 0
            )
            location = (
                f"HTML table {self.table['number']}, row {row_number}, "
                f"column {cell_number}, image {self.image_number}"
            )
            alt_text = attributes.get("alt", "").strip()
            if self.current_cell is not None and alt_text:
                self.current_cell["parts"].append(f" [Image: {alt_text}] ")
            self.table.setdefault("images", []).append(
                ImageBlock(
                    alt_text=alt_text,
                    asset_id=asset.asset_id if asset else "",
                    media_type=asset.media_type if asset else "",
                    source_member=source,
                    location=location,
                    section=self._section_path()[-1] if self._section_path() else "",
                    section_path=self._section_path(),
                    context_text=(
                        self._collapse("".join(self.current_cell["parts"]))
                        if self.current_cell is not None else self.last_context
                    ),
                )
            )
            return

        self._flush_normal()
        block = ImageBlock(
            alt_text=attributes.get("alt", "").strip(),
            asset_id=asset.asset_id if asset else "",
            media_type=asset.media_type if asset else "",
            source_member=source,
            location=(
                f"{self.location_prefix}, image {self.image_number}"
                if self.location_prefix else f"image {self.image_number}"
            ),
            section=self._section_path()[-1] if self._section_path() else "",
            section_path=self._section_path(),
            context_text=self.last_context,
        )
        self.blocks.append(block)
        if self.figure_depth:
            self.figure_image_indexes.append(len(self.blocks) - 1)

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        attributes = dict(attrs)
        if self.ignored_depth:
            if tag in self._ignored:
                self.ignored_depth += 1
            return
        if tag in self._ignored:
            self.ignored_depth = 1
            return

        if self.table is None:
            if tag == "table":
                self._flush_normal()
                self.table = {
                    "number": 1 + sum(isinstance(block, TableBlock) for block in self.blocks),
                    "rows": [],
                    "caption": [],
                    "images": [],
                }
                return
            if tag == "img":
                self._add_image(attributes)
                return
            if tag == "figure":
                self._flush_normal()
                self.figure_depth += 1
                self.figure_image_indexes = []
                self.figure_caption_parts = []
                return
            if tag == "figcaption":
                self.in_figcaption = True
                return
            if tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
                self.heading_tag = tag
                self.heading_parts = []
            if tag in self._block_tags:
                self.normal_parts.append(" ")
            return

        if tag == "table":
            self.nested_table_depth += 1
            return
        if self.nested_table_depth:
            if self.current_cell is not None and tag in self._block_tags:
                self.current_cell["parts"].append(" ")
            return
        if tag == "img":
            self._add_image(attributes)
        elif tag == "thead":
            self.in_thead = True
        elif tag == "caption":
            self.in_caption = True
        elif tag == "tr":
            self._flush_row()
            self.current_row = {"cells": [], "in_thead": self.in_thead}
        elif tag in {"td", "th"} and self.current_row is not None:
            self._flush_cell()
            self.current_cell = {
                "tag": tag,
                "parts": [],
                "rowspan": _positive_span(attributes.get("rowspan")),
                "colspan": _positive_span(attributes.get("colspan")),
            }
        elif self.current_cell is not None and tag in self._block_tags:
            self.current_cell["parts"].append(" ")

    def handle_endtag(self, tag):
        tag = tag.lower()
        if self.ignored_depth:
            if tag in self._ignored:
                self.ignored_depth = max(0, self.ignored_depth - 1)
            return
        if self.table is None:
            if tag == "figcaption":
                self.in_figcaption = False
            elif tag == "figure":
                caption = self._collapse("".join(self.figure_caption_parts))
                for block_index in self.figure_image_indexes:
                    block = self.blocks[block_index]
                    if isinstance(block, ImageBlock) and caption:
                        self.blocks[block_index] = replace(block, caption=caption)
                self.figure_depth = max(0, self.figure_depth - 1)
                self.figure_image_indexes = []
                self.figure_caption_parts = []
                self._flush_normal()
            elif tag == self.heading_tag and self.heading_tag:
                heading = self._collapse("".join(self.heading_parts))
                if heading:
                    level = int(self.heading_tag[1])
                    self.section_stack = [item for item in self.section_stack if item[0] < level]
                    self.section_stack.append((level, heading))
                    self.current_section = heading
                self.heading_tag = ""
                self.heading_parts = []
            if tag in self._block_tags:
                self.normal_parts.append(" ")
                if tag in {"p", "div", "section", "article", "li"}:
                    self._flush_normal()
            return

        if tag == "table" and self.nested_table_depth:
            self.nested_table_depth -= 1
            return
        if self.nested_table_depth:
            return
        if tag in {"td", "th"}:
            self._flush_cell()
        elif tag == "tr":
            self._flush_row()
        elif tag == "thead":
            self.in_thead = False
        elif tag == "caption":
            self.in_caption = False
        elif tag == "table":
            self._finish_table()

    def handle_data(self, data):
        if self.ignored_depth:
            return
        if self.table is None:
            self.normal_parts.append(data)
            if self.heading_tag:
                self.heading_parts.append(data)
            if self.in_figcaption:
                self.figure_caption_parts.append(data)
            return
        if self.nested_table_depth:
            if self.current_cell is not None:
                self.current_cell["parts"].append(data)
        elif self.in_caption:
            self.table["caption"].append(data)
        elif self.current_cell is not None:
            self.current_cell["parts"].append(data)

    def close(self):
        super().close()
        if self.table is not None:
            self.warnings.append(
                ExtractionWarning(
                    "html.unclosed_table",
                    "An HTML table was not closed; rows collected before end of file were retained.",
                    location=self._source_location(f"HTML table {self.table['number']}"),
                )
            )
        self._finish_table()
        self._flush_normal()


def extract_html(
    source: str,
    *,
    image_resolver: Callable[[str], ImageAsset | None] | None = None,
    location_prefix: str = "",
) -> ExtractionResult:
    parser = _StructuredHTMLParser(
        image_resolver=image_resolver,
        location_prefix=location_prefix,
    )
    parser.feed(source)
    parser.close()
    return ExtractionResult(
        tuple(parser.blocks),
        tuple(parser.warnings),
        tuple(parser.assets.values()),
    )


def extract_csv(path: Path, header_mode: str = "none") -> ExtractionResult:
    """Parse CSV records without guessing whether the first record is a header."""
    normalized_mode = str(header_mode).strip().lower()
    if normalized_mode not in {"none", "first_row"}:
        raise ValueError("CSV header mode must be 'none' or 'first_row'.")

    with path.open("r", encoding="utf-8-sig", errors="replace", newline="") as handle:
        source_rows = [tuple(row) if row else ("",) for row in csv.reader(handle)]

    if not source_rows:
        return ExtractionResult(())

    column_count = max((len(row) for row in source_rows), default=0)
    padded_rows = tuple(
        tuple(row) + ("",) * (column_count - len(row))
        for row in source_rows
    )
    warnings: tuple[ExtractionWarning, ...] = ()
    if any(len(row) != column_count for row in source_rows):
        warnings = (
            ExtractionWarning(
                "csv.ragged_rows",
                "CSV records have different field counts; missing cells were padded so column positions remain aligned.",
                location=f"CSV records 1-{len(source_rows)}",
            ),
        )

    headers: tuple[str, ...] = ()
    rows = padded_rows
    header_source = ""
    if normalized_mode == "first_row":
        headers = padded_rows[0]
        rows = padded_rows[1:]
        header_source = "explicit-config-first-row"

    return ExtractionResult(
        (
            TableBlock(
                rows=rows,
                headers=headers,
                header_source=header_source,
                location=f"CSV records 1-{len(source_rows)}",
            ),
        ),
        warnings=warnings,
    )


def _split_markdown_table_row(line: str) -> list[str] | None:
    """Split a pipe row while honouring escaped pipes and inline code spans."""
    value = line.strip()
    if not value or "|" not in value:
        return None

    cells: list[str] = []
    buffer: list[str] = []
    index = 0
    code_ticks = 0
    tick = chr(96)
    while index < len(value):
        character = value[index]
        if character == "\\" and index + 1 < len(value):
            buffer.append(value[index + 1])
            index += 2
            continue
        if character == tick:
            tick_end = index
            while tick_end < len(value) and value[tick_end] == tick:
                tick_end += 1
            tick_count = tick_end - index
            if code_ticks == 0:
                code_ticks = tick_count
            elif code_ticks == tick_count:
                code_ticks = 0
            buffer.extend(tick * tick_count)
            index = tick_end
            continue
        if character == "|" and code_ticks == 0:
            cells.append("".join(buffer).strip())
            buffer.clear()
        else:
            buffer.append(character)
        index += 1

    cells.append("".join(buffer).strip())
    if value.startswith("|") and cells:
        cells.pop(0)
    if value.endswith("|") and cells:
        cells.pop()
    return cells


_MARKDOWN_SEPARATOR = re.compile(r"^:?-{3,}:?$")


def _markdown_alignment(value: str) -> str:
    left = value.startswith(":")
    right = value.endswith(":")
    if left and right:
        return "center"
    if right:
        return "right"
    if left:
        return "left"
    return "unspecified"


def extract_markdown(source: str) -> ExtractionResult:
    """Parse GFM-style pipe tables outside fenced code blocks; leave other text intact."""
    lines = source.splitlines()
    blocks: list[ExtractionBlock] = []
    text_lines: list[str] = []
    text_line_numbers: list[int] = []
    text_line_sections: list[tuple[str, ...]] = []
    section_stack: list[tuple[int, str]] = []
    index = 0
    fence_character: str | None = None
    fence_length = 0
    fence_pattern = re.compile(
        r"^\s{0,3}(" + re.escape(chr(96)) + r"{3,}|~{3,})"
    )

    def current_section_path() -> tuple[str, ...]:
        return tuple(title for _level, title in section_stack)

    def append_text_line(value: str, line_number: int) -> None:
        text_lines.append(value)
        text_line_numbers.append(line_number)
        text_line_sections.append(current_section_path())

    def flush_text() -> None:
        if text_lines:
            value = "\n".join(text_lines).strip()
            if value:
                distinct_paths = set(text_line_sections)
                section_path = next(iter(distinct_paths)) if len(distinct_paths) == 1 else ()
                blocks.append(
                    TextBlock(
                        value,
                        location=f"Markdown lines {text_line_numbers[0]}-{text_line_numbers[-1]}",
                        section_path=section_path,
                    )
                )
            text_lines.clear()
            text_line_numbers.clear()
            text_line_sections.clear()

    while index < len(lines):
        line = lines[index]
        fence_match = fence_pattern.match(line)
        if fence_character is not None:
            append_text_line(line, index + 1)
            if fence_match:
                marker = fence_match.group(1)
                if marker[0] == fence_character and len(marker) >= fence_length:
                    fence_character = None
                    fence_length = 0
            index += 1
            continue
        if fence_match:
            marker = fence_match.group(1)
            fence_character = marker[0]
            fence_length = len(marker)
            append_text_line(line, index + 1)
            index += 1
            continue

        header_cells = _split_markdown_table_row(line)
        separator_cells = (
            _split_markdown_table_row(lines[index + 1])
            if index + 1 < len(lines)
            else None
        )
        is_table = (
            header_cells is not None
            and separator_cells is not None
            and len(header_cells) >= 1
            and len(separator_cells) == len(header_cells)
            and all(
                _MARKDOWN_SEPARATOR.fullmatch(cell.replace(" ", ""))
                for cell in separator_cells
            )
        )
        if not is_table:
            heading_match = re.match(r"^\s{0,3}(#{1,6})\s+(.+?)\s*#*\s*$", line)
            if heading_match:
                level = len(heading_match.group(1))
                title = heading_match.group(2).strip()
                section_stack = [item for item in section_stack if item[0] < level]
                section_stack.append((level, title))
            append_text_line(line, index + 1)
            index += 1
            continue

        flush_text()
        table_start_line = index + 1
        section_path = current_section_path()
        alignments = tuple(
            _markdown_alignment(cell.replace(" ", ""))
            for cell in separator_cells
        )
        body_rows: list[tuple[str, ...]] = []
        index += 2
        while index < len(lines):
            body_line = lines[index]
            if not body_line.strip() or _split_markdown_table_row(body_line) is None:
                break
            cells = _split_markdown_table_row(body_line)
            body_rows.append(tuple(cells))
            index += 1

        table_end_line = index
        column_count = max(
            len(header_cells),
            len(separator_cells),
            *(len(row) for row in body_rows),
        )
        padded_headers = tuple(header_cells) + ("",) * (column_count - len(header_cells))
        padded_rows = tuple(
            tuple(row) + ("",) * (column_count - len(row))
            for row in body_rows
        )
        blocks.append(
            TableBlock(
                rows=padded_rows,
                headers=padded_headers,
                header_source="markdown-table-syntax",
                alignments=alignments,
                location=f"Markdown lines {table_start_line}-{table_end_line}",
                section_path=section_path,
            )
        )

    flush_text()
    return ExtractionResult(tuple(blocks))


@dataclass(frozen=True)
class _PdfFragment:
    text: str
    x: float
    y: float
    font_size: float


@dataclass(frozen=True)
class _PdfLine:
    y: float
    fragments: tuple[_PdfFragment, ...]
    cells: tuple[tuple[float, str], ...]
    plain_text: str


def _pdf_page_lines(
    page, remaining_bytes: int | None = None
) -> tuple[list[_PdfLine], str]:
    fragments: list[_PdfFragment] = []

    def visitor_text(text, cm, tm, font_dict, font_size):
        clean = str(text).replace("\x00", "").strip()
        if not clean:
            return
        try:
            x = float(tm[4])
            y = float(tm[5])
            size = abs(float(font_size or 10.0)) or 10.0
        except (TypeError, ValueError, IndexError):
            return
        if x == x and y == y and size == size:
            fragments.append(_PdfFragment(clean, x, y, size))

    page_text = page.extract_text(visitor_text=visitor_text) or ""
    if remaining_bytes is not None and len(page_text.encode("utf-8")) > remaining_bytes:
        raise ValueError(
            "Extracted text exceeds the configured per-document limit "
            f"of {remaining_bytes} UTF-8 bytes."
        )
    fragments.sort(key=lambda item: (-item.y, item.x))

    grouped: list[list[_PdfFragment]] = []
    for fragment in fragments:
        if not grouped or abs(grouped[-1][0].y - fragment.y) > 2.5:
            grouped.append([fragment])
        else:
            grouped[-1].append(fragment)

    lines: list[_PdfLine] = []
    for group in grouped:
        ordered = sorted(group, key=lambda item: item.x)
        cells: list[tuple[float, str]] = []
        current_x: float | None = None
        current_text: list[str] = []
        current_end = 0.0
        current_size = 10.0

        for fragment in ordered:
            if current_x is None:
                current_x = fragment.x
                current_text = [fragment.text]
                current_size = fragment.font_size
                current_end = fragment.x + len(fragment.text) * fragment.font_size * 0.48
                continue

            gap = fragment.x - current_end
            split_threshold = max(12.0, median((current_size, fragment.font_size)) * 1.5)
            if gap > split_threshold:
                cells.append((current_x, " ".join(current_text).strip()))
                current_x = fragment.x
                current_text = [fragment.text]
                current_size = fragment.font_size
                current_end = fragment.x + len(fragment.text) * fragment.font_size * 0.48
            else:
                current_text.append(fragment.text)
                current_end = max(
                    current_end,
                    fragment.x + len(fragment.text) * fragment.font_size * 0.48,
                )

        if current_x is not None:
            cells.append((current_x, " ".join(current_text).strip()))

        plain_text = " ".join(fragment.text for fragment in ordered).strip()
        lines.append(
            _PdfLine(
                y=ordered[0].y,
                fragments=tuple(ordered),
                cells=tuple(cells),
                plain_text=plain_text,
            )
        )
    return lines, page_text


def extract_standalone_image(
    path: Path,
    max_bytes: int = 16 * 1024 * 1024,
) -> ExtractionResult:
    """Import a standalone image without letting an over-limit asset block text."""
    size = path.stat().st_size
    alt_text = path.stem.replace("_", " ").replace("-", " ").strip()
    if size <= 0:
        return ExtractionResult(
            (
                ImageBlock(
                    alt_text=alt_text,
                    source_member=path.name,
                    location=f"standalone image {path.name}",
                    context_text=f"Standalone image file: {path.name}",
                ),
            ),
            warnings=(
                ExtractionWarning(
                    "image.empty_source",
                    f"Standalone image is empty and was not stored: {path.name}",
                    location=f"standalone image {path.name}",
                ),
            ),
        )
    if size > max_bytes:
        return ExtractionResult(
            (
                ImageBlock(
                    alt_text=alt_text,
                    source_member=path.name,
                    location=f"standalone image {path.name}",
                    context_text=f"Standalone image file: {path.name}",
                ),
            ),
            warnings=(
                ExtractionWarning(
                    "image.asset_size_limit",
                    f"Standalone image exceeds the {max_bytes}-byte asset limit and its binary was not stored: {path.name}",
                    location=f"standalone image {path.name}",
                ),
            ),
        )
    with path.open("rb") as handle:
        data = handle.read(max_bytes + 1)
    if len(data) > max_bytes:
        return ExtractionResult(
            (
                ImageBlock(
                    alt_text=alt_text,
                    source_member=path.name,
                    location=f"standalone image {path.name}",
                    context_text=f"Standalone image file: {path.name}",
                ),
            ),
            warnings=(
                ExtractionWarning(
                    "image.asset_grew_during_read",
                    f"Standalone image grew above the {max_bytes}-byte asset limit and its binary was not stored: {path.name}",
                    location=f"standalone image {path.name}",
                ),
            ),
        )
    try:
        asset = make_image_asset(data)
    except ValueError as exc:
        block = ImageBlock(
            alt_text=alt_text,
            source_member=path.name,
            location=f"standalone image {path.name}",
            context_text=f"Standalone image file: {path.name}",
        )
        return ExtractionResult(
            (block,),
            warnings=(
                ExtractionWarning(
                    "image.unsupported_format",
                    f"Standalone image was not stored: {exc}",
                    location=f"standalone image {path.name}",
                ),
            ),
        )
    block = ImageBlock(
        alt_text=alt_text,
        asset_id=asset.asset_id,
        media_type=asset.media_type,
        source_member=path.name,
        location=f"standalone image {path.name}",
        context_text=f"Standalone image file: {path.name}",
    )
    return ExtractionResult((block,), assets=(asset,))


def _pdf_run_to_table(lines: list[_PdfLine], page_number: int) -> TableBlock | None:
    """Accept only repeated, consistently aligned multi-cell native-text rows."""
    if len(lines) < 2 or any(len(line.cells) < 2 for line in lines):
        return None

    font_sizes = [
        fragment.font_size
        for line in lines
        for fragment in line.fragments
    ]
    tolerance = max(5.0, median(font_sizes) * 0.65) if font_sizes else 7.0

    anchors: list[float] = []
    for line in lines:
        for x, _text in line.cells:
            match = next(
                (index for index, anchor in enumerate(anchors) if abs(anchor - x) <= tolerance),
                None,
            )
            if match is None:
                anchors.append(x)
            else:
                anchors[match] = (anchors[match] + x) / 2.0
    anchors.sort()
    if len(anchors) < 2:
        return None

    aligned_rows: list[list[str]] = []
    coverage = [0] * len(anchors)
    for line in lines:
        row = [""] * len(anchors)
        used: set[int] = set()
        for x, value in line.cells:
            column = min(range(len(anchors)), key=lambda item: abs(anchors[item] - x))
            if abs(anchors[column] - x) > tolerance * 1.75 or column in used:
                return None
            row[column] = value
            used.add(column)
            coverage[column] += 1
        if len(used) < 2:
            return None
        aligned_rows.append(row)

    if sum(count >= 2 for count in coverage) < 2:
        return None

    return TableBlock(
        rows=tuple(tuple(row) for row in aligned_rows),
        header_source="",
        location=f"PDF page {page_number}",
        page_number=page_number,
    )



def _pdf_fragment_is_inside_table(fragment: _PdfFragment, region, page_height: float) -> bool:
    """Return whether a native text fragment belongs to a detected table cell."""
    x0, top, x1, bottom = region.bbox
    fragment_width = len(fragment.text) * fragment.font_size * 0.48
    center_x = fragment.x + fragment_width / 2.0
    fragment_top = page_height - fragment.y
    tolerance = max(2.0, fragment.font_size * 0.35)
    return (
        x0 - tolerance <= center_x <= x1 + tolerance
        and top - tolerance <= fragment_top <= bottom + tolerance
    )


def _pdf_line_without_table_fragments(
    line: _PdfLine,
    regions,
    page_height: float,
) -> _PdfLine | None:
    """Remove fragments owned by table cells while retaining any outside text."""
    if not regions:
        return line
    outside = tuple(
        fragment for fragment in line.fragments
        if not any(
            _pdf_fragment_is_inside_table(fragment, region, page_height)
            for region in regions
        )
    )
    if not outside:
        return None
    if len(outside) == len(line.fragments):
        return line

    # Rebuild the remaining line into x-ordered text cells. A partial line that
    # crosses a table edge is retained as prose rather than guessed into a row.
    ordered = tuple(sorted(outside, key=lambda item: item.x))
    text = " ".join(fragment.text for fragment in ordered).strip()
    return _PdfLine(
        y=ordered[0].y,
        fragments=ordered,
        cells=((ordered[0].x, text),) if text else (),
        plain_text=text,
    )


def _pdf_ordered_page_blocks(
    lines: list[_PdfLine],
    table_regions,
    page_number: int,
    page_height: float,
) -> tuple[list[ExtractionBlock], bool]:
    """Interleave native table regions and pypdf prose in visual page order."""
    events: list[tuple[float, float, str, object]] = []
    for line in lines:
        retained = _pdf_line_without_table_fragments(
            line, table_regions, page_height
        )
        if retained is not None and retained.plain_text:
            events.append((
                page_height - retained.y,
                retained.cells[0][0] if retained.cells else 0.0,
                "text",
                retained,
            ))

    for table_index, region in enumerate(table_regions, start=1):
        x0, top, _x1, _bottom = region.bbox
        events.append((top, x0, "table", (table_index, region)))

    events.sort(key=lambda item: (item[0], item[1], 0 if item[2] == "table" else 1))
    output: list[ExtractionBlock] = []
    pending_lines: list[_PdfLine] = []
    found_table = False

    def flush_text_lines() -> None:
        nonlocal found_table
        index = 0
        while index < len(pending_lines):
            if len(pending_lines[index].cells) < 2:
                text_lines = [pending_lines[index].plain_text]
                index += 1
                while (
                    index < len(pending_lines)
                    and len(pending_lines[index].cells) < 2
                ):
                    text_lines.append(pending_lines[index].plain_text)
                    index += 1
                text = "\n".join(part for part in text_lines if part).strip()
                if text:
                    output.append(
                        TextBlock(
                            text,
                            location=f"PDF page {page_number}",
                            page_number=page_number,
                        )
                    )
                continue

            run = [pending_lines[index]]
            index += 1
            while (
                index < len(pending_lines)
                and len(pending_lines[index].cells) >= 2
            ):
                run.append(pending_lines[index])
                index += 1
            legacy_table = _pdf_run_to_table(run, page_number)
            if legacy_table is not None:
                output.append(legacy_table)
                found_table = True
            else:
                text = "\n".join(
                    line.plain_text for line in run if line.plain_text
                ).strip()
                if text:
                    output.append(
                        TextBlock(
                            text,
                            location=f"PDF page {page_number}",
                            page_number=page_number,
                        )
                    )
        pending_lines.clear()

    for _top, _x0, kind, payload in events:
        if kind == "text":
            pending_lines.append(payload)
            continue

        flush_text_lines()
        table_index, region = payload
        output.append(
            TableBlock(
                rows=region.rows,
                header_source="",
                location=f"PDF page {page_number}, table {table_index}",
                page_number=page_number,
            )
        )
        found_table = True

    flush_text_lines()
    return output, found_table


def _pdf_layout_fragment_is_inside_table(fragment, region) -> bool:
    """Use the layout engine's character bbox, not guessed text widths."""
    x0, top, x1, bottom = region.bbox
    fx0, ftop, fx1, fbottom = fragment.bbox
    center_x = (fx0 + fx1) / 2.0
    center_y = (ftop + fbottom) / 2.0
    tolerance = 1.0
    return (
        x0 - tolerance <= center_x <= x1 + tolerance
        and top - tolerance <= center_y <= bottom + tolerance
    )


def _pdf_layout_ordered_page_blocks(
    text_lines,
    table_regions,
    page_number: int,
    page_width: float,
    page_height: float,
) -> tuple[list[ExtractionBlock], bool]:
    """Build page blocks from pdfplumber character geometry and table cells."""
    events: list[tuple[float, float, str, object]] = []
    for line in text_lines:
        outside = tuple(
            fragment
            for fragment in line.fragments
            if not any(
                _pdf_layout_fragment_is_inside_table(fragment, region)
                for region in table_regions
            )
        )
        if not outside:
            continue
        # Keep spaces and punctuation from pdfplumber's character sequence.
        # Its line text contains whitespace but its char list does not, so the
        # adapter records space_before while aligning both representations.
        parts: list[str] = []
        for fragment in outside:
            if fragment.space_before and parts and not parts[-1].endswith(" "):
                parts.append(" ")
            parts.append(fragment.text)
        text = "".join(parts).strip()
        if not text:
            continue
        top = min(fragment.bbox[1] for fragment in outside)
        x0 = min(fragment.bbox[0] for fragment in outside)
        events.append((top, x0, "text", text))

    for table_index, region in enumerate(table_regions, start=1):
        x0, top, _x1, _bottom = region.bbox
        events.append((top, x0, "table", (table_index, region)))

    events.sort(key=lambda item: (item[0], item[1], 0 if item[2] == "table" else 1))
    output: list[ExtractionBlock] = []
    pending_lines: list[str] = []
    found_table = False

    def flush_text() -> None:
        if pending_lines:
            text = "\n".join(line for line in pending_lines if line).strip()
            if text:
                output.append(
                    TextBlock(
                        text,
                        location=f"PDF page {page_number}",
                        page_number=page_number,
                    )
                )
            pending_lines.clear()

    for _top, _x0, kind, payload in events:
        if kind == "text":
            pending_lines.append(payload)
            continue
        flush_text()
        table_index, region = payload
        output.append(
            TableBlock(
                rows=region.rows,
                header_source="",
                location=f"PDF page {page_number}, table {table_index}",
                page_number=page_number,
                layout_bbox=region.bbox,
                layout_page_size=(page_width, page_height),
            )
        )
        found_table = True

    flush_text()
    return output, found_table

def _pdf_table_column_count(table: TableBlock) -> int:
    return max((len(row) for row in table.rows), default=0)


def _pdf_table_continuation_candidate(
    previous: TableBlock,
    current: TableBlock,
) -> bool:
    """Return true only for strongly aligned tables touching adjacent page edges."""
    if previous.page_number is None or current.page_number is None:
        return False
    previous_pages = previous.source_pages or (previous.page_number,)
    if not previous_pages or current.page_number != previous_pages[-1] + 1:
        return False
    if previous.layout_bbox is None or current.layout_bbox is None:
        return False
    if previous.layout_page_size is None or current.layout_page_size is None:
        return False
    if len(previous.rows) < 2 or len(current.rows) < 2:
        return False
    if _pdf_table_column_count(previous) < 2:
        return False
    if _pdf_table_column_count(previous) != _pdf_table_column_count(current):
        return False
    if (
        previous.header_source != current.header_source
        or previous.headers != current.headers
        or previous.header_rows != current.header_rows
    ):
        return False

    previous_x0, _previous_top, previous_x1, previous_bottom = previous.layout_bbox
    current_x0, current_top, current_x1, _current_bottom = current.layout_bbox
    previous_width, previous_height = previous.layout_page_size
    current_width, current_height = current.layout_page_size

    # Tables must reach the bottom/top page bands, not merely happen to be
    # nearby on adjacent pages. Compare normalised x bounds so A4/Letter pages
    # and small page-size variations can still match.
    if previous_bottom / previous_height < 0.82:
        return False
    if current_top / current_height > 0.18:
        return False

    previous_aspect = previous_width / previous_height
    current_aspect = current_width / current_height
    if abs(previous_aspect - current_aspect) > 0.04:
        return False
    if abs(previous_x0 / previous_width - current_x0 / current_width) > 0.02:
        return False
    if abs(previous_x1 / previous_width - current_x1 / current_width) > 0.02:
        return False
    return True


def _merge_pdf_page_table_continuations(
    blocks: list[ExtractionBlock],
) -> list[ExtractionBlock]:
    """Join only adjacent, same-grid tables that cross consecutive page edges.

    Text/image/OCR blocks between the tables deliberately prevent a merge. The
    first source page remains the block's page_number, while source_pages and
    row_page_numbers retain complete provenance for every joined row.
    """
    output: list[ExtractionBlock] = []

    for block in blocks:
        if not isinstance(block, TableBlock):
            output.append(block)
            continue

        current = block
        if current.page_number is not None:
            current_source_pages = current.source_pages or (current.page_number,)
            current_row_pages = current.row_page_numbers or tuple(
                current.page_number for _ in current.rows
            )
            current = replace(
                current,
                source_pages=current_source_pages,
                row_page_numbers=current_row_pages,
            )

        if (
            output
            and isinstance(output[-1], TableBlock)
            and _pdf_table_continuation_candidate(output[-1], current)
        ):
            previous = output.pop()
            previous_pages = previous.source_pages or (previous.page_number,)
            current_pages = current.source_pages or (current.page_number,)
            source_pages = tuple(dict.fromkeys((*previous_pages, *current_pages)))
            row_pages = (
                previous.row_page_numbers
                or tuple(previous.page_number for _ in previous.rows)
            ) + (
                current.row_page_numbers
                or tuple(current.page_number for _ in current.rows)
            )
            first_page = source_pages[0]
            last_page = source_pages[-1]
            current = replace(
                previous,
                rows=(*previous.rows, *current.rows),
                page_number=first_page,
                source_pages=source_pages,
                row_page_numbers=row_pages,
                location=f"PDF pages {first_page}–{last_page}, continued table",
                # Keep only the latest segment geometry while processing so a
                # three-or-more-page continuation can be recognised.
                layout_bbox=current.layout_bbox,
                layout_page_size=current.layout_page_size,
            )
            output.append(current)
        else:
            output.append(current)

    # Layout geometry is an extraction-time aid, not durable semantic metadata.
    return [
        replace(block, layout_bbox=None, layout_page_size=None)
        if isinstance(block, TableBlock)
        else block
        for block in output
    ]


def extract_pdf(
    path: Path,
    max_pages: int = 10_000,
    max_bytes: int | None = None,
    reader_factory=None,
    *,
    layout_adapter=None,
    ocr_adapter=None,
    ocr_enabled: bool = False,
    ocr_language: str = "en",
    ocr_dpi: int = 220,
    ocr_max_page_pixels: int = 12_000_000,
    ocr_max_pages: int = 2_000,
) -> ExtractionResult:
    """Extract native PDF prose, optional table layout and optional local OCR.

    Layout and OCR are independent adapters: table regions replace their native
    text fragments in reading order, while OCR adds only supplemental text
    blocks. Either optional stage can fail without discarding pypdf's native
    extraction. The reader factory remains injectable for compatibility.
    """
    if reader_factory is None:
        from pypdf import PdfReader as reader_factory

    try:
        from pypdf._page import PageObject
    except ImportError:  # pragma: no cover - supported pypdf versions expose this type
        PageObject = ()  # type: ignore[assignment,misc]

    blocks: list[ExtractionBlock] = []
    fallback_pages: list[str] = []
    assets: dict[str, ImageAsset] = {}
    warnings: list[ExtractionWarning] = []
    extracted_bytes = 0
    found_table = False

    total_image_bytes = 0
    total_image_occurrences = 0

    if not isinstance(ocr_enabled, bool):
        raise ValueError("PDF OCR enabled must be a boolean.")
    if ocr_enabled and ocr_adapter is None:
        raise ValueError("PDF OCR is enabled but no OCR adapter is selected.")
    if (
        isinstance(ocr_max_pages, bool)
        or not isinstance(ocr_max_pages, int)
        or not 1 <= ocr_max_pages <= 10_000
    ):
        raise ValueError("PDF OCR max_pages must be an integer from 1 to 10000.")
    if (
        isinstance(ocr_dpi, bool)
        or not isinstance(ocr_dpi, int)
        or not 96 <= ocr_dpi <= 300
    ):
        raise ValueError("PDF OCR DPI must be an integer from 96 to 300.")
    if (
        isinstance(ocr_max_page_pixels, bool)
        or not isinstance(ocr_max_page_pixels, int)
        or not 1_000_000 <= ocr_max_page_pixels <= 20_000_000
    ):
        raise ValueError("PDF OCR max_page_pixels must be between 1000000 and 20000000.")
    if not isinstance(ocr_language, str) or not ocr_language.strip() or len(ocr_language) > 24:
        raise ValueError("PDF OCR language must be a non-empty short language code.")

    reader = reader_factory(str(path))
    try:
        if len(reader.pages) > max_pages:
            raise ValueError(f"PDF exceeds the {max_pages:,}-page extraction limit.")
    except Exception:
        close_reader = getattr(reader, "close", None)
        if callable(close_reader):
            try:
                close_reader()
            except Exception:
                pass
        raise

    layout_session = None
    if layout_adapter is not None:
        try:
            layout_session = layout_adapter.open_document(path)
        except Exception as exc:
            warnings.append(
                ExtractionWarning(
                    "pdf.layout_adapter_unavailable",
                    f"PDF layout adapter could not be opened ({type(exc).__name__}); using the native pypdf fallback.",
                    location=path.name,
                )
            )

    ocr_session = None
    ocr_initialisation_failed = False
    ocr_pages_attempted = 0
    ocr_page_limit_warned = False

    try:
        for page_index, page in enumerate(reader.pages, start=1):
            page_image_blocks: list[ImageBlock] = []
            page_ocr_blocks: list[TextBlock] = []
            page_has_image_resource = False
            page_has_large_image_resource = False
            page_layout = None
            remaining = None if max_bytes is None else max(0, max_bytes - extracted_bytes)
    
            # Keep the legacy no-argument call for lightweight test doubles and
            # integrations that provide page-like objects. Real pypdf pages expose
            # coordinates through visitor_text, which is needed for table layout.
            if PageObject and isinstance(page, PageObject):
                lines, page_text = _pdf_page_lines(page, remaining_bytes=remaining)
            else:
                page_text = page.extract_text() or ""
                if max_bytes is not None and len(page_text.encode("utf-8")) > remaining:
                    raise ValueError(
                        "Extracted text exceeds the configured per-document limit "
                        f"of {max_bytes} UTF-8 bytes."
                    )
                lines = []
    
            layout_regions = ()
            if layout_session is not None:
                try:
                    page_layout = layout_session.extract_page(
                        page_index,
                        # Native pypdf text and table cells are two representations
                        # of the same page text. Bound the adapter's temporary table
                        # output by the document budget; do not subtract native text
                        # a second time.
                        max_text_bytes=remaining,
                    )
                    if page_layout.page_number != page_index:
                        raise ValueError("PDF layout adapter returned the wrong page number.")
                    layout_regions = page_layout.tables
                except Exception as exc:
                    warnings.append(
                        ExtractionWarning(
                            "pdf.layout_adapter_failed",
                            f"PDF layout adapter failed on page {page_index} ({type(exc).__name__}); using the native pypdf fallback.",
                            location=f"PDF page {page_index}",
                        )
                    )
                    page_layout = None
                    layout_regions = ()
    
            # Readers/test doubles without native coordinates cannot safely remove
            # table text from the legacy page string, so keep the full text fallback.
            layout_text_lines = (
                page_layout.text_lines
                if page_layout is not None and page_layout.text_lines
                else ()
            )
            if layout_regions and not lines and not layout_text_lines:
                warnings.append(
                    ExtractionWarning(
                        "pdf.layout_coordinates_unavailable",
                        "Native PDF coordinates were unavailable; table layout was skipped to avoid duplicating page text.",
                        location=f"PDF page {page_index}",
                    )
                )
                layout_regions = ()
    
            extracted_bytes += len(page_text.encode("utf-8"))
            if max_bytes is not None and extracted_bytes > max_bytes:
                raise ValueError(
                    "Extracted text exceeds the configured per-document limit "
                    f"of {max_bytes} UTF-8 bytes."
                )
            fallback_pages.append(page_text.strip())
    
            # pypdf enumerates image resources for each page. Resource names are
            # provenance labels only; they are not assumed unique across the PDF.
            try:
                page_images = getattr(page, "images", ())
                if hasattr(page_images, "items"):
                    image_items = page_images.items()
                elif isinstance(page_images, (list, tuple)):
                    image_items = tuple(
                        (f"image-{index}", image)
                        for index, image in enumerate(page_images, start=1)
                    )
                else:
                    image_items = ()
            except Exception as exc:
                image_items = ()
                warnings.append(
                    ExtractionWarning(
                        "pdf.image_enumeration_failed",
                        f"Could not enumerate PDF images on page {page_index} ({type(exc).__name__}).",
                        location=f"PDF page {page_index}",
                    )
                )
            for image_index, (resource_name, image_file) in enumerate(image_items, start=1):
                try:
                    image_data = bytes(image_file.data)
                    if image_data:
                        page_has_image_resource = True
                    if len(image_data) >= 4 * 1024:
                        page_has_large_image_resource = True
                    image_name = str(getattr(image_file, "name", "") or resource_name)
                    suffix = Path(image_name).suffix.lower()
                    media_hint = {
                        ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                        ".gif": "image/gif", ".bmp": "image/bmp", ".tif": "image/tiff",
                        ".tiff": "image/tiff", ".webp": "image/webp",
                    }.get(suffix, "")
                    asset = make_image_asset(image_data, media_hint)
                    if len(asset.data) > 16 * 1024 * 1024:
                        raise ValueError("PDF image exceeds the 16 MiB per-image limit.")
                    if total_image_occurrences >= 5000:
                        raise ValueError("PDF exceeds the 5,000 image occurrence limit.")
                    total_image_occurrences += 1
                    if asset.asset_id not in assets:
                        if total_image_bytes + len(asset.data) > 64 * 1024 * 1024:
                            raise ValueError("PDF exceeds the 64 MiB durable image storage budget.")
                        assets[asset.asset_id] = asset
                        total_image_bytes += len(asset.data)
                    page_image_blocks.append(
                        ImageBlock(
                            asset_id=asset.asset_id,
                            media_type=asset.media_type,
                            source_member=image_name,
                            location=(
                                f"PDF page {page_index}, image resource {resource_name} "
                                f"(resource occurrence {image_index})"
                            ),
                            context_text=page_text[:4000].strip(),
                            page_number=page_index,
                        )
                    )
                except Exception as exc:
                    warnings.append(
                        ExtractionWarning(
                            "pdf.image_extraction_failed",
                            f"Could not extract PDF image {resource_name!r} on page {page_index} ({type(exc).__name__}).",
                            location=f"PDF page {page_index}",
                        )
                    )
    
            if not lines and page_text.strip():
                # Keep text from readers/test doubles that expose no visitor coordinates.
                blocks.append(
                    TextBlock(page_text.strip(), location=f"PDF page {page_index}", page_number=page_index)
                )
    
            page_height = (
                page_layout.height
                if page_layout is not None and page_layout.height is not None
                else float(getattr(getattr(page, "mediabox", None), "height", 0) or 0)
            )
            if page_height <= 0:
                page_height = max((line.y for line in lines), default=1.0) + 1.0
    
            if layout_regions and layout_text_lines:
                # Use geometry-aware cell extraction for ruled tables. Pages
                # without drawn table boundaries still pass through the proven
                # pypdf aligned-row heuristic, preserving the old unruled-table
                # behaviour (for example, simple "Apples 12" style tables).
                page_blocks, page_has_table = _pdf_layout_ordered_page_blocks(
                    layout_text_lines,
                    layout_regions,
                    page_index,
                    page_layout.width,
                    page_layout.height,
                )
            else:
                page_blocks, page_has_table = _pdf_ordered_page_blocks(
                    lines,
                    (),
                    page_index,
                    page_height,
                )
            blocks.extend(page_blocks)
            found_table = found_table or page_has_table
    
            # OCR is only meaningful when the page actually contains an
            # image region. A truly blank separator must not start the OCR
            # runtime merely because native text extraction returned empty.
            # Large embedded scans also trigger supplemental OCR beside a
            # substantial native-text layer.
            if ocr_enabled and not ocr_initialisation_failed and page_has_image_resource and (
                len(page_text.strip()) < 32 or page_has_large_image_resource
            ):
                if ocr_pages_attempted >= ocr_max_pages:
                    if not ocr_page_limit_warned:
                        warnings.append(
                            ExtractionWarning(
                                "pdf.ocr_page_limit",
                                f"PDF OCR stopped after the configured limit of {ocr_max_pages:,} pages.",
                                location=f"PDF page {page_index}",
                                severity="error" if not page_text.strip() else "warning",
                            )
                        )
                        ocr_page_limit_warned = True
                else:
                    ocr_pages_attempted += 1
                    try:
                        if ocr_session is None:
                            ocr_session = ocr_adapter.open_document(
                                path,
                                language=ocr_language.strip().lower(),
                                dpi=ocr_dpi,
                                max_page_pixels=ocr_max_page_pixels,
                            )
                        from pdf_adapters import PdfOcrResult, deduplicate_ocr_text
                        ocr_result = ocr_session.recognize_page(page_index)
                        if not isinstance(ocr_result, PdfOcrResult):
                            raise TypeError("PDF OCR adapter returned an invalid result.")
                        native_ocr_text = (
                            "\n".join(
                                line.text.strip()
                                for line in layout_text_lines
                                if line.text.strip()
                            )
                            if layout_text_lines
                            else "\n".join(
                                line.plain_text.strip()
                                for line in lines
                                if line.plain_text.strip()
                            ) or page_text
                        )
                        ocr_text = deduplicate_ocr_text(
                            native_ocr_text, ocr_result.text
                        )
                        if ocr_text:
                            additional_bytes = len(ocr_text.encode("utf-8")) + 2
                            if (
                                max_bytes is not None
                                and extracted_bytes + additional_bytes > max_bytes
                            ):
                                warnings.append(
                                    ExtractionWarning(
                                        "pdf.ocr_text_limit",
                                        "Supplemental OCR text exceeded the remaining extracted-text budget and was omitted; native text was retained.",
                                        location=f"PDF page {page_index}",
                                    )
                                )
                            else:
                                extracted_bytes += additional_bytes
                                engine = ocr_result.engine or ocr_adapter.display_name
                                confidence = (
                                    ""
                                    if ocr_result.mean_confidence is None
                                    else f", mean confidence {ocr_result.mean_confidence:.3f}"
                                )
                                correction_note = (
                                    ""
                                    if not ocr_result.corrections
                                    else ", corrections: " + ", ".join(ocr_result.corrections)
                                )
                                page_ocr_blocks.append(
                                    TextBlock(
                                        ocr_text,
                                        kind="ocr",
                                        location=(
                                            f"PDF page {page_index}, OCR {engine}"
                                            f"{confidence}{correction_note}"
                                        ),
                                        page_number=page_index,
                                    )
                                )
                        elif not page_text.strip():
                            warnings.append(
                                ExtractionWarning(
                                    "pdf.ocr_no_additional_text",
                                    "Local OCR found no text not already represented by native PDF extraction.",
                                    location=f"PDF page {page_index}",
                                )
                            )
                    except Exception as exc:
                        if ocr_session is not None:
                            close = getattr(ocr_session, "close", None)
                            if callable(close):
                                try:
                                    close()
                                except Exception:
                                    pass
                            ocr_session = None
                        ocr_initialisation_failed = True
                        warnings.append(
                            ExtractionWarning(
                                "pdf.ocr_failed",
                                f"Local PDF OCR stopped after a failure on page {page_index} ({type(exc).__name__}); native PDF text was retained.",
                                location=f"PDF page {page_index}",
                            )
                        )
    
            blocks.extend(page_ocr_blocks)
    
            # Native text, tables and optional OCR precede image resource occurrences.
            blocks.extend(page_image_blocks)
    finally:
        for session in (ocr_session, layout_session, reader):
            close = getattr(session, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass

    blocks = _merge_pdf_page_table_continuations(blocks)

    if not found_table:
        # Preserve the prior text-only PDF format: exactly one newline between
        # pages, and no synthetic blank line introduced by block serialization.
        # PageSpan maps each page within the one legacy text block so canonical
        # text and its character-offset behaviour remain unchanged.
        fallback_text_parts: list[str] = []
        page_spans: list[PageSpan] = []
        cursor = 0
        for page_number, page_text in enumerate(fallback_pages, start=1):
            value = page_text.strip()
            if not value:
                continue
            if fallback_text_parts:
                cursor += 1
            start_offset = cursor
            fallback_text_parts.append(value)
            cursor += len(value)
            page_spans.append(
                PageSpan(
                    page_number=page_number,
                    start_offset=start_offset,
                    end_offset=cursor,
                    location=f"PDF page {page_number}",
                )
            )
        combined = "\n".join(fallback_text_parts).strip()
        fallback_blocks: list[ExtractionBlock] = []
        if combined:
            fallback_blocks.append(TextBlock(combined))
        # OCR supplements the canonical native-text block. Keep it as its own
        # page-provenanced block even when no page yielded a native table.
        fallback_blocks.extend(
            block
            for block in blocks
            if isinstance(block, TextBlock) and block.kind == "ocr"
        )
        fallback_blocks.extend(block for block in blocks if isinstance(block, ImageBlock))
        return ExtractionResult(
            tuple(fallback_blocks), tuple(warnings), tuple(assets.values()), tuple(page_spans)
        ) if fallback_blocks else ExtractionResult(
            (), tuple(warnings), tuple(assets.values()), tuple(page_spans)
        )

    return ExtractionResult(tuple(blocks), tuple(warnings), tuple(assets.values()))



__all__ = [
    "CANONICAL_TEXT_SERIALIZER_VERSION",
    "EXTRACTION_BLOCK_SCHEMA_VERSION",
    "ExtractionResult",
    "ExtractionWarning",
    "attach_source_provenance",
    "ImageAsset",
    "ImageBlock",
    "PageSpan",
    "SerializedBlockSpan",
    "SerializedImageOccurrence",
    "TableBlock",
    "TextBlock",
    "extract_csv",
    "extract_docx",
    "extract_html",
    "extract_markdown",
    "extract_pdf",
    "extract_standalone_image",
    "image_text_field_span",
    "make_image_asset",
    "serialize_extraction",
    "serialize_extraction_with_block_spans",
    "serialize_extraction_with_occurrences",
]
