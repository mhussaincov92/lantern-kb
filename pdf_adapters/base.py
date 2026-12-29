"""Stable, provider-neutral contracts for native PDF layout and OCR adapters."""

from __future__ import annotations

from dataclasses import dataclass
import math
from pathlib import Path


@dataclass(frozen=True)
class PdfTableRegion:
    """One detected native-text table and its page-relative bounding box.

    Coordinates use pdfplumber's origin: x increases from the left and y
    increases from the top. Rows are rectangular; empty cells are retained.
    Header semantics are deliberately not inferred by this contract.
    """

    rows: tuple[tuple[str, ...], ...]
    bbox: tuple[float, float, float, float]

    def __post_init__(self) -> None:
        if not isinstance(self.rows, (tuple, list)) or not self.rows:
            raise ValueError("PDF table rows must be a non-empty sequence.")
        normalized: list[tuple[str, ...]] = []
        maximum_columns = 0
        for row_index, row in enumerate(self.rows):
            if not isinstance(row, (tuple, list)):
                raise ValueError(f"PDF table row {row_index} must be a sequence.")
            if len(row) > 256:
                raise ValueError("PDF tables cannot contain more than 256 columns.")
            cells: list[str] = []
            for cell in row:
                if cell is None:
                    cells.append("")
                elif isinstance(cell, str):
                    cells.append(cell)
                else:
                    raise ValueError("PDF table cells must be strings or None.")
            maximum_columns = max(maximum_columns, len(cells))
            normalized.append(tuple(cells))
        if maximum_columns < 2:
            raise ValueError("PDF table regions must contain at least two columns.")
        if len(normalized) > 20_000:
            raise ValueError("PDF tables cannot contain more than 20000 rows.")
        object.__setattr__(
            self,
            "rows",
            tuple(row + ("",) * (maximum_columns - len(row)) for row in normalized),
        )

        if not isinstance(self.bbox, (tuple, list)) or len(self.bbox) != 4:
            raise ValueError("PDF table bounding boxes must contain four coordinates.")
        coordinates = tuple(float(value) for value in self.bbox)
        if not all(math.isfinite(value) for value in coordinates):
            raise ValueError("PDF table bounding-box coordinates must be finite.")
        x0, top, x1, bottom = coordinates
        if x0 < 0 or top < 0 or x1 <= x0 or bottom <= top:
            raise ValueError("PDF table bounding boxes must have positive page-relative area.")
        object.__setattr__(self, "bbox", coordinates)


@dataclass(frozen=True)
class PdfTextFragment:
    """One positioned native PDF text fragment from the layout engine."""

    text: str
    bbox: tuple[float, float, float, float]
    space_before: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.text, str):
            raise ValueError("PDF text fragments must contain strings.")
        if not isinstance(self.space_before, bool):
            raise ValueError("PDF text fragment space_before must be a boolean.")
        if not isinstance(self.bbox, (tuple, list)) or len(self.bbox) != 4:
            raise ValueError("PDF text fragment bounds must contain four coordinates.")
        coordinates = tuple(float(value) for value in self.bbox)
        if not all(math.isfinite(value) for value in coordinates):
            raise ValueError("PDF text fragment bounds must be finite.")
        x0, top, x1, bottom = coordinates
        if x1 < x0 or bottom < top:
            raise ValueError("PDF text fragment bounds must be ordered.")
        object.__setattr__(self, "bbox", coordinates)


@dataclass(frozen=True)
class PdfTextLine:
    """A visual native-text line with character-level positions."""

    text: str
    fragments: tuple[PdfTextFragment, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.text, str):
            raise ValueError("PDF text lines must contain strings.")
        fragments = tuple(self.fragments)
        if any(not isinstance(item, PdfTextFragment) for item in fragments):
            raise TypeError("PDF text line fragments must be PdfTextFragment values.")
        object.__setattr__(self, "fragments", fragments)


@dataclass(frozen=True)
class PdfPageLayout:
    """Native layout result for one one-based page."""

    page_number: int
    tables: tuple[PdfTableRegion, ...] = ()
    text_lines: tuple[PdfTextLine, ...] = ()
    width: float | None = None
    height: float | None = None

    def __post_init__(self) -> None:
        if isinstance(self.page_number, bool) or not isinstance(self.page_number, int) or self.page_number < 1:
            raise ValueError("PDF layout page numbers must be positive one-based integers.")
        tables = tuple(self.tables)
        text_lines = tuple(self.text_lines)
        if len(text_lines) > 200_000:
            raise ValueError("PDF pages cannot expose more than 200000 text lines.")
        if any(not isinstance(line, PdfTextLine) for line in text_lines):
            raise TypeError("PDF layout text_lines must contain PdfTextLine values.")
        if len(tables) > 128:
            raise ValueError("PDF pages cannot expose more than 128 table regions.")
        if any(not isinstance(table, PdfTableRegion) for table in tables):
            raise TypeError("PDF layout tables must be PdfTableRegion values.")
        for label in ("width", "height"):
            value = getattr(self, label)
            if value is not None:
                value = float(value)
                if not math.isfinite(value) or value <= 0:
                    raise ValueError(f"PDF page {label} must be a positive finite number.")
                object.__setattr__(self, label, value)
        if tables and (self.width is None or self.height is None):
            raise ValueError("PDF page dimensions are required when table regions are returned.")
        if self.width is not None and self.height is not None:
            for table in tables:
                x0, top, x1, bottom = table.bbox
                if x1 > self.width + 2 or bottom > self.height + 2:
                    raise ValueError("PDF table bounding box extends beyond its page.")
        object.__setattr__(self, "tables", tables)
        object.__setattr__(self, "text_lines", text_lines)


class PdfLayoutSession:
    """Open-document session returned by a native PDF layout adapter."""

    def extract_page(self, page_number: int, *, max_text_bytes: int | None = None) -> PdfPageLayout:
        raise NotImplementedError

    def close(self) -> None:
        raise NotImplementedError


class PdfLayoutAdapter:
    """Replaceable native PDF layout engine (not OCR)."""

    adapter_id = "base"
    display_name = "Base PDF layout adapter"
    adapter_version = "1"

    def open_document(self, path: Path) -> PdfLayoutSession:
        raise NotImplementedError


@dataclass(frozen=True)
class PdfOcrResult:
    """Raw page text from a local OCR adapter before shared deduplication."""

    text: str
    mean_confidence: float | None = None
    engine: str = ""
    corrections: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.text, str):
            raise ValueError("PDF OCR result text must be a string.")
        if self.mean_confidence is not None:
            score = float(self.mean_confidence)
            if not math.isfinite(score) or not 0.0 <= score <= 1.0:
                raise ValueError("PDF OCR confidence must be finite and between zero and one.")
            object.__setattr__(self, "mean_confidence", score)
        if not isinstance(self.engine, str):
            raise ValueError("PDF OCR engine names must be strings.")
        corrections = tuple(self.corrections)
        if any(not isinstance(value, str) or not value.strip() for value in corrections):
            raise ValueError("PDF OCR correction labels must be non-empty strings.")
        object.__setattr__(self, "corrections", corrections)


class PdfOcrSession:
    """Open-document session for an optional offline OCR engine."""

    def recognize_page(self, page_number: int) -> PdfOcrResult:
        raise NotImplementedError

    def close(self) -> None:
        raise NotImplementedError


class PdfOcrAdapter:
    """Optional OCR stage, registered independently of layout extraction.

    Implementations must remain local/offline and enforce renderer/page-memory
    limits. They return recognised page text; the shared extraction pipeline
    removes native duplicates before any OCR-only text is stored.
    """

    adapter_id = "base"
    display_name = "Base PDF OCR adapter"
    adapter_version = "1"

    def open_document(
        self,
        path: Path,
        *,
        language: str,
        dpi: int,
        max_page_pixels: int,
    ) -> PdfOcrSession:
        raise NotImplementedError


__all__ = [
    "PdfLayoutAdapter",
    "PdfLayoutSession",
    "PdfOcrAdapter",
    "PdfOcrResult",
    "PdfOcrSession",
    "PdfPageLayout",
    "PdfTableRegion",
    "PdfTextFragment",
    "PdfTextLine",
]
