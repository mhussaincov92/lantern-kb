"""pdfplumber-backed native table/layout adapter."""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
import re

from .base import (
    PdfLayoutAdapter,
    PdfLayoutSession,
    PdfPageLayout,
    PdfTableRegion,
    PdfTextFragment,
    PdfTextLine,
)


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

    @staticmethod
    def _starts_bullet(value: str) -> bool:
        text = str(value or "").lstrip()
        if text.startswith(("~", "•", "·", "●", "▪", "‣", "◦", "○", "*")):
            return True
        return re.match(r"^[-–—]\s+", text) is not None

    @classmethod
    def _coalesce_wrapped_bullet_rows(
        cls,
        rows: list[tuple[str, ...]],
    ) -> tuple[tuple[str, ...], ...]:
        """Rejoin wrapped cell lines in tables laid out as bullet-list columns.

        Some native PDFs expose each printed line as a separate table row even
        when the visual cell is a single wrapped heading or bullet. Only apply
        this heuristic when the table clearly contains repeated bullet entries.
        Lowercase continuations are folded into the preceding cell; new bullet
        entries remain separate and retain their original column positions.
        """
        if not any(
            sum(cls._starts_bullet(cell) for cell in row) >= 2
            for row in rows
        ):
            return tuple(rows)

        mutable_rows = [list(row) for row in rows]
        for row_index in range(1, len(mutable_rows)):
            previous = mutable_rows[row_index - 1]
            current = mutable_rows[row_index]
            for column_index, current_cell in enumerate(current):
                if not current_cell or cls._starts_bullet(current_cell):
                    continue
                if column_index >= len(previous):
                    continue

                prior = previous[column_index].rstrip()
                continuation = current_cell.lstrip()
                if not prior or not continuation or not continuation[0].islower():
                    continue
                if prior[-1] in ".!?;:":
                    continue
                if not (prior[-1].isalnum() or prior.endswith(("-", "‐", "‑"))):
                    continue

                joiner = "" if prior.endswith(("-", "‐", "‑")) else " "
                previous[column_index] = prior + joiner + continuation
                current[column_index] = ""

        return tuple(
            tuple(row)
            for row in mutable_rows
            if any(cell for cell in row)
        )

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

            # pdfplumber supplies character-level page coordinates. These
            # are authoritative for removing table text from surrounding prose;
            # pypdf visitor coordinates can be missing for individual fragments.
            text_lines: list[PdfTextLine] = []
            text_line_bytes = 0
            for raw_line in page.extract_text_lines(return_chars=True):
                fragments = []
                raw_characters = [
                    character
                    for character in (raw_line.get("chars") or ())
                    if str(character.get("text") or "")
                ]
                line_text = str(raw_line.get("text") or "")
                compact_line_text = "".join(
                    character for character in line_text if not character.isspace()
                )
                compact_character_text = "".join(
                    str(character.get("text") or "")
                    for character in raw_characters
                )
                # pdfplumber's chars omit whitespace even though its line text
                # includes it. Align the two representations to retain explicit
                # word spaces after table-cell filtering.
                if compact_line_text == compact_character_text:
                    aligned = []
                    raw_index = 0
                    pending_space = False
                    for value in line_text:
                        if value.isspace():
                            pending_space = True
                            continue
                        character = raw_characters[raw_index]
                        raw_index += 1
                        aligned.append((character, pending_space))
                        pending_space = False
                else:
                    # Fallback for unusual ligatures/normalisation differences:
                    # preserve spacing from the physical gap between glyphs.
                    aligned = []
                    previous = None
                    for character in raw_characters:
                        gap = (
                            float(character["x0"]) - float(previous["x1"])
                            if previous is not None
                            else 0.0
                        )
                        previous_height = (
                            float(previous["bottom"]) - float(previous["top"])
                            if previous is not None
                            else 0.0
                        )
                        current_height = float(character["bottom"]) - float(character["top"])
                        threshold = max(
                            0.8,
                            min(previous_height, current_height) * 0.20,
                        )
                        aligned.append((character, gap > threshold))
                        previous = character

                for character, space_before in aligned:
                    value = str(character.get("text") or "")
                    fragments.append(
                        PdfTextFragment(
                            text=value,
                            bbox=(
                                float(character["x0"]),
                                float(character["top"]),
                                float(character["x1"]),
                                float(character["bottom"]),
                            ),
                            space_before=space_before,
                        )
                    )
                if line_text and fragments:
                    text_line_bytes += len(line_text.encode("utf-8"))
                    text_lines.append(
                        PdfTextLine(text=line_text, fragments=tuple(fragments))
                    )

            if max_text_bytes is not None and text_line_bytes > max_text_bytes:
                raise ValueError(
                    "PDF positioned text exceeds the remaining extracted-text byte budget."
                )

            regions: list[PdfTableRegion] = []
            table_bytes = 0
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
                normalised_rows = list(
                    self._coalesce_wrapped_bullet_rows(normalised_rows)
                )
                if not normalised_rows:
                    continue
                column_count = max(len(row) for row in normalised_rows)
                if column_count < 2 or len(normalised_rows) < 2:
                    continue
                if column_count > 256 or len(normalised_rows) > 20_000:
                    raise ValueError("PDF table exceeds the bounded row/column layout limits.")
                table_bytes += sum(
                    len(cell.encode("utf-8"))
                    for row in normalised_rows
                    for cell in row
                )
                regions.append(
                    PdfTableRegion(
                        rows=tuple(normalised_rows),
                        bbox=tuple(float(value) for value in table.bbox),
                    )
                )

            regions.sort(key=lambda item: (item.bbox[1], item.bbox[0], item.bbox[3], item.bbox[2]))
            if max_text_bytes is not None and table_bytes > max_text_bytes:
                raise ValueError(
                    "PDF table layout exceeds the remaining extracted-text byte budget."
                )
            return PdfPageLayout(
                page_number=page_number,
                tables=tuple(regions),
                text_lines=tuple(text_lines),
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
