"""Bounded local/offline OCR for standalone raster images.

The RapidOCR engine is shared with the PDF path. Pillow decodes one frame at a
time; vector SVGs and format/extension mismatches are rejected rather than
silently sent through a different renderer.
"""
from __future__ import annotations

from dataclasses import dataclass
import logging
import math
from pathlib import Path
import time


_LOGGER = logging.getLogger(__name__)

IMAGE_OCR_FORMATS = {
    ".png": "PNG",
    ".jpg": "JPEG",
    ".jpeg": "JPEG",
    ".bmp": "BMP",
    ".tif": "TIFF",
    ".tiff": "TIFF",
    ".webp": "WEBP",
    ".gif": "GIF",
}

DEFAULT_MAX_SOURCE_BYTES = 16 * 1024 * 1024


@dataclass(frozen=True)
class ImageOcrResult:
    """OCR text and aggregate confidence for a standalone image file."""

    text: str
    mean_confidence: float | None
    engine: str
    frames_processed: int
    frames_total: int


def _recognize_frame(engine, image) -> tuple[str, tuple[float, ...]]:
    result = engine(image)
    raw_texts = getattr(result, "txts", None)
    texts = tuple(
        str(value).strip()
        for value in (() if raw_texts is None else raw_texts)
        if str(value).strip()
    )
    raw_score_values = getattr(result, "scores", None)
    raw_scores = []
    for value in (() if raw_score_values is None else raw_score_values):
        try:
            score = float(value)
        except (TypeError, ValueError, OverflowError):
            continue
        if math.isfinite(score) and 0.0 <= score <= 1.0:
            raw_scores.append(score)

    boxes = getattr(result, "boxes", None)
    if boxes is not None and len(boxes) == len(texts):
        scores = raw_scores if len(raw_scores) == len(texts) else [None] * len(texts)
        ordered = sorted(
            zip(texts, scores, boxes),
            key=lambda item: (
                float(min(point[1] for point in item[2])),
                float(min(point[0] for point in item[2])),
            ),
        )
        texts = tuple(item[0] for item in ordered)
        raw_scores = [
            float(item[1]) for item in ordered
            if item[1] is not None and math.isfinite(float(item[1]))
        ]
    elif len(raw_scores) != len(texts):
        raw_scores = []

    return "\n".join(texts).strip(), tuple(raw_scores)


def recognize_image_file(
    path: Path,
    *,
    language: str = "en",
    max_image_pixels: int = 12_000_000,
    max_frames: int = 10,
    max_source_bytes: int = DEFAULT_MAX_SOURCE_BYTES,
) -> ImageOcrResult:
    """Recognise an allowlisted image without retaining decoded frames.

    Animated GIFs and multi-page TIFFs are processed frame-by-frame up to the
    explicit frame limit. The original source file is never modified.
    """
    source_path = Path(path)
    extension = source_path.suffix.casefold()
    expected_format = IMAGE_OCR_FORMATS.get(extension)
    if expected_format is None:
        raise ValueError(
            "Standalone image OCR supports PNG, JPEG, BMP, TIFF, WebP and GIF; "
            "vector and unapproved formats are not rasterised."
        )
    if not isinstance(language, str) or not language.strip() or len(language) > 24:
        raise ValueError("Image OCR language must be a non-empty short language code.")
    if (
        isinstance(max_image_pixels, bool)
        or not isinstance(max_image_pixels, int)
        or not 1_000_000 <= max_image_pixels <= 20_000_000
    ):
        raise ValueError("Image OCR max_image_pixels must be an integer from 1000000 to 20000000.")
    if (
        isinstance(max_frames, bool)
        or not isinstance(max_frames, int)
        or not 1 <= max_frames <= 20
    ):
        raise ValueError("Image OCR max_frames must be an integer from 1 to 20.")
    if (
        isinstance(max_source_bytes, bool)
        or not isinstance(max_source_bytes, int)
        or not 1 <= max_source_bytes <= 64 * 1024 * 1024
    ):
        raise ValueError("Image OCR max_source_bytes must be an integer from 1 to 67108864.")
    if not source_path.is_file():
        raise ValueError("Standalone image source is not a regular file.")
    source_size = source_path.stat().st_size
    if source_size <= 0:
        raise ValueError("Standalone image source is empty.")
    if source_size > max_source_bytes:
        raise ValueError(
            f"Standalone image source exceeds the {max_source_bytes:,}-byte OCR limit."
        )

    try:
        from PIL import Image
    except Exception as exc:  # pragma: no cover - depends on optional image runtime
        raise RuntimeError("Local image OCR is unavailable because Pillow could not be loaded.") from exc

    started = time.perf_counter()
    frame_texts: list[str] = []
    confidences: list[float] = []
    frames_processed = 0

    try:
        with Image.open(source_path) as source:
            actual_format = str(getattr(source, "format", "") or "").upper()
            if actual_format != expected_format:
                raise ValueError(
                    f"Image content format {actual_format or 'unknown'} does not match "
                    f"the .{expected_format.lower()} file extension."
                )

            frames_total = int(getattr(source, "n_frames", 1) or 1)
            if frames_total < 1:
                raise ValueError("Standalone image contains no readable frames.")
            first_width, first_height = source.size
            if (
                first_width <= 0
                or first_height <= 0
                or first_width * first_height > max_image_pixels
            ):
                raise ValueError(
                    f"Image frame 1 exceeds the {max_image_pixels:,}-pixel safety limit."
                )

            # Validate the source before loading native OCR models or ONNX.
            from pdf_ocr import _ENGINE_LOCK, _load_rapid_ocr
            engine = _load_rapid_ocr(language.strip().lower())

            for frame_index in range(min(frames_total, max_frames)):
                source.seek(frame_index)
                width, height = source.size
                if (
                    width <= 0
                    or height <= 0
                    or width * height > max_image_pixels
                ):
                    raise ValueError(
                        f"Image frame {frame_index + 1} exceeds the "
                        f"{max_image_pixels:,}-pixel safety limit."
                    )

                frame = None
                try:
                    frame = source.convert("RGB")
                    with _ENGINE_LOCK:
                        recognised, frame_scores = _recognize_frame(engine, frame)
                    if recognised:
                        frame_texts.append(
                            recognised if frames_total == 1
                            else f"Frame {frame_index + 1}:\n{recognised}"
                        )
                    confidences.extend(frame_scores)
                    frames_processed += 1
                finally:
                    if frame is not None:
                        frame.close()

    except (ValueError, RuntimeError):
        raise
    except Exception as exc:
        raise RuntimeError(
            f"Local image OCR failed ({type(exc).__name__}); the source image was not changed."
        ) from exc

    recognised_text = "\n\n".join(frame_texts).strip()
    confidence = (
        sum(confidences) / len(confidences)
        if confidences
        else None
    )
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    _LOGGER.info(
        "Image OCR completed: file=%s frames=%d/%d elapsed_ms=%.2f mean_confidence=%s",
        source_path.name,
        frames_processed,
        frames_total,
        elapsed_ms,
        "n/a" if confidence is None else f"{confidence:.3f}",
    )
    return ImageOcrResult(
        text=recognised_text,
        mean_confidence=confidence,
        engine="RapidOCR",
        frames_processed=frames_processed,
        frames_total=frames_total,
    )


__all__ = [
    "DEFAULT_MAX_SOURCE_BYTES",
    "IMAGE_OCR_FORMATS",
    "ImageOcrResult",
    "recognize_image_file",
]
