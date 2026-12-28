"""Selectable legacy native-text layout path (pypdf aligned-row heuristic)."""

from __future__ import annotations

from pathlib import Path

from .base import PdfLayoutAdapter, PdfLayoutSession, PdfPageLayout


class _LegacyLayoutSession(PdfLayoutSession):
    def extract_page(self, page_number: int, *, max_text_bytes: int | None = None) -> PdfPageLayout:
        return PdfPageLayout(page_number=page_number)

    def close(self) -> None:
        return None


class PypdfLegacyLayoutAdapter(PdfLayoutAdapter):
    adapter_id = "pypdf_legacy"
    display_name = "Legacy pypdf aligned-row heuristic"
    adapter_version = "1"

    def open_document(self, path: Path) -> PdfLayoutSession:
        return _LegacyLayoutSession()


__all__ = ["PypdfLegacyLayoutAdapter"]
