"""Exercise the frozen LanternKB executable on public Parkgate/Coventry PDFs.

The fixture set deliberately covers a parent letter plus a blank form, native
policy text, dense multi-column tables/visual panels, and an Ofsted report.
Only public documents are downloaded at test time; no user-uploaded files are
committed to the repository or sent to an external service.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from pypdf import PdfReader

from package_ocr_smoke import (
    EmbeddingHandler,
    assert_no_extracted_onnx_models,
    free_port,
    normalise,
    request_json,
    stop_process,
    wait_for_health,
)


PARKGATE = "https://www.parkgate-coventry.org.uk"
SAMPLES = (
    {
        "filename": "parkgate-parent-governor-letter.pdf",
        "url": f"{PARKGATE}/attachments/download.asp?file=316&type=pdf",
        "phrases": (
            "23rd October 2026",
            "The role of a parent governor",
            "Parent Governor Nomination Form",
            "Candidate address and contact number",
            "Use this space to outline why you would make an excellent Parent Governor.",
        ),
        "unique_marker": "Parent Governor Nomination Form",
        "minimum_pages": 2,
    },
    {
        "filename": "parkgate-pshe-policy.pdf",
        "url": (
            f"{PARKGATE}/_site/data/files/documents/"
            "B089F2010834C9E3252894877C177B95.pdf"
        ),
        "phrases": (
            "Personal, Social and Health Education Policy 2024 - 2025",
            "The Right to learn",
            "The Right to be safe",
            "The Right to be respected",
            "Health and Wellbeing",
            "School of Sanctuary",
        ),
        "unique_marker": "School of Sanctuary concepts will be taught and promoted within the PSHE curriculum",
        "minimum_pages": 2,
    },
    {
        "filename": "parkgate-teaching-learning-policy.pdf",
        "url": (
            f"{PARKGATE}/_site/data/files/policies/"
            "F91E82A3FBA3A06A40F08BA846104D2E.pdf"
        ),
        "phrases": (
            "Teaching and Learning, Curriculum Planning and Assessment Policy",
            "Our Aims",
            "Our Values",
            "We would like our parents and carers to",
            "Positive Learning Behaviour",
        ),
        "unique_marker": "Positive Learning Behaviour",
        "minimum_pages": 3,
    },
    {
        "filename": "parkgate-relationship-behaviour-policy.pdf",
        "url": (
            f"{PARKGATE}/_site/data/files/documents/"
            "FBCFE4ADC971BF106E58FDE74BD97363.pdf"
        ),
        "phrases": (
            "Relationship, Behaviour and Welfare Policy 2024-25",
            "Our Vision",
            "Our Values",
            "The Right to be respected",
            "communication of need",
        ),
        "unique_marker": "communication of need",
        "minimum_pages": 3,
    },
    {
        "filename": "parkgate-ofsted-report-2025.pdf",
        "url": "https://files.ofsted.gov.uk/v1/file/50276130",
        "phrases": (
            "Inspection dates",
            "11 and 12 March 2025",
            "Parkgate Primary School has taken effective action",
            "The Parkgate Promise",
            "Outcomes in mathematics are stronger than those nationally",
        ),
        "unique_marker": "The Parkgate Promise",
        "minimum_pages": 3,
    },
)


def download_pdf(url: str, destination: Path) -> int:
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "LanternKB-Public-PDF-Smoke-Test/1.0",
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


def create_configuration(stage: Path, docs: Path, database: Path, port: int, embedding_port: int) -> None:
    config = {
        "paths": {
            "documents_directory": str(docs),
            "database_file": str(database),
        },
        "server": {"host": "127.0.0.1", "port": port},
        "ingestion": {
            "pdf_ocr": {
                "enabled": True,
                "language": "en",
                "dpi": 220,
                "max_page_pixels": 12_000_000,
                "max_pages": 2_000,
            },
            "auto_scan": {
                "enabled": False,
                "interval_seconds": 300,
                "scan_on_startup": False,
            },
        },
        "upstream": {
            "ollama_url": f"http://127.0.0.1:{embedding_port}",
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
    ) / "lanternkb-public-pdf-smoke"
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
    page_counts = {}
    for sample in SAMPLES:
        destination = docs / sample["filename"]
        size = download_pdf(sample["url"], destination)
        reader = PdfReader(str(destination))
        page_count = len(reader.pages)
        if page_count < sample["minimum_pages"] or page_count > 250:
            raise AssertionError(
                f"Unexpected page count for {sample['filename']}: {page_count}"
            )
        page_counts[sample["filename"]] = page_count
        manifest.append(
            {
                "filename": sample["filename"],
                "bytes": size,
                "pages": page_count,
            }
        )

    embedding_server = __import__(
        "http.server", fromlist=["ThreadingHTTPServer"]
    ).ThreadingHTTPServer(("127.0.0.1", 0), EmbeddingHandler)
    embedding_thread = threading.Thread(
        target=embedding_server.serve_forever, daemon=True
    )
    embedding_thread.start()

    app_port = free_port()
    database_path = data / "parkgate-public-pdfs.sqlite3"
    create_configuration(
        stage, docs, database_path, app_port, embedding_server.server_port
    )

    runtime_roots_before = set(Path(__import__("tempfile").gettempdir()).glob("_MEI*"))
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

        # OCR across five multi-page public policy/report PDFs can take
        # longer than the short health-check timeout used by the synthetic
        # smoke tests. Allow the real-document batch to finish before judging
        # extraction results.
        result = request_json(
            f"http://127.0.0.1:{app_port}/reindex",
            method="POST",
            timeout=300,
        )
        expected_count = len(SAMPLES)
        if (
            result.get("status") != "imported"
            or result.get("new_documents") != expected_count
            or result.get("failed_sources", 0)
            or result.get("indexing_failures", 0)
        ):
            app_log = log_path.read_text(encoding="utf-8", errors="replace")
            raise AssertionError(
                f"Public PDF import failed: {result}\n"
                f"Frozen executable log:\n{app_log[-24000:]}"
            )

        with sqlite3.connect(database_path) as db:
            document_rows = db.execute(
                "SELECT filename, extracted_text FROM documents ORDER BY filename"
            ).fetchall()
            block_rows = db.execute(
                """
                SELECT sf.path, sb.page_number, sb.block_type, sb.block_json
                FROM source_blocks AS sb
                JOIN source_files AS sf ON sf.path = sb.source_path
                ORDER BY sf.path, sb.block_index
                """
            ).fetchall()
            page_span_rows = db.execute(
                """
                SELECT sf.path, se.page_spans_json
                FROM source_extractions AS se
                JOIN source_files AS sf ON sf.path = se.source_path
                """
            ).fetchall()

        documents = {filename: text for filename, text in document_rows}
        if set(documents) != {sample["filename"] for sample in SAMPLES}:
            raise AssertionError(
                "Imported document set differs from the public PDF test manifest: "
                f"{sorted(documents)}"
            )

        block_data = {}
        for path, page_number, block_type, block_json in block_rows:
            block_data.setdefault(Path(path).name, []).append(
                {
                    "page": page_number,
                    "block_type": block_type,
                    "data": json.loads(block_json),
                }
            )
        page_span_data = {
            Path(path).name: json.loads(spans_json)
            for path, spans_json in page_span_rows
        }

        results = []
        for sample in SAMPLES:
            filename = sample["filename"]
            extracted = documents[filename]
            extracted_normalised = normalise(extracted)
            matched = [
                phrase for phrase in sample["phrases"]
                if normalise(phrase) in extracted_normalised
            ]
            missed = [
                phrase for phrase in sample["phrases"]
                if normalise(phrase) not in extracted_normalised
            ]
            if missed:
                raise AssertionError(
                    f"{filename} lost expected PDF content. Missing: {missed}. "
                    f"Extracted text starts: {extracted[:5000]!r}"
                )

            marker = normalise(sample["unique_marker"])
            marker_count = extracted_normalised.count(marker)
            if marker_count != 1:
                marker_tokens = sample["unique_marker"].split()
                marker_pattern = re.compile(
                    r"(?<![A-Za-z0-9])"
                    + r"[^A-Za-z0-9]+".join(re.escape(token) for token in marker_tokens)
                    + r"(?![A-Za-z0-9])",
                    flags=re.IGNORECASE,
                )
                contexts = [
                    extracted[max(0, match.start() - 180):match.end() + 180]
                    for match in marker_pattern.finditer(extracted)
                ]
                # Diagnostic-only evidence: show the source block type and
                # provenance for the duplicated marker. The marker-count
                # acceptance condition above remains exactly one occurrence.
                diagnostic_blocks = []
                for block_index, item in enumerate(block_data.get(filename, [])):
                    if item["page"] != 1:
                        continue
                    data = item["data"]
                    block_text = str(
                        data.get("text")
                        or json.dumps(data, ensure_ascii=False)
                    )
                    compact = normalise(block_text)
                    if (
                        data.get("kind") == "ocr"
                        or any(
                            term in compact
                            for term in (
                                "school", "sanctuary", "pshe",
                                "curriculum", "planning",
                            )
                        )
                    ):
                        flattened = re.sub(r"\s+", " ", block_text).strip()
                        diagnostic_blocks.append(
                            {
                                "block_index": block_index,
                                "page": item["page"],
                                "block_type": item["block_type"],
                                "kind": data.get("kind"),
                                "location": data.get("location"),
                                "characters": len(block_text),
                                "text": flattened[:1400],
                            }
                        )
                raise AssertionError(
                    f"{filename} contains a duplicated or missing unique marker "
                    f"{sample['unique_marker']!r}: count={marker_count}. "
                    f"Occurrence contexts: {contexts!r}. "
                    f"Source block diagnostics: {diagnostic_blocks!r}"
                )

            blocks = block_data.get(filename, [])
            ocr_count = sum(
                item["data"].get("kind") == "ocr" for item in blocks
            )
            table_count = sum(
                item["block_type"] == "table"
                or item["data"].get("kind") == "table"
                for item in blocks
            )

            page_two_provenance = False
            if filename == "parkgate-parent-governor-letter.pdf":
                # The heading is printed across two lines in the source form.
                # Inspect actual text fields, not JSON-escaped block payloads,
                # and require that the matching text block belongs to page 2.
                page_two_text = "\\n".join(
                    str(item["data"].get("text", ""))
                    for item in blocks
                    if item["page"] == 2 and isinstance(item["data"], dict)
                )
                page_two_provenance = (
                    normalise("Parent Governor Nomination Form")
                    in normalise(page_two_text)
                )
                if not page_two_provenance:
                    raise AssertionError(
                        "The parent-governor nomination heading was not found "
                        "in page-2 text blocks. "
                        f"Page-2 blocks: {page_two_text[:3000]!r}; "
                        f"page spans: {page_span_data.get(filename, [])!r}"
                    )

            if filename == "parkgate-teaching-learning-policy.pdf" and table_count == 0:
                raise AssertionError(
                    "The teaching and learning policy no longer exposes its "
                    "native column/table structure as table blocks."
                )

            results.append(
                {
                    "filename": filename,
                    "pages": page_counts[filename],
                    "extracted_characters": len(extracted),
                    "expected_phrases": len(sample["phrases"]),
                    "matched_phrases": len(matched),
                    "ocr_blocks": ocr_count,
                    "table_blocks": table_count,
                    "page_spans": len(page_span_data.get(filename, [])),
                    "page_two_form_provenance": (
                        page_two_provenance
                        if filename == "parkgate-parent-governor-letter.pdf"
                        else None
                    ),
                }
            )

        assert_no_extracted_onnx_models(runtime_roots_before)
        print("Public Parkgate PDF manifest:")
        print(json.dumps(manifest, indent=2))
        print("Frozen executable extraction results:")
        print(json.dumps(results, indent=2))
        print(
            "PASS: the frozen Windows executable imported all five official "
            "Parkgate/Coventry PDFs, retained their key text and page-2 form "
            "content, preserved table structure, avoided duplicate text, and "
            "kept the ONNX models inside its executable."
        )
    finally:
        if process is not None:
            stop_process(process)
        if log_handle is not None:
            log_handle.close()
        embedding_server.shutdown()
        embedding_server.server_close()
        embedding_thread.join(timeout=5)


if __name__ == "__main__":
    raise SystemExit(main())
