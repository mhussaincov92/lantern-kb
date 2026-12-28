"""Independent, replaceable PDF layout and OCR adapter registries."""

from __future__ import annotations

from adapter_contracts import (
    AdapterContract,
    available_adapters as _available_adapters,
    get_adapter as _get_adapter,
    initialise_registry,
    register_adapter as _register_adapter,
)

from .base import (
    PdfLayoutAdapter,
    PdfLayoutSession,
    PdfOcrAdapter,
    PdfOcrResult,
    PdfOcrSession,
    PdfPageLayout,
    PdfTableRegion,
)
from .legacy_adapter import PypdfLegacyLayoutAdapter
from .pdfplumber_adapter import PdfPlumberTableAdapter
from .rapidocr_adapter import RapidOcrAdapter
from .ocr_dedup import deduplicate_ocr_text


_LAYOUT_CONTRACT = AdapterContract(
    pipeline="PDF layout",
    base_class=PdfLayoutAdapter,
    required_methods=("open_document",),
)
_OCR_CONTRACT = AdapterContract(
    pipeline="PDF OCR",
    base_class=PdfOcrAdapter,
    required_methods=("open_document",),
)
_LAYOUT_ADAPTERS: dict[str, PdfLayoutAdapter] = initialise_registry(
    (PdfPlumberTableAdapter, PypdfLegacyLayoutAdapter),
    _LAYOUT_CONTRACT,
)
# RapidOCR is a separately selected stage. Its runtime import is lazy,
# so native PDF table extraction has no hard dependency on OCR packages.
_OCR_ADAPTERS: dict[str, PdfOcrAdapter] = initialise_registry(
    (RapidOcrAdapter,),
    _OCR_CONTRACT,
)


def register_layout_adapter(adapter: PdfLayoutAdapter, *, replace: bool = False) -> None:
    """Register an optional native PDF layout adapter."""
    _register_adapter(_LAYOUT_ADAPTERS, adapter, _LAYOUT_CONTRACT, replace=replace)


def available_layout_adapters() -> tuple[str, ...]:
    return _available_adapters(_LAYOUT_ADAPTERS)


def get_layout_adapter(adapter_id: str) -> PdfLayoutAdapter:
    return _get_adapter(_LAYOUT_ADAPTERS, adapter_id, "PDF layout")


def register_ocr_adapter(adapter: PdfOcrAdapter, *, replace: bool = False) -> None:
    """Register a local/offline OCR stage independently of layout extraction."""
    _register_adapter(_OCR_ADAPTERS, adapter, _OCR_CONTRACT, replace=replace)


def available_ocr_adapters() -> tuple[str, ...]:
    return _available_adapters(_OCR_ADAPTERS)


def get_ocr_adapter(adapter_id: str) -> PdfOcrAdapter:
    return _get_adapter(_OCR_ADAPTERS, adapter_id, "PDF OCR")


__all__ = [
    "PdfLayoutAdapter",
    "PdfLayoutSession",
    "PdfOcrAdapter",
    "PdfOcrResult",
    "PdfOcrSession",
    "PdfPageLayout",
    "PdfTableRegion",
    "PdfPlumberTableAdapter",
    "PypdfLegacyLayoutAdapter",
    "RapidOcrAdapter",
    "available_layout_adapters",
    "available_ocr_adapters",
    "get_layout_adapter",
    "get_ocr_adapter",
    "deduplicate_ocr_text",
    "register_layout_adapter",
    "register_ocr_adapter",
]
