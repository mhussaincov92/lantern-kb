"""Bounded, offline PDF page rendering and OCR for LanternKB.

PDF text extraction remains native-first. This module is only used for pages
that need OCR. It deliberately avoids OCR visualisation helpers, font downloads,
temporary image files, and cloud services.

Frozen builds embed the three verified ONNX models in Python bytecode and pass
their bytes directly to ONNX Runtime. No standalone model files are extracted.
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

_MODEL_COMPONENTS = {
    "Det": "PP-OCRv6_det_small.onnx",
    "Cls": "ch_ppocr_mobile_v2.0_cls_mobile.onnx",
    "Rec": "PP-OCRv6_rec_small.onnx",
}


@dataclass(frozen=True)
class OcrPageResult:
    """Recognised text and confidence for one one-based PDF page."""

    text: str
    mean_confidence: float | None
    engine: str = ENGINE_NAME


def _load_embedded_model_bytes() -> dict[str, bytes] | None:
    """Return the build-generated in-memory model bundle, when present.

    The bundle is a generated Python module in the PyInstaller PYZ archive.
    Importing that module reads model bytes from the executable's code archive;
    it does not unpack ONNX files into the temporary application directory.
    A normal editable Python installation can instead use the model files
    already supplied by the RapidOCR wheel.
    """
    try:
        from lantern_kb_ocr_models import load_models
    except ModuleNotFoundError as exc:
        if exc.name != "lantern_kb_ocr_models":
            raise
        return None

    models = load_models()
    missing = [name for name in _MODEL_COMPONENTS.values() if name not in models]
    if missing:
        raise RuntimeError(
            "The embedded PDF OCR model bundle is incomplete: "
            + ", ".join(missing)
        )
    if any(not isinstance(models[name], bytes) or not models[name] for name in _MODEL_COMPONENTS.values()):
        raise RuntimeError("The embedded PDF OCR model bundle contains invalid data.")
    return models


def _create_in_memory_rapid_ocr(RapidOCR, onnxruntime, language, model_bytes):
    """Create RapidOCR using ONNX Runtime sessions from embedded model bytes."""
    try:
        from omegaconf import flag_override, open_dict

        engine = RapidOCR(
            params={
                "Det.lang_type": language,
                "Det.model_type": "small",
                "Det.ocr_version": "PP-OCRv6",
                "Rec.lang_type": language,
                "Rec.model_type": "small",
                "Rec.ocr_version": "PP-OCRv6",
            }
        )

        # RapidOCR's ONNX adapter officially accepts an existing
        # onnxruntime.InferenceSession through each component's "session"
        # setting. ONNX Runtime accepts serialized model bytes directly.
        with flag_override(engine.cfg, "allow_objects", True):
            for component, model_name in _MODEL_COMPONENTS.items():
                session = onnxruntime.InferenceSession(
                    model_bytes[model_name],
                    providers=["CPUExecutionProvider"],
                )
                component_cfg = getattr(engine.cfg, component)
                with open_dict(component_cfg):
                    component_cfg.session = session

        return engine
    except Exception as exc:
        raise RuntimeError(
            "Local PDF OCR could not initialise its embedded in-memory models."
        ) from exc


@lru_cache(maxsize=4)
def _load_rapid_ocr(language: str):
    """Load one local RapidOCR model set per language without network access."""
    try:
        import onnxruntime
        import rapidocr
        from rapidocr import RapidOCR
    except Exception as exc:  # pragma: no cover - depends on installed runtime
        raise RuntimeError(
            "Local PDF OCR is unavailable because RapidOCR or ONNX Runtime "
            "could not be loaded."
        ) from exc

    # Frozen builds provide this module from the executable's Python archive.
    # Each session receives model bytes directly; no model file is written.
    embedded_models = _load_embedded_model_bytes()
    if embedded_models is not None:
        return _create_in_memory_rapid_ocr(
            RapidOCR, onnxruntime, language, embedded_models
        )

    # Editable Python installs use the three model files supplied by the
    # RapidOCR wheel. Missing files are a setup error, never a reason to fetch
    # model data from the internet at application runtime.
    model_root = Path(rapidocr.__file__).resolve().parent / "models"
    missing = [
        name for name in _MODEL_COMPONENTS.values()
        if not (model_root / name).is_file()
    ]
    if missing:
        raise RuntimeError(
            "Local PDF OCR is unavailable because its installed model files "
            "are missing: " + ", ".join(missing) + ". No model download was attempted."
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
            "Local PDF OCR could not initialise its installed recognition models."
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
