"""Bounded, offline PDF page rendering and OCR for LanternKB.

PDF text extraction remains native-first. This module is only used for pages
that need OCR. It deliberately avoids OCR visualisation helpers, font downloads,
temporary image files, and cloud services.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import math
from pathlib import Path
import threading


DEFAULT_DPI = 220
DEFAULT_MAX_PAGE_PIXELS = 12_000_000
ENGINE_NAME = "RapidOCR"
_ENGINE_LOCK = threading.RLock()


@dataclass(frozen=True)
class OcrPageResult:
    """Recognised text and confidence for one one-based PDF page."""

    text: str
    mean_confidence: float | None
    engine: str = ENGINE_NAME


@lru_cache(maxsize=4)
def _load_rapid_ocr(language: str):
    """Load one local RapidOCR model set per language.

    RapidOCR 3.10 packages its default small detection, orientation and
    recognition models inside the wheel. The selected PP-OCRv6 small routes
    include English and avoid first-run model downloads.
    """
    try:
        import onnxruntime  # noqa: F401 - fail early with a useful diagnostic
        import rapidocr
        from rapidocr import RapidOCR
    except Exception as exc:  # pragma: no cover - depends on installed runtime
        raise RuntimeError(
            "Local PDF OCR is unavailable because RapidOCR or ONNX Runtime "
            "could not be loaded."
        ) from exc

    # Do not allow RapidOCR's model resolver to fetch model files at runtime.
    # The wheel and PyInstaller build must contain these files; a missing model
    # is a packaging error, not a reason to make an outbound network request.
    model_root = Path(rapidocr.__file__).resolve().parent / "models"
    required_models = (
        "PP-OCRv6_det_small.onnx",
        "ch_ppocr_mobile_v2.0_cls_mobile.onnx",
        "PP-OCRv6_rec_small.onnx",
    )
    missing = [name for name in required_models if not (model_root / name).is_file()]
    if missing:
        raise RuntimeError(
            "Local PDF OCR is unavailable because bundled model files are missing: "
            + ", ".join(missing)
            + ". No model download was attempted."
        )

    try:
        return RapidOCR(
            params={
                "Global.model_root_dir": str(model_root),
                "Det.lang_type": language,
                "Det.model_type": "small",
                "Det.ocr_version": "PP-OCRv6",
                "Rec.lang_type": language,
                "Rec.model_type": "small",
                "Rec.ocr_version": "PP-OCRv6",
            }
        )
    except Exception as exc:  # pragma: no cover - packaged model/runtime failure
        raise RuntimeError(
            "Local PDF OCR could not initialise its bundled recognition models."
        ) from exc


class PdfOcrSession:
    """Render and recognise individual pages without retaining page bitmaps."""

    def __init__(
        self,
        path: Path,
        *,
        language: str = "en",
        dpi: int = DEFAULT_DPI,
        max_page_pixels: int = DEFAULT_MAX_PAGE_PIXELS,
    ) -> None:
        self.path = Path(path)
        self.language = str(language or "en").strip().lower()
        if not self.language or len(self.language) > 24:
            raise ValueError("PDF OCR language must be a short language code.")
        if isinstance(dpi, bool) or not isinstance(dpi, int) or not 96 <= dpi <= 300:
            raise ValueError("PDF OCR DPI must be an integer from 96 to 300.")
        if (
            isinstance(max_page_pixels, bool)
            or not isinstance(max_page_pixels, int)
            or not 1_000_000 <= max_page_pixels <= 20_000_000
        ):
            raise ValueError(
                "PDF OCR max_page_pixels must be an integer from 1000000 to 20000000."
            )

        try:
            import pypdfium2 as pdfium
        except Exception as exc:  # pragma: no cover - depends on installed runtime
            raise RuntimeError(
                "Local PDF OCR is unavailable because the bundled PDF renderer "
                "could not be loaded."
            ) from exc

        self._pdfium = pdfium
        self._dpi = dpi
        self._max_page_pixels = max_page_pixels
        self._document = None
        try:
            self._document = pdfium.PdfDocument(str(self.path))
        except Exception as exc:
            raise RuntimeError(
                f"PDF page renderer could not open the document ({type(exc).__name__})."
            ) from exc
        try:
            self._engine = _load_rapid_ocr(self.language)
        except Exception:
            close = getattr(self._document, "close", None)
            if callable(close):
                close()
            self._document = None
            raise

    def recognize_page(self, page_number: int) -> OcrPageResult:
        """Recognise one page; page_number is one-based."""
        if (
            isinstance(page_number, bool)
            or not isinstance(page_number, int)
            or page_number < 1
            or page_number > len(self._document)
        ):
            raise ValueError("PDF OCR page number is outside the document.")

        page = None
        bitmap = None
        source_image = None
        image = None
        try:
            page = self._document[page_number - 1]
            width, height = page.get_size()
            if (
                not math.isfinite(width)
                or not math.isfinite(height)
                or width <= 0
                or height <= 0
            ):
                raise ValueError("PDF page has invalid dimensions.")

            points_area = width * height
            pixel_scale = math.sqrt(self._max_page_pixels / points_area)
            scale = min(self._dpi / 72.0, pixel_scale, 6000.0 / max(width, height))
            if not math.isfinite(scale) or scale <= 0:
                raise ValueError("PDF page cannot be rendered within the OCR limits.")

            bitmap = page.render(scale=scale, rotation=0)
            source_image = bitmap.to_pil()
            image = source_image.convert("RGB")

            with _ENGINE_LOCK:
                result = self._engine(image)

            texts = tuple(
                str(value).strip()
                for value in (getattr(result, "txts", None) or ())
                if str(value).strip()
            )
            score_values = []
            for value in (getattr(result, "scores", None) or ()):
                try:
                    score = float(value)
                except (TypeError, ValueError, OverflowError):
                    continue
                if math.isfinite(score):
                    score_values.append(score)
            scores = tuple(score_values)

            boxes = getattr(result, "boxes", None)
            if boxes is not None and len(boxes) == len(texts):
                # RapidOCR returns one box per recognised line. Sort by the
                # top edge and then left edge to keep deterministic page order.
                ordered = sorted(
                    zip(texts, scores if len(scores) == len(texts) else (None,) * len(texts), boxes),
                    key=lambda item: (
                        float(min(point[1] for point in item[2])),
                        float(min(point[0] for point in item[2])),
                    ),
                )
                ordered_texts = [item[0] for item in ordered]
                ordered_scores = [
                    item[1] for item in ordered
                    if item[1] is not None and math.isfinite(float(item[1]))
                ]
            else:
                ordered_texts = list(texts)
                ordered_scores = list(scores) if len(scores) == len(texts) else []

            recognised = "\n".join(ordered_texts).strip()
            confidence = (
                sum(ordered_scores) / len(ordered_scores)
                if ordered_scores
                else None
            )
            return OcrPageResult(recognised, confidence)
        except Exception as exc:
            if isinstance(exc, (ValueError, RuntimeError)):
                raise
            raise RuntimeError(
                f"Local PDF OCR failed on page {page_number} ({type(exc).__name__})."
            ) from exc
        finally:
            for resource in (image, source_image, bitmap, page):
                close = getattr(resource, "close", None)
                if callable(close):
                    try:
                        close()
                    except Exception:
                        pass

    def close(self) -> None:
        """Release the PDFium document and its native resources."""
        close = getattr(self._document, "close", None)
        if callable(close):
            close()
        self._document = None

    def __enter__(self) -> "PdfOcrSession":
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        self.close()


__all__ = [
    "DEFAULT_DPI",
    "DEFAULT_MAX_PAGE_PIXELS",
    "ENGINE_NAME",
    "OcrPageResult",
    "PdfOcrSession",
]
