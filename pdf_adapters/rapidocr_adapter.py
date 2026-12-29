"""Optional bridge to the separate local PDF OCR implementation.

This adapter imports the OCR runtime lazily. Native table extraction can be
installed and used without RapidOCR, ONNX Runtime or a page renderer. When the
separate pdf_ocr module is present, it can be selected without changing the
structured extraction pipeline.
"""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from .base import PdfOcrAdapter, PdfOcrResult, PdfOcrSession


def _optional_distribution_version(distribution: str) -> str:
    try:
        return version(distribution)
    except PackageNotFoundError:  # pragma: no cover - optional dependency metadata
        return "not-installed"


_RUNTIME_VERSIONS = (
    f"rapidocr={_optional_distribution_version('rapidocr')}",
    f"onnxruntime={_optional_distribution_version('onnxruntime')}",
    f"pypdfium2={_optional_distribution_version('pypdfium2')}",
    f"opencv-python-headless={_optional_distribution_version('opencv-python-headless')}",
)
_RAPIDOCR_VERSION = ";".join(_RUNTIME_VERSIONS)


class _RapidOcrSession(PdfOcrSession):
    def __init__(self, session) -> None:
        self._session = session
        self._closed = False

    def recognize_page(self, page_number: int) -> PdfOcrResult:
        if self._closed:
            raise RuntimeError("PDF OCR session is closed.")
        result = self._session.recognize_page(page_number)
        return PdfOcrResult(
            text=result.text,
            mean_confidence=result.mean_confidence,
            engine=result.engine,
            corrections=getattr(result, "corrections", ()),
        )

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        close = getattr(self._session, "close", None)
        if callable(close):
            close()

    def __del__(self) -> None:  # pragma: no cover - defensive cleanup on exceptions
        self.close()


class RapidOcrAdapter(PdfOcrAdapter):
    """Adapt the optional pdf_ocr.PdfOcrSession to the PDF adapter contract."""

    adapter_id = "rapidocr"
    display_name = "RapidOCR local/offline PDF OCR"
    adapter_version = _RAPIDOCR_VERSION

    def open_document(
        self,
        path: Path,
        *,
        language: str,
        dpi: int,
        max_page_pixels: int,
    ) -> PdfOcrSession:
        try:
            from pdf_ocr import PdfOcrSession as LocalPdfOcrSession
        except ImportError as exc:
            raise RuntimeError(
                "The RapidOCR adapter is selected, but the optional local "
                "pdf_ocr runtime is not installed in this build."
            ) from exc

        session = LocalPdfOcrSession(
            path,
            language=language,
            dpi=dpi,
            max_page_pixels=max_page_pixels,
        )
        return _RapidOcrSession(session)


__all__ = ["RapidOcrAdapter"]
