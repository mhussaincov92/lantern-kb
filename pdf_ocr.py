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
import hashlib
import logging
import math
from pathlib import Path
import threading
import time


DEFAULT_DPI = 220
DEFAULT_MAX_PAGE_PIXELS = 12_000_000
ENGINE_NAME = "RapidOCR"
_ENGINE_LOCK = threading.RLock()
_LOGGER = logging.getLogger(__name__)

_MODEL_COMPONENTS = {
    "Det": "PP-OCRv6_det_small.onnx",
    "Cls": "ch_ppocr_mobile_v2.0_cls_mobile.onnx",
    "Rec": "PP-OCRv6_rec_small.onnx",
}

_MODEL_SHA256 = {
    "PP-OCRv6_det_small.onnx": "090f04abcd9d9a7498bc4ebf677e4cb9bdce1fe4197ddb7e529f1ef44e1ff94f",
    "ch_ppocr_mobile_v2.0_cls_mobile.onnx": "e47acedf663230f8863ff1ab0e64dd2d82b838fceb5957146dab185a89d6215c",
    "PP-OCRv6_rec_small.onnx": "6f327246b50388f3c176ae304bd95767ea6dc0c9ae92153ef8cbe210b3c14884",
}


def _verify_model_bundle(models: dict[str, bytes]) -> None:
    """Validate all required model bytes before they reach ONNX Runtime."""
    missing = [name for name in _MODEL_COMPONENTS.values() if name not in models]
    if missing:
        raise RuntimeError(
            "The PDF OCR model bundle is incomplete: " + ", ".join(missing)
        )

    for filename, expected_hash in _MODEL_SHA256.items():
        model = models[filename]
        if not isinstance(model, bytes) or not model:
            raise RuntimeError(f"The PDF OCR model is empty or invalid: {filename}")
        actual_hash = hashlib.sha256(model).hexdigest()
        if actual_hash != expected_hash:
            raise RuntimeError(
                f"The PDF OCR model failed its SHA-256 integrity check: {filename}"
            )


@dataclass(frozen=True)
class OcrPageResult:
    """Recognised text, confidence and applied page corrections."""

    text: str
    mean_confidence: float | None
    engine: str = ENGINE_NAME
    corrections: tuple[str, ...] = ()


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
    _verify_model_bundle(models)
    return models


def _create_in_memory_rapid_ocr(RapidOCR, onnxruntime, language, model_bytes):
    """Create RapidOCR using ONNX Runtime sessions from embedded model bytes."""
    try:
        from omegaconf import flag_override, open_dict

        engine = RapidOCR(
            # RapidOCR's bundled config already selects PP-OCRv6 small
            # for detection/recognition and PP-OCRv4 mobile for orientation.
            # Only language fields are runtime overrides: RapidOCR expects
            # Enum values for model_type/ocr_version in its params API.
            params={
                "Det.lang_type": language,
                "Rec.lang_type": language,
                # Keep the built-in line classifier explicitly enabled. It
                # corrects upside-down 180-degree text lines; 90-degree regions
                # are handled separately by the bounded crop recovery below.
                "Global.use_cls": True,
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

    # Editable Python installs read the same pinned wheel models into memory
    # and construct ONNX sessions directly. This deliberately bypasses
    # RapidOCR's ordinary model resolver, so it cannot initiate a download.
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

    model_bytes = {
        name: (model_root / name).read_bytes()
        for name in _MODEL_COMPONENTS.values()
    }
    _verify_model_bundle(model_bytes)
    return _create_in_memory_rapid_ocr(
        RapidOCR, onnxruntime, language, model_bytes
    )


def _ocr_payload(result):
    """Return text, valid scores and boxes from one RapidOCR result."""
    raw_texts = getattr(result, "txts", None)
    texts = tuple(
        str(value).strip()
        for value in (() if raw_texts is None else raw_texts)
        if str(value).strip()
    )
    raw_scores = []
    for value in (getattr(result, "scores", None) or ()):
        try:
            score = float(value)
        except (TypeError, ValueError, OverflowError):
            continue
        if math.isfinite(score) and 0.0 <= score <= 1.0:
            raw_scores.append(score)
    if len(raw_scores) != len(texts):
        raw_scores = []
    boxes = getattr(result, "boxes", None)
    return texts, tuple(raw_scores), boxes


def _vertical_text_region(boxes, image_size: tuple[int, int]):
    """Find a compact cluster of OCR boxes whose text direction is vertical."""
    image_width, image_height = image_size
    if boxes is None or len(boxes) == 0 or image_width <= 0 or image_height <= 0:
        return None

    rectangles = []
    for box in boxes:
        try:
            points = tuple((float(point[0]), float(point[1])) for point in box)
            if len(points) < 4 or not all(
                math.isfinite(value) for point in points for value in point
            ):
                continue
            left = max(0, int(math.floor(min(point[0] for point in points))))
            top = max(0, int(math.floor(min(point[1] for point in points))))
            right = min(image_width, int(math.ceil(max(point[0] for point in points))))
            bottom = min(image_height, int(math.ceil(max(point[1] for point in points))))
            width = right - left
            height = bottom - top
            if width >= 6 and height >= 14 and height >= width * 1.45:
                rectangles.append((left, top, right, bottom))
        except (TypeError, ValueError, IndexError, OverflowError):
            continue

    if len(rectangles) < 3:
        return None

    left = min(item[0] for item in rectangles)
    top = min(item[1] for item in rectangles)
    right = max(item[2] for item in rectangles)
    bottom = max(item[3] for item in rectangles)
    region_width = right - left
    region_height = bottom - top
    region_area = region_width * region_height
    page_area = image_width * image_height
    if (
        region_width < 24
        or region_height < 48
        or page_area <= 0
        or region_area > page_area * 0.65
    ):
        return None

    # A small safety margin keeps punctuation and descenders at the crop edge.
    margin = max(8, min(32, int(round(min(region_width, region_height) * 0.025))))
    return (
        max(0, left - margin),
        max(0, top - margin),
        min(image_width, right + margin),
        min(image_height, bottom + margin),
    )


def _ocr_quality(texts: tuple[str, ...], scores: tuple[float, ...]) -> float:
    """Prefer useful recognised characters with confidence, not raw box count."""
    quality = 0.0
    for index, text in enumerate(texts):
        character_count = sum(character.isalnum() for character in text)
        if character_count < 1:
            continue
        confidence = scores[index] if index < len(scores) else 0.5
        quality += character_count * confidence
    return quality


def _ordered_ocr_text(texts, scores, boxes, image_size=None):
    """Rebuild reading order from text-box geometry, not tiny top-edge offsets.

    Two/three dense prose columns are read top-to-bottom within each column.
    Pages with more columns (tables/forms) are read row-by-row, grouping boxes
    whose vertical positions overlap within a small tolerance. Short dashboard
    tiles stay row-oriented rather than being mistaken for prose columns.
    """
    if boxes is None or len(boxes) != len(texts) or not texts:
        return list(texts), list(scores), None

    paired_scores = scores if len(scores) == len(texts) else (None,) * len(texts)
    records = []
    for index, (text, score, box) in enumerate(zip(texts, paired_scores, boxes)):
        try:
            points = tuple((float(point[0]), float(point[1])) for point in box)
            if len(points) < 4 or not all(
                math.isfinite(value) for point in points for value in point
            ):
                return list(texts), list(scores), None
            left = min(point[0] for point in points)
            top = min(point[1] for point in points)
            right = max(point[0] for point in points)
            bottom = max(point[1] for point in points)
            height = bottom - top
            if height <= 0 or right <= left:
                return list(texts), list(scores), None
        except (TypeError, ValueError, IndexError, OverflowError):
            return list(texts), list(scores), None

        records.append({
            "index": index,
            "text": str(text),
            "score": score,
            "left": left,
            "top": top,
            "center_y": (top + bottom) / 2.0,
            "height": height,
            "characters": sum(character.isalnum() for character in str(text)),
        })

    heights = sorted(item["height"] for item in records)
    middle = len(heights) // 2
    median_height = (
        heights[middle] if len(heights) % 2
        else (heights[middle - 1] + heights[middle]) / 2.0
    )
    page_width = (
        float(image_size[0])
        if image_size is not None and len(image_size) >= 1
        else 0.0
    )
    # OCR engines often split a list marker/bullet from its indented paragraph.
    # Allow a few text-line heights of horizontal variation inside one panel,
    # while keeping the gap far smaller than the space between real columns.
    column_gap = max(18.0, median_height * 2.5, page_width * 0.012)

    # Group line boxes by their left edge. Real prose columns tend to share a
    # stable left margin even when the line lengths (and box centres) vary.
    column_groups = []
    for item in sorted(records, key=lambda value: (value["left"], value["center_y"])):
        if not column_groups:
            column_groups.append([item])
            continue
        previous_lefts = sorted(value["left"] for value in column_groups[-1])
        group_middle = len(previous_lefts) // 2
        median_left = (
            previous_lefts[group_middle] if len(previous_lefts) % 2
            else (previous_lefts[group_middle - 1] + previous_lefts[group_middle]) / 2.0
        )
        if item["left"] - median_left > column_gap:
            column_groups.append([item])
        else:
            column_groups[-1].append(item)

    ordered = []
    mode = "rows"
    median_characters = sorted(
        item["characters"] for item in records
    )[len(records) // 2]

    # A genuine prose column usually contains several text lines. OCR can
    # detach one short bullet/number/side-label at a different left edge,
    # creating an extra singleton group. Do not let one or two such fragments
    # veto an otherwise clear two/three-column layout. Attach each small group
    # to its nearest substantial column, then sort that column by vertical
    # position. Dense tables still have many substantial groups and remain
    # on the row-major path.
    substantial_groups = [
        group for group in column_groups if len(group) >= 5
    ]
    detached_groups = [
        group for group in column_groups if len(group) < 5
    ]

    def median_group_left(group):
        lefts = sorted(item["left"] for item in group)
        middle = len(lefts) // 2
        if len(lefts) % 2:
            return lefts[middle]
        return (lefts[middle - 1] + lefts[middle]) / 2.0

    column_major = (
        2 <= len(substantial_groups) <= 3
        and len(detached_groups) <= 2
        and median_characters >= 12
    )
    reading_columns = [list(group) for group in substantial_groups]
    if column_major:
        for detached in detached_groups:
            detached_left = median_group_left(detached)
            nearest_column = min(
                range(len(reading_columns)),
                key=lambda index: abs(
                    median_group_left(reading_columns[index]) - detached_left
                ),
            )
            reading_columns[nearest_column].extend(detached)

    if len(column_groups) > 1:
        _LOGGER.info(
            "OCR reading-order geometry: boxes=%d groups=%d group_sizes=%s "
            "column_groups=%d detached_groups=%s column_lefts=%s "
            "median_chars=%d column_major=%s",
            len(records),
            len(column_groups),
            tuple(len(group) for group in column_groups),
            len(substantial_groups),
            tuple(len(group) for group in detached_groups),
            tuple(round(median_group_left(group), 1) for group in column_groups),
            median_characters,
            column_major,
        )
    if column_major:
        mode = "columns"
        for group in reading_columns:
            ordered.extend(sorted(
                group,
                key=lambda item: (item["center_y"], item["left"]),
            ))
    else:
        # Cluster nearly level text boxes into the same visual row before
        # sorting left-to-right. This is important for wide tables: their
        # cells rarely share an identical top coordinate.
        row_tolerance = max(3.0, median_height * 0.65)
        rows = []
        for item in sorted(records, key=lambda value: value["center_y"]):
            matching_row = None
            matching_distance = None
            for row in rows:
                distance = abs(item["center_y"] - row["center_y"])
                if distance <= row_tolerance and (
                    matching_distance is None or distance < matching_distance
                ):
                    matching_row = row
                    matching_distance = distance
            if matching_row is None:
                rows.append({"center_y": item["center_y"], "items": [item]})
            else:
                matching_row["items"].append(item)
                matching_row["center_y"] = sum(
                    value["center_y"] for value in matching_row["items"]
                ) / len(matching_row["items"])
        for row in sorted(rows, key=lambda value: value["center_y"]):
            ordered.extend(sorted(row["items"], key=lambda item: item["left"]))

    ordered_indices = [item["index"] for item in ordered]
    original_indices = list(range(len(records)))
    adjustment = None
    if ordered_indices != original_indices and len(column_groups) > 1:
        reported_group_count = (
            len(reading_columns) if mode == "columns" else len(column_groups)
        )
        adjustment = f"reading_order_{mode}_{reported_group_count}"

    ordered_texts = [item["text"] for item in ordered]
    ordered_scores = [
        float(item["score"]) for item in ordered
        if item["score"] is not None and math.isfinite(float(item["score"]))
    ]
    return ordered_texts, ordered_scores, adjustment


def _recognise_page_image(engine, image):
    """Recognise a page and selectively recover compact 90-degree text regions.

    RapidOCR's line classifier handles 0/180 degrees. For a sideways table,
    detector geometry identifies tall text boxes; only their combined crop is
    re-run at 90 and 270 degrees. If a candidate is reasonably comparable in
    confidence-weighted character yield, it replaces the baseline vertical
    lines. This improves both recognition and table reading order without
    duplicating or reordering the page's upright text.
    """
    base_result = engine(image)
    texts, scores, boxes = _ocr_payload(base_result)
    ordered_texts, ordered_scores, order_correction = _ordered_ocr_text(
        texts, scores, boxes, image.size
    )
    corrections: list[str] = []
    if order_correction is not None:
        corrections.append(order_correction)
    confidence_values = list(ordered_scores)

    bounds = _vertical_text_region(boxes, image.size) if boxes is not None else None
    if bounds is not None:
        vertical_indices = []
        for index, box in enumerate(boxes):
            try:
                width = max(float(point[0]) for point in box) - min(
                    float(point[0]) for point in box
                )
                height = max(float(point[1]) for point in box) - min(
                    float(point[1]) for point in box
                )
            except (TypeError, ValueError, IndexError):
                continue
            if width >= 6 and height >= width * 1.45:
                vertical_indices.append(index)

        baseline_vertical_texts = tuple(texts[index] for index in vertical_indices)
        baseline_vertical_scores = tuple(
            scores[index] for index in vertical_indices if index < len(scores)
        )
        baseline_quality = _ocr_quality(
            baseline_vertical_texts, baseline_vertical_scores
        )
        baseline_character_count = sum(
            character.isalnum()
            for text in baseline_vertical_texts
            for character in text
        )

        best_candidate = None
        region = image.crop(bounds)
        try:
            for rotation in (90, 270):
                rotated = None
                try:
                    rotated = region.rotate(rotation, expand=True)
                    candidate_result = engine(rotated)
                    candidate_texts, candidate_scores, candidate_boxes = _ocr_payload(
                        candidate_result
                    )
                    (
                        candidate_texts,
                        candidate_scores,
                        candidate_order_correction,
                    ) = _ordered_ocr_text(
                        candidate_texts,
                        candidate_scores,
                        candidate_boxes,
                        rotated.size,
                    )
                    candidate_quality = _ocr_quality(
                        candidate_texts, candidate_scores
                    )
                    candidate_character_count = sum(
                        character.isalnum()
                        for text in candidate_texts
                        for character in text
                    )
                    if candidate_quality > (
                        best_candidate[0] if best_candidate else 0.0
                    ):
                        best_candidate = (
                            candidate_quality,
                            candidate_character_count,
                            rotation,
                            candidate_texts,
                            candidate_scores,
                            candidate_order_correction,
                        )
                finally:
                    if rotated is not None:
                        rotated.close()
        finally:
            region.close()

        if best_candidate is not None:
            (
                candidate_quality,
                candidate_character_count,
                rotation,
                candidate_texts,
                candidate_scores,
                candidate_order_correction,
            ) = best_candidate
            candidate_lines = [line.strip() for line in candidate_texts if line.strip()]

            # Do not demand a large percentage increase: the baseline may
            # already have recognised most of a sideways line while losing a
            # critical final digit or unit. A compact, coherent vertical
            # cluster plus comparable output is enough to prefer the crop.
            minimum_quality = max(8.0, baseline_quality * 0.85)
            minimum_characters = max(
                8,
                int(math.ceil(baseline_character_count * 0.80)),
            )
            if (
                candidate_quality >= minimum_quality
                and candidate_character_count >= minimum_characters
                and candidate_lines
            ):
                # Remove precisely the baseline detections whose boxes were
                # inside the vertical cluster, keeping upright page text.
                remaining_vertical = list(baseline_vertical_texts)
                filtered_texts = []
                for line in ordered_texts:
                    match_index = next(
                        (
                            index for index, vertical_line in enumerate(remaining_vertical)
                            if line == vertical_line
                        ),
                        None,
                    )
                    if match_index is None:
                        filtered_texts.append(line)
                    else:
                        remaining_vertical.pop(match_index)

                # A crop can include a few pixels of neighbouring upright
                # prose. Avoid adding an exact duplicate of a retained line.
                retained_normalised = {
                    "".join(character.casefold() for character in line if character.isalnum())
                    for line in filtered_texts
                }
                replacement_lines = [
                    line for line in candidate_lines
                    if "".join(
                        character.casefold() for character in line
                        if character.isalnum()
                    ) not in retained_normalised
                ]
                if replacement_lines:
                    ordered_texts = [*filtered_texts, *replacement_lines]
                    confidence_values.extend(candidate_scores)
                    corrections.append(f"vertical_region_rotation_{rotation}")
                    if candidate_order_correction is not None:
                        corrections.append(
                            f"vertical_region_{candidate_order_correction}"
                        )

    recognised = "\n".join(ordered_texts).strip()
    confidence = (
        sum(confidence_values) / len(confidence_values)
        if confidence_values
        else None
    )
    return recognised, confidence, tuple(corrections)


class PdfOcrSession:
    """Render and recognise individual pages without retaining page bitmaps."""

    def __init__(
        self,
        path: Path,
        *,
        language: str = "multi",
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
        page_started = time.perf_counter()
        recognition_seconds = 0.0
        rendered_pixels = 0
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
            rendered_pixels = int(image.width) * int(image.height)
            render_seconds = time.perf_counter() - page_started

            recognition_started = time.perf_counter()
            with _ENGINE_LOCK:
                recognised, confidence, corrections = _recognise_page_image(
                    self._engine, image
                )
            recognition_seconds = time.perf_counter() - recognition_started
            _LOGGER.info(
                "PDF OCR page completed: page=%d pixels=%d render_ms=%.2f "
                "recognition_ms=%.2f total_ms=%.2f mean_confidence=%s corrections=%s",
                page_number,
                rendered_pixels,
                render_seconds * 1000.0,
                recognition_seconds * 1000.0,
                (time.perf_counter() - page_started) * 1000.0,
                "n/a" if confidence is None else f"{confidence:.3f}",
                ",".join(corrections) or "none",
            )
            return OcrPageResult(
                recognised, confidence, corrections=corrections
            )
        except Exception as exc:
            _LOGGER.warning(
                "PDF OCR page failed: page=%d elapsed_ms=%.2f failure=%s",
                page_number,
                (time.perf_counter() - page_started) * 1000.0,
                type(exc).__name__,
            )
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
