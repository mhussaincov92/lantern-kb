"""Structured extraction contracts for LanternKB's text-first RAG pipeline.

The canonical representation is deliberately plain Python data: it is safe to
serialize into the existing SQLite extracted_text column and is automatically
discoverable by PyInstaller through lantern_kb's static import.  Image metadata
and OCR fields are part of the contract, but this module does not perform OCR
or persist image bytes yet.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import TypeAlias


@dataclass(frozen=True)
class TextBlock:
    """A paragraph-like item in source reading order."""

    text: str
    kind: str = "paragraph"
    location: str = ""


@dataclass(frozen=True)
class TableBlock:
    """A table with positional cells and optional source-confirmed headers."""

    rows: tuple[tuple[str, ...], ...]
    headers: tuple[str, ...] = ()
    caption: str = ""
    header_source: str = ""
    location: str = ""


@dataclass(frozen=True)
class ImageBlock:
    """Image metadata and derived text, with provenance for later OCR/vision."""

    alt_text: str = ""
    caption: str = ""
    ocr_text: str = ""
    asset_id: str = ""
    media_type: str = ""
    location: str = ""
    ocr_engine: str = ""
    ocr_confidence: float | None = None


ExtractionBlock: TypeAlias = TextBlock | TableBlock | ImageBlock


@dataclass(frozen=True)
class ExtractionResult:
    """Ordered extraction blocks plus non-fatal parser diagnostics."""

    blocks: tuple[ExtractionBlock, ...]
    warnings: tuple[str, ...] = ()


def _quote(value: str) -> str:
    # JSON string quoting is deterministic and unambiguous for quotes,
    # backslashes, newlines, pipes, commas, and other technical text.
    return json.dumps(str(value), ensure_ascii=False)


def _serialize_table(table: TableBlock, number: int) -> str:
    if not table.rows:
        return ""

    column_count = max(
        [len(table.headers), *(len(row) for row in table.rows)], default=0
    )
    if column_count == 0:
        return ""

    labels = [
        table.headers[index].strip() if index < len(table.headers) else ""
        for index in range(column_count)
    ]
    labels = [
        label if label else f"Column {index + 1}"
        for index, label in enumerate(labels)
    ]

    lines = [f"[TABLE {number}: {len(table.rows)} rows x {column_count} columns]"]
    if table.caption.strip():
        lines.append(f"Caption: {table.caption.strip()}")
    if table.headers:
        source_note = (
            " (marked as a header in the source)"
            if table.header_source == "source-marked"
            else ""
        )
        lines.append(
            "Headers" + source_note + ": "
            + " | ".join(_quote(label) for label in labels)
        )
    else:
        lines.append(
            "No source-confirmed header row; cells are identified by column position."
        )

    lines.append('Empty cells are represented by "" and retain their column positions.')
    for row_number, row in enumerate(table.rows, start=1):
        cells = []
        for index, label in enumerate(labels):
            value = row[index] if index < len(row) else ""
            cells.append(f"{_quote(label)}={_quote(value)}")
        lines.append(f"Row {row_number}: " + " | ".join(cells))

    if table.location:
        lines.append(f"Table location: {table.location}")
    return "\n".join(lines)


def serialize_extraction(
    result: ExtractionResult, max_bytes: int | None = None
) -> str:
    """Serialize blocks deterministically while retaining source reading order.

    The byte limit is checked incrementally so oversized extracted documents
    fail before an unbounded serialized string is constructed.
    """

    parts: list[str] = []
    bytes_written = 0
    table_number = 0
    image_number = 0

    def append_block(value: str) -> None:
        nonlocal bytes_written
        value = value.strip()
        if not value:
            return
        separator = "\n\n" if parts else ""
        addition = separator + value
        addition_bytes = len(addition.encode("utf-8"))
        if max_bytes is not None and bytes_written + addition_bytes > max_bytes:
            raise ValueError(
                "Extracted text exceeds the configured per-document limit "
                f"of {max_bytes} UTF-8 bytes."
            )
        parts.append(addition)
        bytes_written += addition_bytes

    for block in result.blocks:
        if isinstance(block, TextBlock):
            append_block(block.text)
        elif isinstance(block, TableBlock):
            table_number += 1
            append_block(_serialize_table(block, table_number))
        elif isinstance(block, ImageBlock):
            image_number += 1
            lines = [f"[IMAGE {image_number}]"]
            if block.alt_text.strip():
                lines.append(f"Alternative text: {block.alt_text.strip()}")
            if block.caption.strip():
                lines.append(f"Caption: {block.caption.strip()}")
            if block.ocr_text.strip():
                lines.append(f"Recognised text (OCR): {block.ocr_text.strip()}")
            if block.asset_id:
                lines.append(f"Image asset: {block.asset_id}")
            if block.media_type:
                lines.append(f"Media type: {block.media_type}")
            if block.location:
                lines.append(f"Image location: {block.location}")
            if block.ocr_engine:
                lines.append(f"OCR engine: {block.ocr_engine}")
            if block.ocr_confidence is not None:
                lines.append(f"OCR confidence: {block.ocr_confidence:.3f}")
            append_block("\n".join(lines))

    return "".join(parts).strip()


def _docx_row_is_header(row) -> bool:
    """Return true only when DOCX explicitly marks this row as a table header."""
    properties = row._tr.trPr
    if properties is None:
        return False
    return any(child.tag.rsplit("}", 1)[-1] == "tblHeader" for child in properties)


def extract_docx(path: Path) -> ExtractionResult:
    """Extract DOCX paragraphs and tables in actual body reading order."""
    from docx import Document
    from docx.oxml.ns import qn
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    document = Document(str(path))
    blocks: list[ExtractionBlock] = []
    paragraph_number = 0
    table_number = 0

    # python-docx's document.paragraphs and document.tables are separate
    # collections. Walking the XML body is necessary to retain their order.
    for child in document.element.body.iterchildren():
        if child.tag == qn("w:p"):
            paragraph_number += 1
            paragraph = Paragraph(child, document)
            text = paragraph.text.strip()
            if not text:
                continue
            style_name = getattr(paragraph.style, "name", "") or ""
            kind = "heading" if style_name.casefold().startswith("heading") else "paragraph"
            blocks.append(
                TextBlock(text=text, kind=kind, location=f"paragraph {paragraph_number}")
            )
        elif child.tag == qn("w:tbl"):
            table_number += 1
            table = Table(child, document)
            source_rows = [
                tuple(cell.text.strip() for cell in row.cells)
                for row in table.rows
            ]
            if not source_rows:
                continue

            has_header = _docx_row_is_header(table.rows[0])
            headers = source_rows[0] if has_header else ()
            data_rows = source_rows[1:] if has_header else source_rows
            blocks.append(
                TableBlock(
                    rows=tuple(data_rows),
                    headers=tuple(headers),
                    header_source="source-marked" if has_header else "",
                    location=f"table {table_number}",
                )
            )

    return ExtractionResult(tuple(blocks))


__all__ = [
    "ExtractionResult",
    "ImageBlock",
    "TableBlock",
    "TextBlock",
    "extract_docx",
    "serialize_extraction",
]
