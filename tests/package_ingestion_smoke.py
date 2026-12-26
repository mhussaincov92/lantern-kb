"""Exercise real PDF/DOCX ingestion through the frozen Windows executable.

The test runs a tiny local Ollama-compatible embedding stub, so CI never needs
an Ollama installation or network access.
"""

from __future__ import annotations

import json
import os
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from docx import Document
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject


class EmbeddingHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path != "/api/embeddings":
            self.send_error(404)
            return
        length = int(self.headers.get("Content-Length", "0"))
        request = json.loads(self.rfile.read(length) or b"{}")
        if not request.get("prompt"):
            self.send_error(400, "prompt is required")
            return
        payload = json.dumps({"embedding": [1.0, 0.25, 0.125]}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, _format, *_args):
        pass


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def create_searchable_pdf(path: Path, text: str) -> None:
    writer = PdfWriter()
    page = writer.add_blank_page(width=300, height=300)
    font = DictionaryObject()
    font.update({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    })
    fonts = DictionaryObject()
    fonts[NameObject("/F1")] = writer._add_object(font)
    resources = DictionaryObject()
    resources[NameObject("/Font")] = fonts
    page[NameObject("/Resources")] = resources
    stream = DecodedStreamObject()
    escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream.set_data(f"BT /F1 12 Tf 30 200 Td ({escaped}) Tj ET".encode("ascii"))
    page[NameObject("/Contents")] = writer._add_object(stream)
    with path.open("wb") as handle:
        writer.write(handle)


def request_json(url: str, method: str = "GET") -> dict:
    request = urllib.request.Request(url, method=method)
    with urllib.request.urlopen(request, timeout=5) as response:
        return json.loads(response.read())


def wait_for_health(process: subprocess.Popen, port: int, log_path: Path) -> dict:
    deadline = time.monotonic() + 45
    last_error = None
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(
                f"LanternKB exited with code {process.returncode}. "
                f"Log: {log_path.read_text(encoding='utf-8', errors='replace')}"
            )
        try:
            return request_json(f"http://127.0.0.1:{port}/health")
        except (OSError, urllib.error.URLError, TimeoutError) as exc:
            last_error = exc
            time.sleep(0.5)
    raise RuntimeError(
        f"LanternKB did not become healthy: {last_error}. "
        f"Log: {log_path.read_text(encoding='utf-8', errors='replace')}"
    )


def stop_process(process: subprocess.Popen) -> None:
    if process.poll() is not None:
        return
    try:
        if os.name == "nt":
            process.send_signal(signal.CTRL_BREAK_EVENT)
        else:
            process.terminate()
        process.wait(timeout=12)
    except (OSError, subprocess.TimeoutExpired):
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


def main() -> int:
    if len(sys.argv) != 2:
        raise SystemExit("Usage: package_ingestion_smoke.py PATH_TO_LANTERNKB_EXE")

    executable = Path(sys.argv[1]).resolve()
    if not executable.is_file():
        raise SystemExit(f"Executable not found: {executable}")

    root = Path(os.environ.get("RUNNER_TEMP", Path.cwd())) / "lanternkb-ingestion-smoke"
    if root.exists():
        import shutil
        shutil.rmtree(root)
    stage = root / "application"
    docs = root / "documents"
    data = root / "data"
    stage.mkdir(parents=True)
    docs.mkdir(parents=True)
    data.mkdir(parents=True)
    import shutil
    staged_executable = stage / executable.name
    shutil.copy2(executable, staged_executable)

    pdf_text = "Frozen executable PDF ingestion retained this sentence."
    docx_text = "Frozen executable DOCX ingestion retained this sentence."
    html_text = "Frozen executable HTML ingestion retained this sentence."
    epub_text = "Frozen executable EPUB ingestion retained this sentence."
    create_searchable_pdf(docs / "packaged-reference.pdf", pdf_text)
    docx = Document()
    docx.add_paragraph(docx_text)
    table = docx.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "Packaged table cell"
    table.cell(0, 1).text = "also retained"
    docx.save(docs / "packaged-reference.docx")
    (docs / "packaged-reference.html").write_text(
        f"<html><head><title>Packaged HTML</title></head><body>"
        f"<main><h1>HTML reference</h1><p>{html_text}</p></main></body></html>",
        encoding="utf-8",
    )
    with zipfile.ZipFile(docs / "packaged-reference.epub", "w", zipfile.ZIP_DEFLATED) as book:
        book.writestr(
            "META-INF/container.xml",
            '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            '<rootfiles><rootfile full-path="OPS/package.opf"/></rootfiles></container>',
        )
        book.writestr(
            "OPS/package.opf",
            '<package xmlns="http://www.idpf.org/2007/opf" version="3.0">'
            '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
            '<dc:title>Packaged EPUB</dc:title><dc:creator>CI Author</dc:creator>'
            '</metadata><manifest><item id="c1" href="chapter.xhtml" '
            'media-type="application/xhtml+xml"/></manifest>'
            '<spine><itemref idref="c1"/></spine></package>',
        )
        book.writestr(
            "OPS/chapter.xhtml",
            f'<html xmlns="http://www.w3.org/1999/xhtml"><body>'
            f'<h1>EPUB chapter</h1><p>{epub_text}</p></body></html>',
        )

    embedding_server = ThreadingHTTPServer(("127.0.0.1", 0), EmbeddingHandler)
    embedding_thread = threading.Thread(
        target=embedding_server.serve_forever, daemon=True
    )
    embedding_thread.start()

    app_port = free_port()
    database_path = data / "packaged-knowledge.sqlite3"
    config = {
        "paths": {
            "documents_directory": str(docs),
            "database_file": str(database_path),
        },
        "server": {"host": "127.0.0.1", "port": app_port},
        # This smoke test exercises explicit manual reindex and restart
        # persistence. Keep it deterministic by disabling scheduled scans.
        "ingestion": {
            "auto_scan": {
                "enabled": False,
                "interval_seconds": 300,
                "scan_on_startup": False,
            }
        },
        "upstream": {
            "ollama_url": f"http://127.0.0.1:{embedding_server.server_port}",
            "embedding_model": "ci-test-embedding",
            "default_model": "ci-test-chat-model",
            "fallback_models": ["ci-test-chat-model"],
        },
        "retrieval": {
            "embedding_retries": 1,
            "retry_backoff_seconds": 0,
            "embedding_commit_batch_size": 1,
        },
        "timeouts": {
            "connect_seconds": 2,
            "chat_read_seconds": 5,
            "document_embedding_read_seconds": 5,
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
        for launch_number in (1, 2):
            log_path = root / f"lanternkb-{launch_number}.log"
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

            if launch_number == 1:
                if health.get("documents") != 0 or health.get("chunks") != 0:
                    raise AssertionError(f"Expected an empty initial database: {health}")

                result = request_json(
                    f"http://127.0.0.1:{app_port}/reindex", method="POST"
                )
                if result.get("status") != "imported":
                    raise AssertionError(f"Reindex did not import documents: {result}")
                if result.get("new_documents") != 4:
                    raise AssertionError(f"Expected PDF, DOCX, HTML and EPUB imports: {result}")
                if result.get("searchable_chunks", 0) < 2:
                    raise AssertionError(f"Expected searchable chunks: {result}")
                if not result.get("cache_ready"):
                    raise AssertionError(f"Cache was not published: {result}")

                with sqlite3.connect(database_path) as db:
                    rows = db.execute(
                        "SELECT filename, extracted_text FROM documents ORDER BY filename"
                    ).fetchall()
                stored = {filename: text for filename, text in rows}
                if pdf_text not in stored.get("packaged-reference.pdf", ""):
                    raise AssertionError("PDF text was not stored in SQLite")
                docx_stored = stored.get("packaged-reference.docx", "")
                if docx_text not in docx_stored or '"Column 1"="Packaged table cell" | "Column 2"="also retained"' not in docx_stored:
                    raise AssertionError("DOCX paragraph/table text was not stored in SQLite")
                html_stored = stored.get("packaged-reference.html", "")
                if html_text not in html_stored or "Packaged HTML" not in html_stored:
                    raise AssertionError("HTML content/title was not stored in SQLite")
                epub_stored = stored.get("packaged-reference.epub", "")
                if epub_text not in epub_stored or "Title: Packaged EPUB" not in epub_stored:
                    raise AssertionError("EPUB chapter/metadata was not stored in SQLite")

                # Deliberately remove every original source before restarting.
                for source in docs.iterdir():
                    source.unlink()
                stop_process(process)
                process = None
                log_handle.close()
                log_handle = None
                print(
                    "Packaged /reindex imported PDF, DOCX, HTML and EPUB; "
                    "verified extracted text and table content in SQLite."
                )
            else:
                if health.get("documents") != 4:
                    raise AssertionError(f"Documents did not survive restart: {health}")
                if health.get("chunks", 0) < 2 or health.get("cached_rows", 0) < 2:
                    raise AssertionError(f"Stored embeddings/cache did not survive restart: {health}")
                if health.get("readiness") != "ready" or not health.get("cache_ready"):
                    raise AssertionError(f"Cache was not rebuilt from SQLite: {health}")
                with sqlite3.connect(database_path) as db:
                    count = db.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
                if count != 4:
                    raise AssertionError(f"Expected four durable documents, found {count}")
                print(
                    "Restart loaded all four documents and their searchable vectors "
                    "from SQLite after the original PDF/DOCX/HTML/EPUB files were deleted."
                )
                stop_process(process)
                process = None
                log_handle.close()
                log_handle = None
    finally:
        if process is not None:
            stop_process(process)
        if log_handle is not None:
            log_handle.close()
        embedding_server.shutdown()
        embedding_server.server_close()
        embedding_thread.join(timeout=5)

    print("Packaged executable ingestion and restart-persistence smoke test passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
