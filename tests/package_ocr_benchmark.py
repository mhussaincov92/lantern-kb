"""Run a full synthetic OCR benchmark through the packaged LanternKB app.

Only the benchmark PDF is staged in the app's source folder. The answer key
and ground truth are read by this evaluator after ingestion and never imported.
"""
from __future__ import annotations

import argparse
import contextlib
import csv
import hashlib
import json
import os
import platform
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Iterator

# Reuse the same disposable-app and local embedding-stub helpers as the
# package smoke test. This runner does not modify the application or user DB.
TESTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TESTS_DIR.parent
sys.path.insert(0, str(TESTS_DIR))
sys.path.insert(0, str(REPO_ROOT))

from pypdf import PdfReader  # noqa: E402

EMBEDDING_MODEL = "ci-test-embedding"
EXPECTED_PDF_SHA256 = "9fbe39e3e86a46f4eaf6425f0e7d6ee8664c3981c326eea96bcd1eb36b1f5b83"
OCR_LOG_CORRECTIONS = re.compile(
    r"PDF OCR page completed: page=(\d+).*?corrections=([^\s]+)"
)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def normalise_whitespace(value: str) -> str:
    """Ignore line-break/layout whitespace, but retain punctuation and digits."""
    return re.sub(r"\s+", " ", str(value or "")).strip().casefold()


def levenshtein_distance(left: str, right: str) -> int:
    """Memory-bounded edit distance; used for strict CER and WER scoring."""
    if left == right:
        return 0
    if not left:
        return len(right)
    if not right:
        return len(left)
    if len(left) < len(right):
        left, right = right, left
    previous = list(range(len(right) + 1))
    for i, left_char in enumerate(left, start=1):
        current = [i]
        for j, right_char in enumerate(right, start=1):
            current.append(
                min(
                    current[-1] + 1,
                    previous[j] + 1,
                    previous[j - 1] + (left_char != right_char),
                )
            )
        previous = current
    return previous[-1]


def _word_edit_distance(left: list[str], right: list[str]) -> int:
    if left == right:
        return 0
    if not left:
        return len(right)
    if not right:
        return len(left)
    if len(left) < len(right):
        left, right = right, left
    previous = list(range(len(right) + 1))
    for i, left_word in enumerate(left, start=1):
        current = [i]
        for j, right_word in enumerate(right, start=1):
            current.append(
                min(
                    current[-1] + 1,
                    previous[j] + 1,
                    previous[j - 1] + (left_word != right_word),
                )
            )
        previous = current
    return previous[-1]


def score_text(expected: str, actual: str) -> dict[str, int | float]:
    """Return strict whitespace-normalised CER/WER counts and rates."""
    expected_text = normalise_whitespace(expected)
    actual_text = normalise_whitespace(actual)
    expected_words = expected_text.split()
    actual_words = actual_text.split()
    char_errors = levenshtein_distance(expected_text, actual_text)
    word_errors = _word_edit_distance(expected_words, actual_words)
    return {
        "expected_chars": len(expected_text),
        "actual_chars": len(actual_text),
        "char_errors": char_errors,
        "cer": char_errors / max(1, len(expected_text)),
        "expected_words": len(expected_words),
        "actual_words": len(actual_words),
        "word_errors": word_errors,
        "wer": word_errors / max(1, len(expected_words)),
    }


def parse_ground_truth_text(value: str) -> dict[int, str]:
    """Parse the separate PAGE NN sections in the evaluator transcription."""
    parts = re.split(r"(?m)^={10,}\s*$", str(value))
    pages: dict[int, str] = {}
    for index in range(1, len(parts) - 1, 2):
        header = parts[index].strip()
        match = re.fullmatch(r"PAGE\s+(\d{1,3})\s+-\s+[^\n]+", header)
        if match:
            page = int(match.group(1))
            if page in pages:
                raise ValueError(f"Ground truth repeats page {page}.")
            pages[page] = parts[index + 1].strip()
    if not pages:
        raise ValueError("Ground truth file contains no PAGE NN sections.")
    return pages


def parse_ground_truth(path: Path) -> dict[int, str]:
    return parse_ground_truth_text(path.read_text(encoding="utf-8"))


def _table_from_block_payload(payload: dict):
    """Rebuild one validated TableBlock from its durable SQLite JSON."""
    from dataclasses import fields
    import structured_extraction

    allowed = {field.name for field in fields(structured_extraction.TableBlock)}
    values = {key: value for key, value in payload.items() if key in allowed}
    return structured_extraction.TableBlock(**values)


def _table_page_segments(
    table,
    block_start: int,
    block_end: int,
    number: int = 1,
) -> list[tuple[int, int, int]]:
    """Map canonical table-prefix/row/suffix ranges back to source pages."""
    import structured_extraction

    canonical, prefix, row_spans, suffix = (
        structured_extraction.serialize_table_for_chunking(table, number)
    )
    first_page = (
        int(table.page_number)
        if table.page_number is not None
        else int(table.source_pages[0]) if table.source_pages else None
    )
    if first_page is None:
        return []
    row_pages = list(table.row_page_numbers) or [
        first_page for _ in table.rows
    ]
    if len(row_spans) != len(row_pages):
        return [(block_start, block_end, first_page)]

    segments: list[tuple[int, int, int]] = []
    if prefix:
        segments.append((block_start, block_start + len(prefix), first_page))
    for (row_start, row_end), page in zip(row_spans, row_pages):
        segments.append((
            block_start + row_start,
            block_start + row_end,
            int(page),
        ))
    if suffix:
        suffix_start = len(canonical) - len(suffix)
        last_page = int(row_pages[-1]) if row_pages else first_page
        segments.append((
            block_start + suffix_start,
            block_start + len(canonical),
            last_page,
        ))
    if not segments:
        segments.append((block_start, block_end, first_page))
    return segments


def _table_visible_text_by_page(payload: dict) -> list[tuple[int, str]]:
    """Return actual table captions, source headers and cell values by page.

    Structural labels added for retrieval (for example, "Row 1" and "Column 1")
    are deliberately excluded from OCR accuracy scoring.
    """
    table = _table_from_block_payload(payload)
    first_page = (
        int(table.page_number)
        if table.page_number is not None
        else int(table.source_pages[0]) if table.source_pages else None
    )
    if first_page is None:
        return []

    output: list[tuple[int, str]] = []
    if table.caption.strip():
        output.append((first_page, table.caption.strip()))

    if table.header_source.strip():
        header_rows = table.header_rows or ((table.headers,) if table.headers else ())
        for header in header_rows:
            value = " ".join(str(cell).strip() for cell in header if str(cell).strip())
            if value:
                output.append((first_page, value))

    row_pages = list(table.row_page_numbers) or [
        first_page for _ in table.rows
    ]
    for row, page in zip(table.rows, row_pages):
        value = " ".join(str(cell).strip() for cell in row if str(cell).strip())
        if value:
            output.append((int(page), value))
    return output


def extract_page_text(
    full_text: str,
    page_spans: list[dict],
    source_blocks: list[dict] | None = None,
) -> dict[int, str]:
    """Rebuild visible source text per page from spans and durable blocks.

    The legacy text-only PDF path uses page_spans. PDFs containing native tables
    instead retain page numbers and per-row table provenance in source_blocks.
    OCR supplement blocks are page-numbered in both paths.
    """
    pages: dict[int, str] = {}
    for span in page_spans:
        page = int(span["page_number"])
        start = int(span["start_offset"])
        end = int(span["end_offset"])
        if start < 0 or end < start or end > len(full_text):
            raise ValueError(f"Invalid persisted source page span for page {page}.")
        pages[page] = full_text[start:end]

    additions: dict[int, list[str]] = {}
    for block in source_blocks or []:
        page_value = block.get("page_number")
        block_type = str(block.get("block_type", ""))
        payload = block.get("block_json", {})
        if isinstance(payload, str):
            payload = json.loads(payload or "{}")
        if not isinstance(payload, dict):
            continue

        if block_type == "text":
            kind = str(payload.get("kind", ""))
            # When page spans are present they already contain native text.
            # Add only supplemental OCR TextBlocks to avoid double-counting it.
            if page_value is not None and (not page_spans or kind == "ocr"):
                value = str(payload.get("text", "")).strip()
                if value:
                    additions.setdefault(int(page_value), []).append(value)
        elif block_type == "table" and not page_spans:
            for page, value in _table_visible_text_by_page(payload):
                if value:
                    additions.setdefault(page, []).append(value)
        elif block_type == "image" and page_value is not None:
            value = str(payload.get("ocr_text", "")).strip()
            if value:
                additions.setdefault(int(page_value), []).append(value)

    for page, values in additions.items():
        prefix = pages.get(page, "").strip()
        suffix = "\n".join(values).strip()
        pages[page] = "\n".join(part for part in (prefix, suffix) if part)
    return pages


@contextlib.contextmanager
def sqlite_connection(database_path: Path) -> Iterator[sqlite3.Connection]:
    db = sqlite3.connect(database_path, timeout=30)
    db.row_factory = sqlite3.Row
    try:
        yield db
    finally:
        db.close()


def _chunk_pages(
    db: sqlite3.Connection,
    source_path: str,
    start_offset: int,
    end_offset: int,
    page_spans: list[dict],
) -> list[int]:
    rows = db.execute(
        """
        SELECT
            sb.block_type,
            sb.page_number,
            sb.start_offset,
            sb.end_offset,
            sb.block_json,
            (
                SELECT COUNT(*)
                FROM source_blocks AS prior
                WHERE prior.source_path = sb.source_path
                  AND prior.block_index <= sb.block_index
                  AND prior.block_type = 'table'
            ) AS table_number
        FROM source_blocks AS sb
        WHERE sb.source_path = ?
          AND sb.end_offset > ? AND sb.start_offset < ?
        ORDER BY sb.block_index
        """,
        (source_path, start_offset, end_offset),
    ).fetchall()
    pages: set[int] = set()
    for row in rows:
        block_type = str(row["block_type"])
        if block_type == "table":
            payload = json.loads(row["block_json"] or "{}")
            table = _table_from_block_payload(payload)
            segments = _table_page_segments(
                table,
                int(row["start_offset"]),
                int(row["end_offset"]),
                int(row["table_number"] or 1),
            )
            for segment_start, segment_end, page in segments:
                if segment_end > start_offset and segment_start < end_offset:
                    pages.add(page)
        elif row["page_number"] is not None:
            pages.add(int(row["page_number"]))

    # A hybrid document can contain page-numbered OCR/table blocks as well
    # as legacy page spans. Both sources contribute to the same chunk.
    for span in page_spans:
        if (
            int(span["end_offset"]) > start_offset
            and int(span["start_offset"]) < end_offset
        ):
            pages.add(int(span["page_number"]))
    return sorted(pages)


def evaluate_retrieval(
    database_path: Path,
    source_path: str,
    page_spans: list[dict],
    tests: list[dict],
) -> list[dict]:
    """Score LanternKB's own SQLite FTS5 candidate ranking, not a surrogate."""
    import retrieval_index

    output: list[dict] = []
    connection_factory = lambda: sqlite_connection(database_path)
    for test in tests:
        result = retrieval_index.search_lexical_candidates(
            connection_factory,
            EMBEDDING_MODEL,
            str(test["question"]),
            limit=5,
        )
        expected_page = int(test["source_page"])
        expected_answer = normalise_whitespace(str(test["answer"]))
        candidates = []
        answer_found = False
        expected_page_found = False
        strict_hit = False
        for candidate in result.get("candidates", []):
            chunk_id = int(candidate["chunk_id"])
            start = int(candidate["start_offset"])
            end = int(candidate["end_offset"])
            with sqlite_connection(database_path) as db:
                row = db.execute(
                    "SELECT chunk_text FROM chunks_fts WHERE rowid = ?",
                    (chunk_id,),
                ).fetchone()
                chunk_text = str(row[0] or "") if row else ""
                pages = _chunk_pages(db, source_path, start, end, page_spans)
            has_answer = expected_answer in normalise_whitespace(chunk_text)
            has_page = expected_page in pages
            answer_found = answer_found or has_answer
            expected_page_found = expected_page_found or has_page
            strict_hit = strict_hit or (has_answer and has_page)
            candidates.append({
                "rank": int(candidate["rank"]),
                "chunk_id": chunk_id,
                "pages": pages,
                "contains_expected_answer": has_answer,
                "ocr_confusable_match": bool(candidate.get("ocr_confusable_match")),
                "excerpt": chunk_text[:500],
            })
        output.append({
            "id": str(test["id"]),
            "question": str(test["question"]),
            "expected_answer": str(test["answer"]),
            "expected_page": expected_page,
            "index_status": result.get("status"),
            "candidate_count": int(result.get("candidate_count", 0)),
            "top1_page_hit": bool(candidates and expected_page in candidates[0]["pages"]),
            "expected_page_top5": expected_page_found,
            "answer_text_top5": answer_found,
            "strict_answer_and_page_top5": strict_hit,
            "candidates": candidates,
        })
    return output


def load_database_evidence(database_path: Path, filename: str):
    with sqlite_connection(database_path) as db:
        row = db.execute(
            """
            SELECT d.id, d.filename, d.extracted_text,
                   se.source_path, se.page_spans_json, se.warnings_json
            FROM documents AS d
            JOIN source_extractions AS se ON se.document_id = d.id
            WHERE d.filename = ?
            """,
            (filename,),
        ).fetchone()
        if row is None:
            raise RuntimeError(
                f"The imported benchmark PDF was not found in SQLite: {filename}"
            )
        page_spans = json.loads(row["page_spans_json"] or "[]")
        blocks = db.execute(
            """
            SELECT block_index, block_type, page_number, start_offset, end_offset,
                   location, block_json
            FROM source_blocks WHERE source_path = ? ORDER BY block_index
            """,
            (row["source_path"],),
        ).fetchall()
        block_records = [dict(block_row) for block_row in blocks]
        page_texts = extract_page_text(
            str(row["extracted_text"] or ""),
            page_spans,
            block_records,
        )
        block_summary: dict[int, dict[str, object]] = {}
        for block_row in blocks:
            block_type = str(block_row["block_type"])
            payload = json.loads(block_row["block_json"] or "{}")
            if block_type == "table":
                table = _table_from_block_payload(payload)
                summary_pages = list(table.source_pages) or (
                    [int(table.page_number)] if table.page_number is not None else []
                )
            else:
                summary_pages = (
                    [int(block_row["page_number"])]
                    if block_row["page_number"] is not None else []
                )
            kind = str(payload.get("kind", ""))
            for page in summary_pages:
                item = block_summary.setdefault(page, {
                    "block_types": {}, "native_text_chars": 0, "ocr_blocks": 0,
                    "image_blocks": 0, "confidence": [], "corrections": [],
                })
                counts = item["block_types"]
                counts[block_type] = int(counts.get(block_type, 0)) + 1
                if block_type == "text" and kind != "ocr":
                    item["native_text_chars"] = int(item["native_text_chars"]) + len(
                        str(payload.get("text", ""))
                    )
                if kind == "ocr" or payload.get("ocr_text"):
                    item["ocr_blocks"] = int(item["ocr_blocks"]) + 1
                if block_type == "image":
                    item["image_blocks"] = int(item["image_blocks"]) + 1
                confidence = payload.get("ocr_confidence")
                if isinstance(confidence, (int, float)):
                    item["confidence"].append(float(confidence))
                location = str(payload.get("location", block_row["location"] or ""))
                if "vertical_region_rotation_" in location:
                    item["corrections"].append(location)
        return (
            int(row["id"]),
            str(row["source_path"]),
            page_spans,
            page_texts,
            block_summary,
            json.loads(row["warnings_json"] or "[]"),
        )


def build_page_report(
    pdf_path: Path,
    answer_key: dict,
    page_texts: dict[int, str],
    block_summary: dict[int, dict[str, object]],
    timings: list[dict],
    log_text: str,
    ground_truth_pages: dict[int, str],
) -> list[dict]:
    timing_by_page = {int(item["page"]): item for item in timings}
    corrections_by_page: dict[int, str] = {}
    for match in OCR_LOG_CORRECTIONS.finditer(log_text):
        corrections_by_page[int(match.group(1))] = match.group(2)
    pdf_pages = PdfReader(str(pdf_path)).pages
    page_definitions = {int(item["page"]): item for item in answer_key.get("pages", [])}
    rows = []
    for page_number, pdf_page in enumerate(pdf_pages, start=1):
        expected = page_definitions.get(page_number, {})
        text = page_texts.get(page_number, "")
        expected_text = ground_truth_pages.get(page_number, "")
        score = score_text(str(expected_text), text)
        required = list(expected.get("must_contain", []))
        normalised_text = normalise_whitespace(text)
        marker_hits = [
            marker for marker in required
            if normalise_whitespace(marker) in normalised_text
        ]
        critical_pairs = list(expected.get("critical_pairs", []))
        critical_pairs_passed = [
            pair for pair in critical_pairs
            if len(pair) == 2 and all(
                normalise_whitespace(token) in normalised_text
                for token in pair
            )
        ]
        blocks = block_summary.get(page_number, {})
        timing = timing_by_page.get(page_number, {})
        media_box = pdf_page.mediabox
        page_width = round(float(media_box.width), 2)
        page_height = round(float(media_box.height), 2)
        try:
            embedded_image_count = len(pdf_page.images)
        except Exception:
            embedded_image_count = None
        try:
            rotation = int(pdf_page.get("/Rotate", 0) or 0)
        except Exception:
            rotation = 0
        rows.append({
            "page": page_number,
            "mode": expected.get("mode", "unspecified"),
            "ocr_expected": bool(expected.get("ocr_expected", False)),
            "ocr_invoked": page_number in timing_by_page,
            "ocr_route_matches_expectation": (
                bool(expected.get("ocr_expected", False))
                == (page_number in timing_by_page)
            ),
            "pdf_width_points": page_width,
            "pdf_height_points": page_height,
            "pdf_rotation_metadata": rotation,
            "embedded_pdf_image_count": embedded_image_count,
            "block_types": blocks.get("block_types", {}),
            "native_text_chars": int(blocks.get("native_text_chars", 0)),
            "ocr_blocks": int(blocks.get("ocr_blocks", 0)),
            "image_blocks": int(blocks.get("image_blocks", 0)),
            "mean_block_confidence": (
                sum(blocks.get("confidence", [])) / len(blocks.get("confidence", []))
                if blocks.get("confidence") else None
            ),
            "corrections": blocks.get("corrections", []),
            "log_corrections": corrections_by_page.get(page_number, "none"),
            "rendered_pixels": timing.get("pixels"),
            "render_ms": timing.get("render_ms"),
            "recognition_ms": timing.get("recognition_ms"),
            "total_ms": timing.get("total_ms"),
            "mean_ocr_confidence": timing.get("mean_confidence"),
            "expected_chars": score["expected_chars"],
            "actual_chars": score["actual_chars"],
            "char_errors": score["char_errors"],
            "cer": score["cer"],
            "expected_words": score["expected_words"],
            "actual_words": score["actual_words"],
            "word_errors": score["word_errors"],
            "wer": score["wer"],
            "markers_passed": len(marker_hits),
            "markers_total": len(required),
            "markers_missing": [
                marker for marker in required if marker not in marker_hits
            ],
            "critical_pairs_passed": len(critical_pairs_passed),
            "critical_pairs_total": len(critical_pairs),
            "critical_pairs_missing": [
                pair for pair in critical_pairs if pair not in critical_pairs_passed
            ],
            "ocr_text_present": bool(text.strip()),
            "extracted_text": text,
        })
    return rows


def _write_csv(path: Path, rows: list[dict], fields: list[str]) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            item = dict(row)
            for key, value in item.items():
                if isinstance(value, (list, dict)):
                    item[key] = json.dumps(value, ensure_ascii=False)
            writer.writerow(item)


def run_benchmark(args) -> dict:
    import package_ocr_smoke as smoke

    executable = Path(args.exe).resolve()
    pdf_path = Path(args.pdf).resolve()
    ground_truth_path = Path(args.ground_truth).resolve()
    answer_key_path = Path(args.answer_key).resolve()
    output_dir = Path(args.output_dir).resolve()
    for path, label in (
        (executable, "LanternKB executable"),
        (pdf_path, "benchmark PDF"),
        (ground_truth_path, "ground truth"),
        (answer_key_path, "answer key"),
    ):
        if not path.is_file():
            raise SystemExit(f"Missing {label}: {path}")

    answer_key = json.loads(answer_key_path.read_text(encoding="utf-8"))
    expected_pages = int(answer_key.get("page_count", 0))
    page_definitions = {
        int(item["page"]): item for item in answer_key.get("pages", [])
    }
    if len(page_definitions) != expected_pages:
        raise RuntimeError("Answer key page definitions do not match page_count.")
    if expected_pages < 1:
        raise RuntimeError("Answer key has no valid page_count.")
    ground_truth_pages = parse_ground_truth(ground_truth_path)
    if len(ground_truth_pages) != expected_pages:
        raise RuntimeError(
            f"Ground truth has {len(ground_truth_pages)} pages; "
            f"answer key expects {expected_pages}."
        )
    ground_truth_numbers = sorted(ground_truth_pages)
    if ground_truth_numbers != list(range(1, expected_pages + 1)):
        raise RuntimeError("Ground truth page numbering is not continuous and one-based.")
    pdf_sha256 = sha256_file(pdf_path)
    if pdf_sha256 != EXPECTED_PDF_SHA256:
        raise RuntimeError(f"Unexpected V2 PDF SHA-256: {pdf_sha256}")
    actual_pages = len(PdfReader(str(pdf_path)).pages)
    if actual_pages != expected_pages:
        raise RuntimeError(
            f"PDF page count is {actual_pages}; answer key expects {expected_pages}."
        )

    root = Path(os.environ.get("RUNNER_TEMP", output_dir.parent)) / "lanternkb-ocr-v2-benchmark"
    if root.exists():
        shutil.rmtree(root)
    stage = root / "LanternKB Application Ω with spaces"
    docs = root / "Benchmark source PDF only"
    data = root / "Disposable SQLite database"
    stage.mkdir(parents=True)
    docs.mkdir(parents=True)
    data.mkdir(parents=True)
    output_dir.mkdir(parents=True, exist_ok=True)

    staged_executable = stage / executable.name
    shutil.copy2(executable, staged_executable)
    staged_pdf = docs / "LanternKB_OCR_Torture_Test_v2.pdf"
    shutil.copy2(pdf_path, staged_pdf)
    if len(list(docs.iterdir())) != 1:
        raise RuntimeError("The benchmark import directory must contain only the PDF.")

    embedding_server = smoke.ThreadingHTTPServer(
        ("127.0.0.1", 0), smoke.EmbeddingHandler
    )
    embedding_thread = threading.Thread(
        target=embedding_server.serve_forever, daemon=True
    )
    embedding_thread.start()
    app_port = smoke.free_port()
    database_path = data / "ocr-v2-benchmark.sqlite3"
    config = {
        "paths": {
            "documents_directory": str(docs),
            "database_file": str(database_path),
        },
        "server": {"host": "127.0.0.1", "port": app_port},
        "ingestion": {
            "pdf_layout_adapter": "pdfplumber",
            "pdf_ocr": {
                "enabled": True,
                "adapter": "rapidocr",
                "language": "en",
                "dpi": 220,
                "max_page_pixels": 12_000_000,
                "max_pages": expected_pages + 4,
            },
            "image_ocr": {
                "enabled": True,
                "adapter": "rapidocr",
                "language": "en",
                "max_image_pixels": 12_000_000,
                "max_frames": 10,
            },
            "auto_scan": {
                "enabled": False,
                "interval_seconds": 300,
                "scan_on_startup": False,
            },
        },
        "upstream": {
            "ollama_url": f"http://127.0.0.1:{embedding_server.server_port}",
            "embedding_model": EMBEDDING_MODEL,
            "default_model": "ci-test-chat-model",
        },
        "retrieval": {
            "chunk_size": 850,
            "chunk_step": 700,
            "embedding_retries": 1,
            "retry_backoff_seconds": 0,
            "embedding_commit_batch_size": 1,
            "hybrid": {"enabled": True},
        },
        "timeouts": {
            "connect_seconds": 2,
            "chat_read_seconds": 5,
            "document_embedding_read_seconds": 30,
            "query_embedding_seconds": 5,
        },
        "logging": {"level": "INFO"},
    }
    (stage / "lantern_kb.json").write_text(
        json.dumps(config, indent=2), encoding="utf-8"
    )

    runtime_roots_before = set(Path(tempfile.gettempdir()).glob("_MEI*"))
    process = None
    log_handle = None
    log_path = root / "lanternkb-ocr-v2.log"
    started = time.perf_counter()
    try:
        log_handle = log_path.open("w", encoding="utf-8")
        process = subprocess.Popen(
            [str(staged_executable)],
            cwd=stage,
            stdin=subprocess.DEVNULL,
            stdout=log_handle,
            stderr=subprocess.STDOUT,
            creationflags=(
                subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
            ),
        )
        health = smoke.wait_for_health(process, app_port, log_path)
        startup_seconds = time.perf_counter() - started
        if health.get("status") != "ok":
            raise AssertionError(f"Unexpected health response: {health}")
        reindex_started = time.perf_counter()
        import_result = smoke.request_json(
            f"http://127.0.0.1:{app_port}/reindex",
            method="POST",
            timeout=1800,
        )
        reindex_seconds = time.perf_counter() - reindex_started
        if import_result.get("status") != "imported" or import_result.get("new_documents") != 1:
            raise AssertionError(
                f"V2 benchmark import did not import exactly one PDF: {import_result}"
            )
        if import_result.get("failed_sources", 0) or import_result.get("indexing_failures", 0):
            raise AssertionError(f"V2 benchmark import reported failures: {import_result}")
        retrieval_index_status = (
            import_result.get("retrieval_index") or {}
        ).get("status")
        if retrieval_index_status != "ready":
            raise AssertionError(
                "LanternKB's SQLite lexical retrieval index is not ready; "
                f"cannot score R01-R32: {import_result.get('retrieval_index')}"
            )

        (
            document_id,
            source_path,
            page_spans,
            page_texts,
            block_summary,
            extraction_warnings,
        ) = load_database_evidence(database_path, staged_pdf.name)
        expected_page_numbers = list(range(1, expected_pages + 1))
        missing_text_pages = [
            page for page, expected in ground_truth_pages.items()
            if expected.strip() and not page_texts.get(page, "").strip()
        ]
        if missing_text_pages:
            raise AssertionError(
                "LanternKB did not expose page-numbered source text for non-blank "
                f"benchmark page(s): {missing_text_pages}."
            )
        page_texts = {
            page: page_texts.get(page, "")
            for page in expected_page_numbers
        }
        log_text = log_path.read_text(encoding="utf-8", errors="replace")
        timings = smoke.parse_ocr_timings(log_text)
        page_rows = build_page_report(
            staged_pdf,
            answer_key,
            page_texts,
            block_summary,
            timings,
            log_text,
            ground_truth_pages,
        )
        retrieval_rows = evaluate_retrieval(
            database_path,
            source_path,
            page_spans,
            list(answer_key.get("retrieval_tests", [])),
        )
        if len(retrieval_rows) != len(answer_key.get("retrieval_tests", [])):
            raise AssertionError("Not all V2 retrieval questions were evaluated.")

        memory = smoke.process_tree_memory_metrics(process.pid)
        runtime_roots = smoke.assert_no_extracted_onnx_models(runtime_roots_before)
        temporary_bytes = sum(
            smoke.directory_size_bytes(path) for path in runtime_roots
        )
        with sqlite_connection(database_path) as db:
            document_chunks = int(db.execute(
                "SELECT COUNT(*) FROM chunks WHERE document_id = ? AND embedding_model = ?",
                (document_id, EMBEDDING_MODEL),
            ).fetchone()[0])
            source_block_count = int(db.execute(
                "SELECT COUNT(*) FROM source_blocks WHERE source_path = ?",
                (source_path,),
            ).fetchone()[0])
            image_asset_count = int(
                db.execute("SELECT COUNT(*) FROM image_assets").fetchone()[0]
            )
        total_expected_chars = sum(int(row["expected_chars"]) for row in page_rows)
        total_char_errors = sum(int(row["char_errors"]) for row in page_rows)
        total_expected_words = sum(int(row["expected_words"]) for row in page_rows)
        total_word_errors = sum(int(row["word_errors"]) for row in page_rows)
        required_markers_total = sum(int(row["markers_total"]) for row in page_rows)
        required_markers_passed = sum(int(row["markers_passed"]) for row in page_rows)
        retrieval_summary = {
            "method": (
                "LanternKB SQLite FTS5 BM25 candidate ranking; "
                "semantic ranking and LLM answer generation are not measured"
            ),
            "tests": len(retrieval_rows),
            "strict_answer_and_page_top5": sum(
                bool(row["strict_answer_and_page_top5"]) for row in retrieval_rows
            ),
            "expected_page_top5": sum(
                bool(row["expected_page_top5"]) for row in retrieval_rows
            ),
            "answer_text_top5": sum(
                bool(row["answer_text_top5"]) for row in retrieval_rows
            ),
            "expected_page_top1": sum(
                bool(row["top1_page_hit"]) for row in retrieval_rows
            ),
        }
        core_pages = [
            row for row in page_rows
            if not bool(
                page_definitions.get(int(row["page"]), {}).get("experimental_only", False)
            )
        ]
        experimental_pages = [
            row for row in page_rows
            if bool(
                page_definitions.get(int(row["page"]), {}).get("experimental_only", False)
            )
        ]

        def aggregate_recognition(rows: list[dict]) -> dict[str, int | float]:
            expected_chars = sum(int(row["expected_chars"]) for row in rows)
            char_errors = sum(int(row["char_errors"]) for row in rows)
            expected_words = sum(int(row["expected_words"]) for row in rows)
            word_errors = sum(int(row["word_errors"]) for row in rows)
            markers_total = sum(int(row["markers_total"]) for row in rows)
            markers_passed = sum(int(row["markers_passed"]) for row in rows)
            pairs_total = sum(int(row["critical_pairs_total"]) for row in rows)
            pairs_passed = sum(int(row["critical_pairs_passed"]) for row in rows)
            route_matches = sum(
                bool(row["ocr_route_matches_expectation"]) for row in rows
            )
            return {
                "pages": len(rows),
                "cer": char_errors / max(1, expected_chars),
                "wer": word_errors / max(1, expected_words),
                "required_markers_passed": markers_passed,
                "required_markers_total": markers_total,
                "critical_pairs_passed": pairs_passed,
                "critical_pairs_total": pairs_total,
                "ocr_routes_correct": route_matches,
                "ocr_routes_total": len(rows),
            }

        route_mismatches = [
            int(row["page"]) for row in page_rows
            if not row["ocr_route_matches_expectation"]
        ]
        report = {
            "benchmark": "LanternKB OCR Torture Test V2",
            "synthetic": True,
            "commit": os.environ.get("GITHUB_SHA", "unknown"),
            "runtime": {
                "python": platform.python_version(),
                "platform": platform.platform(),
                "machine": platform.machine(),
            },
            "config": {
                "ocr_provider": "RapidOCR",
                "ocr_model_files": [
                    "PP-OCRv6_det_small.onnx",
                    "PP-OCRv6_rec_small.onnx",
                    "ch_ppocr_mobile_v2.0_cls_mobile.onnx",
                ],
                "language": "en",
                "dpi": 220,
                "max_page_pixels": 12_000_000,
                "max_pages": expected_pages + 4,
                "chunk_size": 850,
                "chunk_step": 700,
                "embedding_stub": EMBEDDING_MODEL,
                "database": "disposable CI database",
                "source_folder_contains_only_pdf": True,
                "pdf_sha256": pdf_sha256,
            },
            "import": import_result,
            "retrieval_index_status": retrieval_index_status,
            "page_count": actual_pages,
            "page_spans_persisted": len(page_spans),
            "source_pages_reconstructed": sum(
                bool(value.strip()) for value in page_texts.values()
            ),
            "source_blocks": source_block_count,
            "chunks": document_chunks,
            "stored_image_assets": image_asset_count,
            "extraction_warnings": extraction_warnings,
            "performance": {
                "executable_bytes": staged_executable.stat().st_size,
                "cold_start_seconds": round(startup_seconds, 3),
                "reindex_seconds": round(reindex_seconds, 3),
                "ocr_page_count": len(timings),
                "ocr_page_total_ms": [
                    round(float(item["total_ms"]), 2) for item in timings
                ],
                "ocr_page_recognition_ms": [
                    round(float(item["recognition_ms"]), 2) for item in timings
                ],
                "process_memory": memory,
                "pyinstaller_temp_bytes": temporary_bytes,
            },
            "recognition": {
                "character_errors": total_char_errors,
                "expected_characters": total_expected_chars,
                "cer": total_char_errors / max(1, total_expected_chars),
                "word_errors": total_word_errors,
                "expected_words": total_expected_words,
                "wer": total_word_errors / max(1, total_expected_words),
                "required_markers_passed": required_markers_passed,
                "required_markers_total": required_markers_total,
                "critical_pairs_passed": sum(
                    int(row["critical_pairs_passed"]) for row in page_rows
                ),
                "critical_pairs_total": sum(
                    int(row["critical_pairs_total"]) for row in page_rows
                ),
                "ocr_routes_correct": sum(
                    bool(row["ocr_route_matches_expectation"]) for row in page_rows
                ),
                "ocr_routes_total": len(page_rows),
                "ocr_route_mismatch_pages": route_mismatches,
                "core_pages": aggregate_recognition(core_pages),
                "experimental_pages": aggregate_recognition(experimental_pages),
            },
            "retrieval": retrieval_summary,
            "pages": page_rows,
            "retrieval_tests": retrieval_rows,
        }
        (output_dir / "report.json").write_text(
            json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        page_fields = [
            "page", "mode", "ocr_expected", "ocr_invoked",
            "ocr_route_matches_expectation", "pdf_width_points", "pdf_height_points",
            "pdf_rotation_metadata", "embedded_pdf_image_count", "block_types",
            "native_text_chars", "ocr_blocks", "image_blocks", "mean_block_confidence",
            "corrections", "log_corrections", "rendered_pixels", "render_ms",
            "recognition_ms", "total_ms", "mean_ocr_confidence", "expected_chars",
            "actual_chars", "char_errors", "cer", "expected_words", "actual_words",
            "word_errors", "wer", "markers_passed", "markers_total", "markers_missing",
            "critical_pairs_passed", "critical_pairs_total", "critical_pairs_missing",
        ]
        retrieval_fields = [
            "id", "question", "expected_answer", "expected_page", "index_status",
            "candidate_count", "top1_page_hit", "expected_page_top5",
            "answer_text_top5", "strict_answer_and_page_top5", "candidates",
        ]
        _write_csv(output_dir / "page_scores.csv", page_rows, page_fields)
        _write_csv(output_dir / "retrieval_scores.csv", retrieval_rows, retrieval_fields)
        shutil.copy2(log_path, output_dir / "lanternkb-ocr-v2.log")
        print(json.dumps({
            "benchmark": report["benchmark"],
            "commit": report["commit"],
            "pages": actual_pages,
            "ocr_pages": len(timings),
            "cer": report["recognition"]["cer"],
            "wer": report["recognition"]["wer"],
            "required_markers": f"{required_markers_passed}/{required_markers_total}",
            "critical_pairs": (
                f"{report['recognition']['critical_pairs_passed']}/"
                f"{report['recognition']['critical_pairs_total']}"
            ),
            "ocr_routes": (
                f"{report['recognition']['ocr_routes_correct']}/"
                f"{report['recognition']['ocr_routes_total']}"
            ),
            "retrieval": retrieval_summary,
            "reindex_seconds": report["performance"]["reindex_seconds"],
            "chunks": document_chunks,
        }, indent=2))
        return report
    finally:
        if process is not None:
            smoke.stop_process(process)
        if log_handle is not None:
            log_handle.close()
        embedding_server.shutdown()
        embedding_server.server_close()
        embedding_thread.join(timeout=5)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", required=True, help="Packaged LanternKB.exe")
    parser.add_argument("--pdf", required=True, help="V2 benchmark PDF")
    parser.add_argument("--ground-truth", required=True, help="Evaluator transcription file")
    parser.add_argument("--answer-key", required=True, help="Evaluator JSON file")
    parser.add_argument("--output-dir", required=True, help="Directory for JSON/CSV/log evidence")
    args = parser.parse_args()
    run_benchmark(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
