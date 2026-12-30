"""Score LanternKB against the synthetic OCR Torture Test v2.

The answer key and transcription are evaluator-only inputs. This tool accepts
the PDF as a separate argument and never adds the key or transcription to an
ingestion folder or database.
"""
from __future__ import annotations

import argparse
from dataclasses import replace
import json
from pathlib import Path
import re
import sys
import unicodedata

# Support both "python tools/evaluate_ocr_benchmark.py" and module imports.
_REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
if str(_REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPOSITORY_ROOT))

from pypdf import PdfReader

import pdf_adapters
import structured_extraction


_PAGE_NUMBER = re.compile(r"PDF page (\d+)", re.IGNORECASE)
_CONFIDENCE = re.compile(r"mean confidence ([0-9]+(?:\.[0-9]+)?)", re.IGNORECASE)


def _normalise(value: str) -> str:
    return unicodedata.normalize("NFKC", str(value)).casefold()


def _edit_distance(left: str, right: str) -> int:
    """Memory-bounded Levenshtein distance using one row per iteration."""
    if len(left) < len(right):
        left, right = right, left
    previous = list(range(len(right) + 1))
    for row_number, left_char in enumerate(left, start=1):
        current = [row_number]
        for column_number, right_char in enumerate(right, start=1):
            current.append(min(
                current[-1] + 1,
                previous[column_number] + 1,
                previous[column_number - 1] + (left_char != right_char),
            ))
        previous = current
    return previous[-1]


def _error_rates(expected: str, actual: str) -> tuple[float | None, float | None]:
    expected_text = _normalise(expected)
    actual_text = _normalise(actual)
    expected_chars = "".join(char for char in expected_text if not char.isspace())
    actual_chars = "".join(char for char in actual_text if not char.isspace())
    if not expected_chars:
        cer = 0.0 if not actual_chars else None
    else:
        cer = _edit_distance(expected_chars, actual_chars) / len(expected_chars)

    expected_words = expected_text.split()
    actual_words = actual_text.split()
    if not expected_words:
        wer = 0.0 if not actual_words else None
    else:
        wer = _edit_distance(expected_words, actual_words) / len(expected_words)
    return cer, wer


def _block_text(block) -> str:
    if isinstance(block, structured_extraction.TextBlock):
        return block.text
    return structured_extraction.serialize_extraction(
        structured_extraction.ExtractionResult((block,))
    )


def _page_numbered_table_blocks(block) -> tuple[tuple[int, object], ...]:
    """Split a continued table into page-scoped blocks using row provenance."""
    rows = tuple(getattr(block, "rows", ()))
    row_pages = tuple(getattr(block, "row_page_numbers", ()))
    first_page = getattr(block, "page_number", None)

    if (
        first_page is None
        or not row_pages
        or len(row_pages) != len(rows)
        or len(set(row_pages)) <= 1
    ):
        return ((first_page, block),) if first_page is not None else ()

    rows_by_page: dict[int, list[tuple[str, ...]]] = {}
    for page_number, row in zip(row_pages, rows):
        rows_by_page.setdefault(page_number, []).append(row)

    page_blocks = []
    for page_number, page_rows in rows_by_page.items():
        # The extractor only merges tables when adjacent-page headers and
        # column grids match. Keep that page's repeated header, but scope its
        # data rows and provenance to the page where those rows were read.
        page_block = replace(
            block,
            rows=tuple(page_rows),
            page_number=page_number,
            source_pages=(page_number,),
            row_page_numbers=tuple(page_number for _ in page_rows),
            location=f"PDF page {page_number}, continued table",
            merged_cells=(),
            layout_bbox=None,
            layout_page_size=None,
        )
        page_blocks.append((page_number, page_block))
    return tuple(page_blocks)


def _page_texts(result, page_count: int) -> dict[int, str]:
    """Reconstruct per-page text from native blocks, page spans and OCR blocks."""
    pages: dict[int, list[str]] = {page: [] for page in range(1, page_count + 1)}
    unnumbered_native: list[structured_extraction.TextBlock] = []

    for block in result.blocks:
        # Image blocks are source-asset/provenance records, not recognised
        # prose. Including their hashes and [IMAGE] labels would inflate CER.
        if isinstance(block, structured_extraction.ImageBlock):
            continue
        if isinstance(block, structured_extraction.TableBlock):
            page_blocks = _page_numbered_table_blocks(block)
            if len(page_blocks) > 1:
                for page_number, page_block in page_blocks:
                    if page_number in pages:
                        pages[page_number].append(_block_text(page_block))
                continue
        if isinstance(block, structured_extraction.TextBlock) and block.page_number is None:
            if block.kind != "ocr":
                unnumbered_native.append(block)
            continue
        if block.page_number is not None:
            if block.page_number in pages:
                pages[block.page_number].append(_block_text(block))

    # The legacy text-only PDF fallback stores one combined native block and a
    # set of character spans. Apply those offsets page by page rather than
    # guessing based on line breaks or printed page labels.
    for block in unnumbered_native:
        mapped = False
        for span in result.page_spans:
            if span.page_number in pages and span.end_offset <= len(block.text):
                value = block.text[span.start_offset:span.end_offset]
                if value.strip():
                    pages[span.page_number].append(value)
                mapped = True
        if not mapped:
            # Preserve unmatched text in a deterministic place so it cannot
            # silently disappear from the benchmark report.
            pages[1].append(block.text)

    return {page: "\n\n".join(parts) for page, parts in pages.items()}


def evaluate(pdf_path: Path, key_path: Path, *, dpi: int, max_page_pixels: int) -> dict:
    answer_key = json.loads(key_path.read_text(encoding="utf-8"))
    page_specs = answer_key.get("pages")
    page_count = int(answer_key.get("page_count", 0))
    if not isinstance(page_specs, list) or page_count < 1:
        raise ValueError("The answer key does not contain a valid page list.")

    reader = PdfReader(str(pdf_path))
    if len(reader.pages) != page_count:
        raise ValueError(
            f"Expected {page_count} PDF pages from the answer key; found {len(reader.pages)}."
        )

    layout_adapter = pdf_adapters.get_layout_adapter("pdfplumber")
    ocr_adapter = pdf_adapters.get_ocr_adapter("rapidocr")
    extraction = structured_extraction.extract_pdf(
        pdf_path,
        max_pages=page_count,
        max_bytes=256 * 1024 * 1024,
        reader_factory=PdfReader,
        layout_adapter=layout_adapter,
        ocr_adapter=ocr_adapter,
        ocr_enabled=True,
        ocr_language="en",
        ocr_dpi=dpi,
        ocr_max_page_pixels=max_page_pixels,
        ocr_max_pages=page_count,
    )
    pages = _page_texts(extraction, page_count)

    attempted_pages: set[int] = set()
    confidence_by_page: dict[int, list[float]] = {}
    for block in extraction.blocks:
        if isinstance(block, structured_extraction.TextBlock) and block.kind == "ocr":
            if block.page_number is not None:
                attempted_pages.add(block.page_number)
                confidence = _CONFIDENCE.search(block.location or "")
                if confidence:
                    confidence_by_page.setdefault(block.page_number, []).append(
                        float(confidence.group(1))
                    )
    for warning in extraction.warnings:
        if warning.code.startswith("pdf.ocr_"):
            match = _PAGE_NUMBER.search(warning.location or "")
            if match:
                attempted_pages.add(int(match.group(1)))

    page_results = []
    for spec in page_specs:
        page_number = int(spec["page"])
        actual = pages.get(page_number, "")
        expected = str(
            answer_key.get("ground_truth_transcription", {}).get(str(page_number), "")
        )
        cer, wer = _error_rates(expected, actual)
        actual_folded = _normalise(actual)
        markers = [str(value) for value in spec.get("must_contain", ())]
        missing = [
            marker for marker in markers
            if _normalise(marker) not in actual_folded
        ]
        critical_pairs = []
        for pair in spec.get("critical_pairs", ()):
            values = [str(value) for value in pair]
            present = [bool(_normalise(value) and _normalise(value) in actual_folded) for value in values]
            critical_pairs.append({
                "values": values,
                "both_distinct_forms_found": len(values) == 2 and all(present),
                "found": present,
            })

        page_results.append({
            "page": page_number,
            "mode": spec.get("mode", ""),
            "experimental_only": bool(spec.get("experimental_only", False)),
            "ocr_expected": bool(spec.get("ocr_expected", False)),
            "ocr_attempted_or_returned_text": page_number in attempted_pages,
            "ocr_confidence_values": confidence_by_page.get(page_number, []),
            "characters": len(actual),
            "expected_markers": len(markers),
            "markers_found": len(markers) - len(missing),
            "missing_markers": missing,
            "critical_pairs": critical_pairs,
            "critical_pairs_passed": sum(
                1 for pair in critical_pairs if pair["both_distinct_forms_found"]
            ),
            "cer": cer,
            "wer": wer,
            "extracted_text": actual,
        })

    core_pages = [item for item in page_results if not item["experimental_only"]]
    experimental_pages = [item for item in page_results if item["experimental_only"]]
    expected_ocr_pages = {
        int(spec["page"]) for spec in page_specs if spec.get("ocr_expected")
    }
    missing_ocr_pages = sorted(expected_ocr_pages - attempted_pages)
    unexpected_ocr_pages = sorted(attempted_pages - expected_ocr_pages)

    def aggregate(items: list[dict]) -> dict:
        marker_total = sum(item["expected_markers"] for item in items)
        marker_found = sum(item["markers_found"] for item in items)
        pair_total = sum(len(item["critical_pairs"]) for item in items)
        pair_passed = sum(item["critical_pairs_passed"] for item in items)
        cer_values = [item["cer"] for item in items if item["cer"] is not None]
        wer_values = [item["wer"] for item in items if item["wer"] is not None]
        return {
            "pages_scored": len(items),
            "markers_found": marker_found,
            "markers_total": marker_total,
            "marker_accuracy": marker_found / marker_total if marker_total else None,
            "critical_pairs_passed": pair_passed,
            "critical_pairs_total": pair_total,
            "critical_pair_accuracy": pair_passed / pair_total if pair_total else None,
            "mean_cer": sum(cer_values) / len(cer_values) if cer_values else None,
            "mean_wer": sum(wer_values) / len(wer_values) if wer_values else None,
        }

    return {
        "benchmark": answer_key.get("benchmark", "OCR benchmark"),
        "version": answer_key.get("version", "unknown"),
        "pdf": str(pdf_path),
        "page_count": page_count,
        "settings": {
            "adapter": "rapidocr",
            "language": "en",
            "dpi": dpi,
            "max_page_pixels": max_page_pixels,
            "cloud_ocr": False,
        },
        "ocr_page_selection": {
            "expected_pages": sorted(expected_ocr_pages),
            "attempted_or_returned_pages": sorted(attempted_pages),
            "missing_expected_pages": missing_ocr_pages,
            "unexpected_pages": unexpected_ocr_pages,
        },
        "core": aggregate(core_pages),
        "experimental": aggregate(experimental_pages),
        "warnings": [
            {
                "code": warning.code,
                "severity": warning.severity,
                "location": warning.location,
                "message": warning.message,
            }
            for warning in extraction.warnings
        ],
        "pages": page_results,
        "retrieval_probes_available": len(answer_key.get("retrieval_tests", ())),
        "retrieval_probes_executed": 0,
        "retrieval_note": (
            "This report scores extraction only. Run the R01-R32 probes against "
            "a separate PDF-only SQLite corpus to evaluate retrieval."
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Score local LanternKB OCR against the V2 PDF challenge."
    )
    parser.add_argument("--pdf", required=True, type=Path)
    parser.add_argument("--answer-key", required=True, type=Path)
    parser.add_argument("--output", type=Path, default=Path("ocr-v2-report.json"))
    parser.add_argument("--dpi", type=int, default=220)
    parser.add_argument("--max-page-pixels", type=int, default=12_000_000)
    args = parser.parse_args()

    report = evaluate(
        args.pdf,
        args.answer_key,
        dpi=args.dpi,
        max_page_pixels=args.max_page_pixels,
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(report, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(json.dumps({
        "benchmark": report["benchmark"],
        "page_count": report["page_count"],
        "ocr_page_selection": report["ocr_page_selection"],
        "core": report["core"],
        "experimental": report["experimental"],
        "report": str(args.output.resolve()),
        "retrieval_probes_executed": report["retrieval_probes_executed"],
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
