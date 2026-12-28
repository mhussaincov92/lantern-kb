"""pdfplumber-backed native table/layout adapter."""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
import re

from .base import PdfLayoutAdapter, PdfLayoutSession, PdfPageLayout, PdfTableRegion


try:
    _PDFPLUMBER_VERSION = version("pdfplumber")
except PackageNotFoundError:  # pragma: no cover - packaging metadata failure
    _PDFPLUMBER_VERSION = "unknown"


class PdfPlumberSession(PdfLayoutSession):
    def __init__(self, document) -> None:
        self._document = document
        self._closed = False

    @staticmethod
    def _normalise_cell(value) -> str:
        if value is None:
            return ""
        # PDF line wrapping is typographic, not semantic. Collapse it to spaces
        # while preserving bullet glyphs, punctuation and every word.
        return re.sub(r"\s+", " ", str(value)).strip()

    def extract_page(self, page_number: int, *, max_text_bytes: int | None = None) -> PdfPageLayout:
        if self._closed:
            raise RuntimeError("PDF layout session is closed.")
        if (
            isinstance(page_number, bool)
            or not isinstance(page_number, int)
            or page_number < 1
            or page_number > len(self._document.pages)
        ):
            raise ValueError("PDF layout page number is outside the document.")

        page = self._document.pages[page_number - 1]
        try:
            detected = page.find_tables(
                table_settings={
                    "vertical_strategy": "lines",
                    "horizontal_strategy": "lines",
                    "snap_tolerance": 3,
                    "join_tolerance": 3,
                    "intersection_tolerance": 5,
                    "edge_min_length": 12,
                }
            )
            if len(detected) > 128:
                raise ValueError("PDF page exceeds the 128-table layout limit.")

            regions: list[PdfTableRegion] = []
            total_bytes = 0
            for table in detected:
                rows = table.extract(x_tolerance=3, y_tolerance=3)
                if not rows:
                    continue
                normalised_rows = [
                    tuple(self._normalise_cell(cell) for cell in row)
                    for row in rows
                ]
                # Empty ruled spacer rows are not table data. Empty individual
                # cells remain present and are padded by PdfTableRegion.
                normalised_rows = [
                    row for row in normalised_rows if any(cell for cell in row)
                ]
                if not normalised_rows:
                    continue
                column_count = max(len(row) for row in normalised_rows)
                if column_count < 2 or len(normalised_rows) < 2:
                    continue
                if column_count > 256 or len(normalised_rows) > 20_000:
                    raise ValueError("PDF table exceeds the bounded row/column layout limits.")
                total_bytes += sum(
                    len(cell.encode("utf-8"))
                    for row in normalised_rows
                    for cell in row
                )
                if max_text_bytes is not None and total_bytes > max_text_bytes:
                    raise ValueError("PDF table layout exceeds the remaining extracted-text byte budget.")
                regions.append(
                    PdfTableRegion(
                        rows=tuple(normalised_rows),
                        bbox=tuple(float(value) for value in table.bbox),
                    )
                )

            regions.sort(key=lambda item: (item.bbox[1], item.bbox[0], item.bbox[3], item.bbox[2]))
            return PdfPageLayout(
                page_number=page_number,
                tables=tuple(regions),
                width=float(page.width),
                height=float(page.height),
            )
        finally:
            # pdfplumber caches parsed layout objects on each page. Flush the
            # page cache after extraction so a long PDF is processed page-at-a-time.
            close_page = getattr(page, "close", None)
            if callable(close_page):
                close_page()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        close = getattr(self._document, "close", None)
        if callable(close):
            close()

    def __del__(self) -> None:  # pragma: no cover - defensive last-resort cleanup
        self.close()


class PdfPlumberTableAdapter(PdfLayoutAdapter):
    adapter_id = "pdfplumber"
    display_name = "pdfplumber native table layout"
    adapter_version = _PDFPLUMBER_VERSION

    def open_document(self, path: Path) -> PdfLayoutSession:
        try:
            import pdfplumber
        except Exception as exc:  # pragma: no cover - covered through fallback tests
            raise RuntimeError("pdfplumber is unavailable in this runtime.") from exc
        try:
            document = pdfplumber.open(str(path))
        except Exception as exc:
            raise RuntimeError(
                f"pdfplumber could not open the PDF ({type(exc).__name__})."
            ) from exc
        return PdfPlumberSession(document)


__all__ = ["PdfPlumberTableAdapter", "PdfPlumberSession"]
