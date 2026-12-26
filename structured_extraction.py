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
import re
from dataclasses import dataclass, replace
from html.parser import HTMLParser
from pathlib import Path
from statistics import median
from typing import Callable, TypeAlias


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
    header_rows: tuple[tuple[str, ...], ...] = ()
    merged_cells: tuple[tuple[int, int, int, int], ...] = ()
    alignments: tuple[str, ...] = ()


@dataclass(frozen=True)
class ImageAsset:
    """Original image bytes identified by their SHA-256 content hash."""

    asset_id: str
    media_type: str
    data: bytes


@dataclass(frozen=True)
class ImageBlock:
    """One occurrence of an image in its source reading order."""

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


ExtractionBlock: TypeAlias = TextBlock | TableBlock | ImageBlock


@dataclass(frozen=True)
class ExtractionResult:
    """Ordered extraction blocks, diagnostics, and unique original image assets."""

    blocks: tuple[ExtractionBlock, ...]
    warnings: tuple[str, ...] = ()
    assets: tuple[ImageAsset, ...] = ()


@dataclass(frozen=True)
class SerializedImageOccurrence:
    """Character offsets for the serialized marker of one image occurrence."""

    block_index: int
    start_offset: int
    end_offset: int
    block: ImageBlock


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
    if table.header_rows:
        return table.header_rows
    return (table.headers,) if table.headers else ()


def _serialize_table(table: TableBlock, number: int) -> str:
    header_rows = _table_header_rows(table)
    all_rows = [*header_rows, *table.rows]
    if not all_rows:
        return ""

    column_count = max((len(row) for row in all_rows), default=0)
    if column_count == 0:
        return ""

    labels_by_column: list[str] = []
    for column in range(column_count):
        labels = []
        for header_row in header_rows:
            value = header_row[column].strip() if column < len(header_row) else ""
            if value and value not in labels:
                labels.append(value)
        labels_by_column.append(" / ".join(labels) if labels else f"Column {column + 1}")

    lines = [
        f"[TABLE {number}: {len(table.rows)} data rows x {column_count} columns]"
    ]
    if table.caption.strip():
        lines.append(f"Caption: {table.caption.strip()}")

    if header_rows:
        source = table.header_source or "source-marked"
        lines.append(f"Headers (source-confirmed: {source}):")
        for index, header_row in enumerate(header_rows, start=1):
            cells = [
                _quote(header_row[column] if column < len(header_row) else "")
                for column in range(column_count)
            ]
            lines.append(f"Header row {index}: " + " | ".join(cells))
    else:
        lines.append(
            "No source-confirmed header row; cells are identified by column position."
        )

    lines.append('Empty cells are represented by "" and retain their column positions.')

    if table.alignments:
        alignment_names = [
            table.alignments[index] if index < len(table.alignments) else "unspecified"
            for index in range(column_count)
        ]
        lines.append(
            "Column alignment: "
            + " | ".join(
                f"Column {index + 1}={alignment}"
                for index, alignment in enumerate(alignment_names)
            )
        )

    for row_number, row in enumerate(table.rows, start=1):
        cells = []
        for index, label in enumerate(labels_by_column):
            value = row[index] if index < len(row) else ""
            cells.append(f"{_quote(label)}={_quote(value)}")
        lines.append(f"Row {row_number}: " + " | ".join(cells))

    if table.merged_cells:
        merge_descriptions = []
        for row, column, rowspan, colspan in table.merged_cells:
            merge_descriptions.append(
                f"row {row + 1}, column {column + 1}, "
                f"spans {rowspan} row(s) x {colspan} column(s)"
            )
        lines.append("Merged cells: " + "; ".join(merge_descriptions))

    if table.location:
        lines.append(f"Table location: {table.location}")
    return "\n".join(lines)


def _render_image_block(block: ImageBlock, number: int) -> str:
    lines = [f"[IMAGE {number}]"]
    if block.alt_text.strip():
        lines.append(f"Alternative text: {block.alt_text.strip()}")
    if block.caption.strip():
        lines.append(f"Caption: {block.caption.strip()}")
    if block.section.strip():
        lines.append(f"Section: {block.section.strip()}")
    if block.context_text.strip():
        lines.append(f"Nearby source text: {block.context_text.strip()}")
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


def serialize_extraction_with_occurrences(
    result: ExtractionResult,
    max_bytes: int | None = None,
) -> tuple[str, tuple[SerializedImageOccurrence, ...]]:
    """Serialize ordered blocks and return stable text spans for image markers."""
    parts: list[str] = []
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
        if isinstance(block, TextBlock):
            append_block(block.text)
        elif isinstance(block, TableBlock):
            table_number += 1
            append_block(_serialize_table(block, table_number))
        elif isinstance(block, ImageBlock):
            image_number += 1
            span = append_block(_render_image_block(block, image_number))
            if span is not None:
                occurrences.append(
                    SerializedImageOccurrence(
                        block_index=block_index,
                        start_offset=span[0],
                        end_offset=span[1],
                        block=block,
                    )
                )

    return "".join(parts).strip(), tuple(occurrences)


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
) -> tuple[list[ImageBlock], dict[str, ImageAsset]]:
    """Extract image relationship bytes and alt text from a DOCX paragraph."""
    from docx.oxml.ns import qn

    blocks: list[ImageBlock] = []
    assets: dict[str, ImageAsset] = {}
    relationships = paragraph.part.related_parts

    for image_number, blip in enumerate(paragraph._p.iter(qn("a:blip")), start=1):
        relationship_id = blip.get(qn("r:embed")) or blip.get(qn("r:link"))
        if not relationship_id:
            continue
        part = relationships.get(relationship_id)
        if part is None:
            continue
        try:
            asset = make_image_asset(part.blob, getattr(part, "content_type", ""))
        except (ValueError, OSError):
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
                context_text=context_text,
            )
        )
        assets.setdefault(asset.asset_id, asset)

    return blocks, assets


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
    current_section = ""
    last_context = ""

    for child in document.element.body.iterchildren():
        if child.tag == qn("w:p"):
            paragraph_number += 1
            paragraph = Paragraph(child, document)
            text = paragraph.text.strip()
            style_name = getattr(paragraph.style, "name", "") or ""
            kind = "heading" if style_name.casefold().startswith("heading") else "paragraph"

            if text:
                blocks.append(
                    TextBlock(text=text, kind=kind, location=f"paragraph {paragraph_number}")
                )
                if kind == "heading":
                    current_section = text
                elif style_name.casefold() != "caption":
                    last_context = text

            images, paragraph_assets = _docx_paragraph_images(
                paragraph,
                location_prefix=f"paragraph {paragraph_number}",
                section=current_section,
                context_text=last_context,
            )

            if style_name.casefold() == "caption" and text:
                for index in range(len(blocks) - 1, -1, -1):
                    if isinstance(blocks[index], ImageBlock) and not blocks[index].caption:
                        blocks[index] = replace(blocks[index], caption=text)
                        break

            blocks.extend(images)
            assets.update(paragraph_assets)
            if text and style_name.casefold() == "caption":
                last_context = text

        elif child.tag == qn("w:tbl"):
            table_number += 1
            table = Table(child, document)
            source_rows = [
                tuple(cell.text.strip() for cell in row.cells)
                for row in table.rows
            ]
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
                    )
                )

            # Pictures inside table cells keep their original cell coordinates.
            for row_index, row in enumerate(table.rows, start=1):
                for column_index, cell in enumerate(row.cells, start=1):
                    for paragraph_index, paragraph in enumerate(cell.paragraphs, start=1):
                        images, paragraph_assets = _docx_paragraph_images(
                            paragraph,
                            location_prefix=(
                                f"table {table_number}, row {row_index}, "
                                f"column {column_index}, paragraph {paragraph_index}"
                            ),
                            section=current_section,
                            context_text=cell.text.strip() or last_context,
                        )
                        blocks.extend(images)
                        assets.update(paragraph_assets)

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
                images, paragraph_assets = _docx_paragraph_images(
                    paragraph,
                    location_prefix=f"section {section_index} {label}, paragraph {paragraph_index}",
                    section="Document header/footer",
                    context_text=paragraph.text.strip(),
                )
                blocks.extend(images)
                assets.update(paragraph_assets)

    return ExtractionResult(tuple(blocks), assets=tuple(assets.values()))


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
        self.warnings: list[str] = []
        self.image_number = 0
        self.current_section = ""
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

    def _flush_normal(self) -> None:
        value = self._collapse("".join(self.normal_parts))
        self.normal_parts.clear()
        if value:
            self.blocks.append(TextBlock(value))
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
                    location=f"HTML table {self.table['number']}",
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
                    f"Could not extract embedded image {source!r} ({type(exc).__name__})."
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
                    section=self.current_section,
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
            section=self.current_section,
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
                    self.current_section = heading
                self.heading_tag = ""
                self.heading_parts = []
                self._flush_normal()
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
                location="CSV records",
            ),
        )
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
    index = 0
    fence_character: str | None = None
    fence_length = 0
    fence_pattern = re.compile(
        r"^\s{0,3}(" + re.escape(chr(96)) + r"{3,}|~{3,})"
    )

    def flush_text() -> None:
        if text_lines:
            value = "\n".join(text_lines).strip()
            if value:
                blocks.append(TextBlock(value))
            text_lines.clear()

    while index < len(lines):
        line = lines[index]
        fence_match = fence_pattern.match(line)
        if fence_character is not None:
            text_lines.append(line)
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
            text_lines.append(line)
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
            text_lines.append(line)
            index += 1
            continue

        flush_text()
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
                location="Markdown pipe table",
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
            warnings=(f"Standalone image is empty and was not stored: {path.name}",),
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
                f"Standalone image exceeds the {max_bytes}-byte asset limit "
                f"and its binary was not stored: {path.name}",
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
                f"Standalone image grew above the {max_bytes}-byte asset limit "
                f"and its binary was not stored: {path.name}",
            ),
        )
    asset = make_image_asset(data)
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
    )


def extract_pdf(
    path: Path,
    max_pages: int = 10_000,
    max_bytes: int | None = None,
    reader_factory=None,
) -> ExtractionResult:
    """Extract native PDF text and conservatively detect aligned table rows.

    The reader factory is injectable so existing tests and integrations that
    patch LanternKB's PdfReader keep working. PDF header semantics are never
    inferred from a first row.
    """
    if reader_factory is None:
        from pypdf import PdfReader as reader_factory

    reader = reader_factory(str(path))
    if len(reader.pages) > max_pages:
        raise ValueError(f"PDF exceeds the {max_pages:,}-page extraction limit.")

    try:
        from pypdf._page import PageObject
    except ImportError:  # pragma: no cover - supported pypdf versions expose this type
        PageObject = ()  # type: ignore[assignment,misc]

    blocks: list[ExtractionBlock] = []
    fallback_pages: list[str] = []
    assets: dict[str, ImageAsset] = {}
    warnings: list[str] = []
    extracted_bytes = 0
    found_table = False

    total_image_bytes = 0
    total_image_occurrences = 0

    for page_index, page in enumerate(reader.pages, start=1):
        page_image_blocks: list[ImageBlock] = []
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
                f"Could not enumerate PDF images on page {page_index} ({type(exc).__name__})."
            )
        for image_index, (resource_name, image_file) in enumerate(image_items, start=1):
            try:
                image_data = bytes(image_file.data)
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
                    )
                )
            except Exception as exc:
                warnings.append(
                    f"Could not extract PDF image {resource_name!r} on page "
                    f"{page_index} ({type(exc).__name__})."
                )

        if not lines:
            blocks.extend(page_image_blocks)
            continue

        index = 0
        while index < len(lines):
            if len(lines[index].cells) < 2:
                text_lines = [lines[index].plain_text]
                index += 1
                while index < len(lines) and len(lines[index].cells) < 2:
                    text_lines.append(lines[index].plain_text)
                    index += 1
                text = "\n".join(part for part in text_lines if part).strip()
                if text:
                    blocks.append(TextBlock(text, location=f"PDF page {page_index}"))
                continue

            run = [lines[index]]
            index += 1
            while index < len(lines) and len(lines[index].cells) >= 2:
                run.append(lines[index])
                index += 1

            table = _pdf_run_to_table(run, page_index)
            if table is not None:
                blocks.append(table)
                found_table = True
            else:
                text = "\n".join(
                    line.plain_text for line in run if line.plain_text
                ).strip()
                if text:
                    blocks.append(TextBlock(text, location=f"PDF page {page_index}"))

        # Page text/table blocks precede its image occurrences. The image's
        # own page/resource coordinates remain authoritative provenance.
        blocks.extend(page_image_blocks)

    if not found_table:
        # Preserve the prior text-only PDF format: exactly one newline between
        # pages, and no synthetic blank line introduced by block serialization.
        combined = "\n".join(page for page in fallback_pages if page).strip()
        fallback_blocks: list[ExtractionBlock] = []
        if combined:
            fallback_blocks.append(TextBlock(combined))
        fallback_blocks.extend(block for block in blocks if isinstance(block, ImageBlock))
        return ExtractionResult(
            tuple(fallback_blocks), tuple(warnings), tuple(assets.values())
        ) if fallback_blocks else ExtractionResult((), tuple(warnings), tuple(assets.values()))

    return ExtractionResult(tuple(blocks), tuple(warnings), tuple(assets.values()))



__all__ = [
    "ExtractionResult",
    "ImageAsset",
    "ImageBlock",
    "SerializedImageOccurrence",
    "TableBlock",
    "TextBlock",
    "extract_csv",
    "extract_docx",
    "extract_html",
    "extract_markdown",
    "extract_pdf",
    "extract_standalone_image",
    "make_image_asset",
    "serialize_extraction",
    "serialize_extraction_with_occurrences",
]
