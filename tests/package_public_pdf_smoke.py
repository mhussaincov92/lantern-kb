"""Hammer-test native PDF table extraction on the published Parkgate policies.

Downloads only public school documents at test time. Uses a disposable
frozen-executable installation and SQLite database; it never touches a user's
local documents or database. OCR is deliberately disabled because this gate
certifies native text/table extraction rather than the later OCR priority.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

from pypdf import PdfReader

from package_ingestion_smoke import (
    EmbeddingHandler,
    free_port,
    stop_process,
    wait_for_health,
)


PARKGATE = "https://www.parkgate-coventry.org.uk"
SAMPLES = (
    {
        "filename": "parkgate-pshe-policy.pdf",
        "url": (
            f"{PARKGATE}/_site/data/files/documents/"
            "B089F2010834C9E3252894877C177B95.pdf"
        ),
        "minimum_pages": 4,
        "phrases": (
            "Personal, Social and Health Education Policy 2024 - 2025",
            "The Right to learn",
            "The Right to be safe",
            "The Right to be respected",
            "Health and Wellbeing",
            "Relationships",
            "Living in the Wider World",
            "School of Sanctuary",
        ),
        "unique_marker": (
            "School of Sanctuary concepts will be taught and promoted "
            "within the PSHE curriculum"
        ),
    },
    {
        "filename": "parkgate-teaching-learning-policy.pdf",
        "url": (
            f"{PARKGATE}/_site/data/files/policies/"
            "F91E82A3FBA3A06A40F08BA846104D2E.pdf"
        ),
        "minimum_pages": 10,
        "phrases": (
            "Teaching and Learning, Curriculum Planning and Assessment Policy",
            "Rationale",
            "Our Aims",
            "Our Values",
            "We would like our children to:",
            "We would like our parents and carers to:",
            "We would like our governors and teaching community to:",
            "Positive Learning Behaviour",
            "Organising Learning",
            "Modelling",
            "Differentiation",
            "Critical Thinking",
            "Oracy",
            "Independent Learning",
            "Collaborative Learning",
            "Feedback",
        ),
        "unique_marker": "Positive Learning Behaviour",
    },
)


def normalise(value: str) -> str:
    return re.sub(r"[^0-9a-z]+", "", str(value).casefold())


def download_pdf(url: str, destination: Path) -> int:
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "LanternKB-Native-PDF-Acceptance/1.0",
            "Accept": "application/pdf,*/*;q=0.8",
        },
    )
    written = 0
    maximum_bytes = 32 * 1024 * 1024
    with urllib.request.urlopen(request, timeout=90) as response:
        with destination.open("wb") as handle:
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                written += len(chunk)
                if written > maximum_bytes:
                    raise RuntimeError(
                        f"Public PDF exceeded the 32 MiB test limit: {url}"
                    )
                handle.write(chunk)
    if written < 8 or destination.read_bytes()[:5] != b"%PDF-":
        raise RuntimeError(
            f"Public PDF URL did not return a valid PDF: {url} "
            f"(downloaded {written} bytes)"
        )
    return written


def post_reindex(url: str) -> dict:
    request = urllib.request.Request(url, method="POST")
    with urllib.request.urlopen(request, timeout=300) as response:
        return json.loads(response.read())


def _source_blocks(database_path: Path):
    with sqlite3.connect(database_path) as db:
        rows = db.execute(
            """
            SELECT sf.path, sb.page_number, sb.block_type, sb.block_json
            FROM source_blocks AS sb
            JOIN source_files AS sf ON sf.path = sb.source_path
            ORDER BY sf.path, sb.block_index
            """
        ).fetchall()
        page_spans = db.execute(
            """
            SELECT sf.path, se.page_spans_json
            FROM source_extractions AS se
            JOIN source_files AS sf ON sf.path = se.source_path
            """
        ).fetchall()
        documents = db.execute(
            "SELECT filename, extracted_text FROM documents ORDER BY filename"
        ).fetchall()
    blocks: dict[str, list[dict]] = {}
    for path, page_number, block_type, payload in rows:
        blocks.setdefault(Path(path).name, []).append(
            {
                "page": page_number,
                "block_type": block_type,
                "data": json.loads(payload),
            }
        )
    spans = {
        Path(path).name: json.loads(payload)
        for path, payload in page_spans
    }
    return ({filename: text for filename, text in documents}, blocks, spans)


def _verify_sample(sample: dict, extracted: str) -> None:
    haystack = normalise(extracted)
    missing = [
        phrase for phrase in sample["phrases"]
        if normalise(phrase) not in haystack
    ]
    if missing:
        raise AssertionError(
            f"{sample['filename']} lost expected content. Missing={missing!r}; "
            f"extracted prefix={extracted[:6000]!r}"
        )
    marker = normalise(sample["unique_marker"])
    count = haystack.count(marker)
    if count != 1:
        raise AssertionError(
            f"{sample['filename']} unique marker must occur exactly once; "
            f"marker={sample['unique_marker']!r}; count={count}; "
            f"extracted prefix={extracted[:8000]!r}"
        )


def _verify_teaching_table(blocks: list[dict], extracted: str) -> dict:
    tables = [
        item for item in blocks
        if item["block_type"] == "table"
        and item["page"] == 1
    ]
    if len(tables) < 2:
        raise AssertionError(
            "Teaching and Learning policy page 1 must retain both native "
            f"tables as separate source blocks; found {len(tables)}."
        )

    three_column = [
        item for item in tables
        if item["data"].get("rows")
        and max((len(row) for row in item["data"]["rows"]), default=0) == 3
    ]
    if not three_column:
        raise AssertionError(
            "Teaching and Learning policy page 1 lost its three-column table."
        )

    table = three_column[0]["data"]
    rows = table["rows"]
    if not rows or len(rows[0]) != 3:
        raise AssertionError(f"Expected a three-cell heading row; got {rows[:2]!r}")

    expected_headings = (
        "We would like our children to:",
        "We would like our parents and carers to:",
        "We would like our governors and teaching community to:",
    )
    for index, expected in enumerate(expected_headings):
        if normalise(expected) not in normalise(rows[0][index]):
            raise AssertionError(
                f"Column {index + 1} heading was lost or shifted. "
                f"Expected={expected!r}; actual={rows[0][index]!r}"
            )

    column_text = [
        " ".join(
            str(row[index]) if index < len(row) else ""
            for row in rows
        )
        for index in range(3)
    ]
    required_by_column = (
        (
            "Develop a love of learning",
            "Feel safe and happy and secure",
            "Become independent learners and creative thinkers",
            "Be resilient, ambitious and proud of their achievements",
            "Creative thinkers and confident talkers",
            "Be aware of their physical health and emotional well-being",
        ),
        (
            "Support a love of learning",
            "Feel valued as partners of our school",
            "Support their child's learning journey",
            "Support the physical health and emotional well-being of themselves and their family",
        ),
        (
            "Instil a love of learning",
            "Be committed to their profession and our children",
            "Be approachable and positive",
            "Work as a team",
            "Be inspired and inspire others",
            "Promote and support the well-being of ourselves and others",
        ),
    )
    for column_index, expected_values in enumerate(required_by_column):
        normalized_column = normalise(column_text[column_index])
        missing = [
            value for value in expected_values
            if normalise(value) not in normalized_column
        ]
        if missing:
            raise AssertionError(
                f"Three-column table data shifted or disappeared in column "
                f"{column_index + 1}; missing={missing!r}; "
                f"column={column_text[column_index]!r}"
            )

    # The table must occur between the Rationale and the following behaviour
    # heading in the canonical text, in the same order as the source page.
    rationale = normalise("Rationale")
    table_heading = normalise(expected_headings[1])
    behaviour = normalise("Positive Learning Behaviour")
    normalized_document = normalise(extracted)
    if not (
        normalized_document.find(rationale)
        < normalized_document.find(table_heading)
        < normalized_document.find(behaviour)
    ):
        raise AssertionError(
            "Page-one reading order is wrong: expected Rationale, table, "
            "then Positive Learning Behaviour."
        )

    return {
        "page_one_table_blocks": len(tables),
        "three_column_rows": len(rows),
        "three_column_heading_cells": 3,
        "three_column_data_cells": sum(len(row) for row in rows[1:]),
    }


def main() -> int:
    if len(sys.argv) != 2:
        raise SystemExit(
            "Usage: package_public_pdf_smoke.py PATH_TO_LANTERNKB_EXE"
        )
    executable = Path(sys.argv[1]).resolve()
    if not executable.is_file():
        raise SystemExit(f"Executable not found: {executable}")

    root = Path(
        os.environ.get("RUNNER_TEMP", Path.cwd())
    ) / "lanternkb-native-public-pdf-smoke"
    if root.exists():
        shutil.rmtree(root)
    stage = root / "application"
    docs = root / "documents"
    data = root / "data"
    stage.mkdir(parents=True)
    docs.mkdir(parents=True)
    data.mkdir(parents=True)
    staged_executable = stage / executable.name
    shutil.copy2(executable, staged_executable)

    manifest = []
    for sample in SAMPLES:
        destination = docs / sample["filename"]
        size = download_pdf(sample["url"], destination)
        page_count = len(PdfReader(str(destination)).pages)
        if page_count < sample["minimum_pages"] or page_count > 250:
            raise AssertionError(
                f"Unexpected page count for {sample['filename']}: {page_count}"
            )
        manifest.append(
            {
                "filename": sample["filename"],
                "bytes": size,
                "pages": page_count,
            }
        )

    embedding_server = ThreadingHTTPServer(("127.0.0.1", 0), EmbeddingHandler)
    embedding_thread = threading.Thread(
        target=embedding_server.serve_forever, daemon=True
    )
    embedding_thread.start()

    app_port = free_port()
    database_path = data / "parkgate-native-pdf.sqlite3"
    config = {
        "paths": {
            "documents_directory": str(docs),
            "database_file": str(database_path),
        },
        "server": {"host": "127.0.0.1", "port": app_port},
        "ingestion": {
            "pdf_layout_adapter": "pdfplumber",
            "pdf_ocr": {"enabled": False},
            "auto_scan": {
                "enabled": False,
                "interval_seconds": 300,
                "scan_on_startup": False,
            },
        },
        "upstream": {
            "ollama_url": f"http://127.0.0.1:{embedding_server.server_port}",
            "embedding_model": "ci-test-embedding",
            "default_model": "ci-test-chat-model",
        },
        "retrieval": {
            "chunk_size": 420,
            "chunk_step": 350,
            "embedding_retries": 1,
            "retry_backoff_seconds": 0,
            "embedding_commit_batch_size": 1,
        },
        "timeouts": {
            "connect_seconds": 2,
            "chat_read_seconds": 5,
            "document_embedding_read_seconds": 15,
            "query_embedding_seconds": 5,
        },
        "logging": {"level": "INFO"},
    }
    (stage / "lantern_kb.json").write_text(
        json.dumps(config, indent=2), encoding="utf-8"
    )

    process = None
    log_handle = None
    try:
        log_path = root / "lanternkb-public-pdf.log"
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
        health = wait_for_health(process, app_port, log_path)
        if health.get("status") != "ok":
            raise AssertionError(f"Unexpected health response: {health}")

        result = post_reindex(
            f"http://127.0.0.1:{app_port}/reindex"
        )
        expected_names = {sample["filename"] for sample in SAMPLES}
        if (
            result.get("status") != "imported"
            or result.get("new_documents") != len(SAMPLES)
            or result.get("failed_sources", 0)
            or result.get("indexing_failures", 0)
        ):
            app_log = log_path.read_text(encoding="utf-8", errors="replace")
            raise AssertionError(
                f"Public PDF import failed: {result!r}\n"
                f"Frozen executable log:\n{app_log[-24000:]}"
            )

        documents, blocks_by_file, page_spans = _source_blocks(database_path)
        if set(documents) != expected_names:
            raise AssertionError(
                f"Imported source set mismatch: {sorted(documents)!r}"
            )

        results = []
        for sample in SAMPLES:
            filename = sample["filename"]
            extracted = documents[filename]
            _verify_sample(sample, extracted)
            blocks = blocks_by_file.get(filename, [])
            page_numbers = {
                int(item["page"])
                for item in blocks
                if item["page"] is not None
            }
            if 1 not in page_numbers:
                raise AssertionError(
                    f"{filename} has no page-one source-block provenance."
                )
            if any(
                item["data"].get("kind") == "ocr"
                for item in blocks
            ):
                raise AssertionError(
                    f"{filename} unexpectedly invoked OCR while the native "
                    "Priority 5 acceptance test had OCR disabled."
                )

            summary = {
                "filename": filename,
                "pages": len(page_spans[filename]),
                "extracted_characters": len(extracted),
                "source_blocks": len(blocks),
                "pages_with_source_blocks": len(page_numbers),
                "page_spans": len(page_spans.get(filename, [])),
                "table_blocks": sum(
                    item["block_type"] == "table" for item in blocks
                ),
                "expected_phrases": len(sample["phrases"]),
                "unique_marker_count": 1,
            }
            if filename == "parkgate-teaching-learning-policy.pdf":
                summary.update(_verify_teaching_table(blocks, extracted))
            results.append(summary)

        print("Public Parkgate native-PDF manifest:")
        print(json.dumps(manifest, indent=2))
        print("Frozen executable native-PDF extraction results:")
        print(json.dumps(results, indent=2))
        print(
            "PASS: both official Parkgate PDFs were imported by the frozen "
            "Windows executable; expected text appeared, the PSHE unique "
            "marker appeared once, and the Teaching and Learning policy kept "
            "its two page-one tables and all three column relationships."
        )
    finally:
        if process is not None:
            stop_process(process)
        if log_handle is not None:
            log_handle.close()
        embedding_server.shutdown()
        embedding_server.server_close()
        embedding_thread.join(timeout=5)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
