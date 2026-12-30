"""Exercise real document ingestion inside the frozen Windows executable.

The harness supplies a tiny local Ollama-compatible embedding endpoint, so CI
can test /reindex without downloading or running an actual language model.
"""

from __future__ import annotations

import argparse
from contextlib import closing
import http.client
import json
import os
import select
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from docx import Document
from pypdf import PdfReader, PdfWriter
from pypdf.generic import (
    DecodedStreamObject,
    DictionaryObject,
    NameObject,
)


PDF_TEXT = "Packaged PDF ingestion preserves this searchable sentence."
DOCX_TEXT = "Packaged DOCX ingestion preserves this searchable sentence."
TABLE_TEXT = '"Column 1"="Frozen executable table content" | "Column 2"="extracted successfully"'
SHUTDOWN_TEXT = "Graceful shutdown preserves an in-flight embedding and SQLite commit."
EMBEDDING = [1.0, 0.0, 0.0]


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


# These legacy environment variables can override the disposable JSON config.
# All LANTERN_KB_* variables are cleared separately because that namespace is
# reserved for application settings and secrets.
_PACKAGED_APP_ENV_OVERRIDES = frozenset(
    {
        "CHAT_COMPLETIONS_URL",
        "CHUNK_SIZE",
        "CHUNK_STEP",
        "DEFAULT_MODEL",
        "DOCS_DIR",
        "DOCUMENT_EMBED_READ_TIMEOUT",
        "EMBED_COMMIT_BATCH_SIZE",
        "EMBED_MAX_RETRIES",
        "EMBED_MODEL",
        "EMBED_RETRY_BACKOFF",
        "EMBEDDING_API_KEY",
        "KB_DATABASE",
        "LOG_LEVEL",
        "MIN_SIMILARITY_SCORE",
        "MODEL_DISCOVERY_API_KEY",
        "MODEL_LIST_CACHE_TTL",
        "MODEL_LIST_TIMEOUT",
        "MODEL_LIST_URL",
        "OLLAMA_CONNECT_TIMEOUT",
        "OLLAMA_READ_TIMEOUT",
        "OLLAMA_URL",
        "QUERY_EMBED_TIMEOUT",
        "TOP_K",
        "UPSTREAM_API_KEY",
        "UPSTREAM_BASE_URL",
    }
)


def packaged_process_environment(
    port: int, config_path: Path | None = None
) -> dict[str, str]:
    """Give the frozen app only the settings owned by this disposable test."""
    environment = os.environ.copy()
    for name in tuple(environment):
        if (
            name.upper().startswith("LANTERN_KB_")
            or name.upper() in _PACKAGED_APP_ENV_OVERRIDES
        ):
            environment.pop(name, None)

    environment["LANTERN_KB_HOST"] = "127.0.0.1"
    environment["LANTERN_KB_PORT"] = str(port)
    if config_path is not None:
        environment["LANTERN_KB_CONFIG"] = str(config_path.resolve())
    return environment


def create_searchable_pdf(path: Path, text: str) -> None:
    writer = PdfWriter()
    page = writer.add_blank_page(width=300, height=300)

    font = DictionaryObject()
    font.update(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    fonts = DictionaryObject()
    fonts[NameObject("/F1")] = writer._add_object(font)
    resources = DictionaryObject()
    resources[NameObject("/Font")] = fonts
    page[NameObject("/Resources")] = resources

    stream = DecodedStreamObject()
    escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream.set_data(
        f"BT /F1 12 Tf 30 200 Td ({escaped}) Tj ET".encode("ascii")
    )
    page[NameObject("/Contents")] = writer._add_object(stream)
    with path.open("wb") as handle:
        writer.write(handle)


class EmbeddingHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    requests_seen = 0
    block_next_request = threading.Event()
    request_started = threading.Event()
    block_request_number: int | None = None
    release_request = threading.Event()
    chat_stream_started = threading.Event()
    chat_stream_closed = threading.Event()
    release_chat_stream = threading.Event()
    chat_payload: dict | None = None

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        payload = json.loads(self.rfile.read(length) or b"{}")

        if self.path == "/v1/chat/completions":
            type(self).chat_payload = payload
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Transfer-Encoding", "chunked")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()

            def write_chunk(data: bytes) -> None:
                self.wfile.write(f"{len(data):X}\r\n".encode("ascii") + data + b"\r\n")
                self.wfile.flush()

            try:
                write_chunk(
                    b'data: {"choices":[{"delta":{"content":"stream-started"}}]}\n\n'
                )
                type(self).chat_stream_started.set()
                while not type(self).release_chat_stream.wait(timeout=0.05):
                    readable, _writable, _errors = select.select(
                        [self.connection], [], [], 0
                    )
                    if readable:
                        try:
                            if self.connection.recv(1, socket.MSG_PEEK) == b"":
                                return
                        except OSError:
                            return
                write_chunk(b"data: [DONE]\n\n")
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                type(self).chat_stream_closed.set()
            return

        if self.path != "/api/embeddings":
            self.send_error(404)
            return
        if not payload.get("prompt"):
            self.send_error(400, "prompt is required")
            return

        type(self).requests_seen += 1
        if (
            type(self).block_request_number is not None
            and type(self).requests_seen == type(self).block_request_number
        ) or type(self).block_next_request.is_set():
            type(self).block_next_request.clear()
            type(self).request_started.set()
            if not type(self).release_request.wait(timeout=30):
                self.send_error(504, "test did not release the controlled embedding request")
                return
        body = json.dumps({"embedding": EMBEDDING}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
            self.wfile.flush()
        except OSError:
            pass

    def log_message(self, _format: str, *_args) -> None:
        pass


def request_json(url: str, method: str = "GET") -> dict:
    request = urllib.request.Request(url, method=method)
    with urllib.request.urlopen(request, timeout=5) as response:
        return json.loads(response.read().decode("utf-8"))


def wait_for_health(port: int, process: subprocess.Popen, log_path: Path) -> dict:
    deadline = time.monotonic() + 60
    last_error = None
    while time.monotonic() < deadline:
        if process.poll() is not None:
            detail = log_path.read_text(encoding="utf-8", errors="replace")
            raise RuntimeError(
                f"LanternKB exited with code {process.returncode}. Log:\n{detail}"
            )
        try:
            payload = request_json(f"http://127.0.0.1:{port}/health")
            if payload.get("status") == "ok":
                return payload
        except (OSError, urllib.error.URLError, TimeoutError) as exc:
            last_error = exc
        time.sleep(0.5)

    detail = log_path.read_text(encoding="utf-8", errors="replace")
    raise RuntimeError(
        f"LanternKB did not become healthy: {last_error}. Log:\n{detail}"
    )


def stop_process(process: subprocess.Popen) -> None:
    if process.poll() is not None:
        return
    try:
        if os.name == "nt":
            # Exercise Uvicorn's real console-signal shutdown path. The process
            # is launched in its own process group so the frozen executable
            # and its one-file child receive the same graceful signal.
            process.send_signal(signal.CTRL_BREAK_EVENT)
        else:
            process.terminate()
        process.wait(timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=10)


def hard_stop_packaged_reindex_smoke(
    executable: Path,
    work_dir: Path,
    embedding_port: int,
) -> None:
    """Hard-kill the frozen EXE between committed candidate-embedding batches."""
    root = work_dir / "packaged hard-stop recovery Ω"
    app_dir = root / "application data"
    docs_dir = root / "source documents"
    data_dir = root / "database data"
    app_dir.mkdir(parents=True, exist_ok=True)
    docs_dir.mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)

    seed_text = "Previously committed packaged knowledge must remain searchable after a hard stop."
    interrupted_text = (
        "An interrupted packaged indexing operation must discard only its "
        "unfinished candidate rows and recover from the canonical text stored "
        "in SQLite. The previous searchable generation must remain intact. "
    ) * 12
    seed_path = docs_dir / "seed-reference.txt"
    interrupted_path = docs_dir / "interrupted-reference.txt"
    seed_path.write_text(seed_text, encoding="utf-8")

    database_path = data_dir / "hard-stop-knowledge.sqlite3"
    config_path = root / "lantern_kb.json"
    port = free_port()
    config = {
        "paths": {
            "document_directories": [str(docs_dir)],
            "database_file": str(database_path),
        },
        "server": {"host": "127.0.0.1", "port": port},
        "ingestion": {
            "auto_scan": {
                "enabled": False,
                "interval_seconds": 300,
                "scan_on_startup": False,
            }
        },
        "upstream": {
            "ollama_url": f"http://127.0.0.1:{embedding_port}",
            "embedding_model": "lanternkb-hard-stop-smoke",
            "default_model": "hard-stop-smoke-model",
            "fallback_models": ["hard-stop-smoke-model"],
        },
        "retrieval": {
            "chunk_size": 128,
            "chunk_step": 128,
            "embedding_retries": 1,
            "retry_backoff_seconds": 0,
            "embedding_commit_batch_size": 1,
            "hybrid": {"enabled": True},
        },
        "timeouts": {
            "connect_seconds": 3,
            "chat_read_seconds": 10,
            "document_embedding_read_seconds": 30,
        },
    }
    config_path.write_text(json.dumps(config, indent=2), encoding="utf-8")

    process: subprocess.Popen | None = None
    log_handle = None
    reindex_thread: threading.Thread | None = None
    reindex_errors: list[BaseException] = []
    reindex_result: dict | None = None

    def database_snapshot(connection: sqlite3.Connection, document_id: int):
        chunks = [
            tuple(row)
            for row in connection.execute(
                """
                SELECT id, chunk_number, start_offset, end_offset, chunk_context,
                       chunk_layout_version, embedding, embedding_model
                FROM chunks
                WHERE document_id = ? AND embedding_model = ?
                ORDER BY chunk_number
                """,
                (document_id, "lanternkb-hard-stop-smoke"),
            )
        ]
        fts = [
            tuple(row)
            for row in connection.execute(
                """
                SELECT rowid, chunk_text, document_id, chunk_number,
                       start_offset, end_offset
                FROM chunks_fts
                WHERE document_id = ?
                ORDER BY rowid
                """,
                (document_id,),
            )
        ]
        state = tuple(
            connection.execute(
                """
                SELECT status, embedding_model, indexed_rows, expected_rows,
                       last_chunk_id
                FROM retrieval_index_state
                WHERE singleton_id = 1
                """
            ).fetchone()
        )
        return chunks, fts, state

    try:
        log_path = root / "packaged-hard-stop-server.log"
        log_handle = log_path.open("w", encoding="utf-8")
        process = subprocess.Popen(
            [str(executable)],
            cwd=str(app_dir),
            env=packaged_process_environment(port, config_path=config_path),
            stdout=log_handle,
            stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
        )
        initial_health = wait_for_health(port, process, log_path)
        if initial_health.get("documents") != 0:
            raise AssertionError(f"Hard-stop database was not empty at startup: {initial_health}")

        seeded = request_json(f"http://127.0.0.1:{port}/reindex", method="POST")
        seed_health = request_json(f"http://127.0.0.1:{port}/health")
        if (
            seed_health.get("documents") != 1
            or seed_health.get("chunks") != 1
            or not seed_health.get("cache_ready")
            or seed_health.get("hybrid_retrieval_index_status") != "ready"
        ):
            raise AssertionError(
                f"Packaged hard-stop seed did not become searchable: "
                f"result={seeded}, health={seed_health}"
            )

        with closing(sqlite3.connect(database_path, timeout=10)) as db:
            seed_document_id = db.execute(
                "SELECT id FROM documents WHERE filename = ?",
                (seed_path.name,),
            ).fetchone()[0]
            original_chunks, original_fts, original_index_state = database_snapshot(
                db, int(seed_document_id)
            )
        if (
            len(original_chunks) != 1
            or len(original_fts) != 1
            or original_index_state[0] != "ready"
        ):
            raise AssertionError(
                "The packaged hard-stop fixture did not establish one ready "
                "committed chunk and one matching FTS row."
            )

        interrupted_path.write_text(interrupted_text, encoding="utf-8")
        EmbeddingHandler.requests_seen = 0
        EmbeddingHandler.block_request_number = 2
        EmbeddingHandler.request_started.clear()
        EmbeddingHandler.release_request.clear()

        def run_interrupted_reindex() -> None:
            nonlocal reindex_result
            try:
                reindex_result = request_json(
                    f"http://127.0.0.1:{port}/reindex", method="POST"
                )
            except BaseException as exc:
                reindex_errors.append(exc)

        reindex_thread = threading.Thread(target=run_interrupted_reindex, daemon=True)
        reindex_thread.start()
        if not EmbeddingHandler.request_started.wait(timeout=15):
            raise AssertionError(
                "The second packaged embedding request did not block after "
                "the first candidate batch."
            )

        with closing(sqlite3.connect(database_path, timeout=10)) as db:
            pending_candidates = int(
                db.execute("SELECT COUNT(*) FROM chunk_rebuild_staging").fetchone()[0]
            )
        if pending_candidates < 1:
            raise AssertionError(
                "The frozen executable reached its second embedding request "
                "without committing the first candidate batch."
            )

        # Kill the complete PyInstaller process tree, not just the launcher.
        # This bypasses Uvicorn lifespan handlers and Python finally blocks.
        if os.name == "nt":
            killed = subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            if killed.returncode != 0 and process.poll() is None:
                raise RuntimeError(
                    f"Could not forcibly terminate the packaged process tree: {killed.stderr}"
                )
        else:
            process.kill()
        process.wait(timeout=15)
        process = None
        # The document's extracted text is already committed to SQLite. Remove
        # the original source before restart so recovery must use stored text.
        interrupted_path.unlink()
        EmbeddingHandler.release_request.set()
        reindex_thread.join(timeout=10)
        if reindex_thread.is_alive():
            raise AssertionError("The blocked client request did not exit after the EXE was killed.")
        if not reindex_errors:
            raise AssertionError("The blocked /reindex request unexpectedly completed after process death.")

        EmbeddingHandler.block_request_number = None
        log_handle.flush()
        log_handle.close()
        log_handle = None

        # Verify the WAL recovered without losing old chunks or ready FTS rows.
        with closing(sqlite3.connect(database_path, timeout=10)) as crashed_db:
            integrity = crashed_db.execute("PRAGMA integrity_check").fetchone()[0]
            staged_rows = int(
                crashed_db.execute("SELECT COUNT(*) FROM chunk_rebuild_staging").fetchone()[0]
            )
            crashed_chunks, crashed_fts, crashed_index_state = database_snapshot(
                crashed_db, int(seed_document_id)
            )
        if integrity != "ok":
            raise AssertionError(f"SQLite integrity failed after hard EXE stop: {integrity}")
        if staged_rows < 1:
            raise AssertionError("Hard stop left no committed candidate staging rows to recover.")
        if (
            crashed_chunks != original_chunks
            or crashed_fts != original_fts
            or crashed_index_state != original_index_state
        ):
            raise AssertionError(
                "Hard stop changed the previously committed chunks, FTS rows, or ready-index state."
            )

        # The fresh process must remove only incomplete candidates, publish
        # the previous knowledge again, and allow /reindex to finish the new file.
        restarted_port = free_port()
        config["server"]["port"] = restarted_port
        config_path.write_text(json.dumps(config, indent=2), encoding="utf-8")
        restarted_log = root / "packaged-hard-stop-restarted.log"
        with restarted_log.open("w", encoding="utf-8") as restarted_handle:
            process = subprocess.Popen(
                [str(executable)],
                cwd=str(app_dir),
                env=packaged_process_environment(
                    restarted_port, config_path=config_path
                ),
                stdout=restarted_handle,
                stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
            )
            restarted_health = wait_for_health(
                restarted_port, process, restarted_log
            )

        if (
            restarted_health.get("documents") != 2
            or restarted_health.get("chunks") != 1
            or not restarted_health.get("cache_ready")
            or restarted_health.get("cached_rows") != 1
            or restarted_health.get("documents_without_chunks") != 1
            or restarted_health.get("readiness") != "degraded"
            or restarted_health.get("hybrid_retrieval_index_status") != "ready"
        ):
            raise AssertionError(
                f"Restart did not retain the previous searchable generation: {restarted_health}"
            )

        with closing(sqlite3.connect(database_path, timeout=10)) as db:
            remaining_staging = int(
                db.execute("SELECT COUNT(*) FROM chunk_rebuild_staging").fetchone()[0]
            )
            recovered_chunks, recovered_fts, recovered_index_state = database_snapshot(
                db, int(seed_document_id)
            )
        if remaining_staging != 0:
            raise AssertionError("Restart did not clear abandoned packaged candidate rows.")
        if (
            recovered_chunks != original_chunks
            or recovered_fts != original_fts
            or recovered_index_state != original_index_state
        ):
            raise AssertionError("Restart changed the previous committed chunk/FTS generation.")

        repaired = request_json(
            f"http://127.0.0.1:{restarted_port}/reindex", method="POST"
        )
        repaired_health = request_json(
            f"http://127.0.0.1:{restarted_port}/health"
        )
        if (
            repaired_health.get("documents") != 2
            or repaired_health.get("chunks", 0) <= 1
            or not repaired_health.get("cache_ready")
            or repaired_health.get("documents_without_chunks") != 0
            or repaired_health.get("readiness") != "ready"
            or repaired_health.get("hybrid_retrieval_index_status") != "ready"
            or repaired_health.get("hybrid_retrieval_indexed_rows")
            != repaired_health.get("hybrid_retrieval_expected_rows")
        ):
            raise AssertionError(
                f"Packaged /reindex did not recover the interrupted document: "
                f"result={repaired}, health={repaired_health}"
            )

        with closing(sqlite3.connect(database_path, timeout=10)) as final_db:
            final_integrity = final_db.execute("PRAGMA integrity_check").fetchone()[0]
            final_staging = int(
                final_db.execute("SELECT COUNT(*) FROM chunk_rebuild_staging").fetchone()[0]
            )
            crash_document_id = final_db.execute(
                "SELECT id FROM documents WHERE filename = ?",
                (interrupted_path.name,),
            ).fetchone()[0]
            crash_chunks = int(
                final_db.execute(
                    """
                    SELECT COUNT(*) FROM chunks
                    WHERE document_id = ? AND embedding_model = ?
                    """,
                    (crash_document_id, "lanternkb-hard-stop-smoke"),
                ).fetchone()[0]
            )
            matching_fts = int(
                final_db.execute(
                    "SELECT COUNT(*) FROM chunks_fts WHERE chunks_fts MATCH ?",
                    ("interrupted",),
                ).fetchone()[0]
            )
        if (
            final_integrity != "ok"
            or final_staging != 0
            or crash_chunks <= 1
            or matching_fts <= 0
        ):
            raise AssertionError(
                "Packaged recovery did not finish cleanly: "
                f"integrity={final_integrity}, staging={final_staging}, "
                f"crash_chunks={crash_chunks}, matching_fts={matching_fts}"
            )

        stop_process(process)
        process.wait(timeout=15)
        process = None
        restart_log_text = restarted_log.read_text(encoding="utf-8", errors="replace")
        if "Application shutdown complete." not in restart_log_text:
            raise AssertionError(
                "Packaged recovery service did not shut down gracefully after repair."
            )
        print("PASS: froze Windows EXE was forcibly stopped between committed embedding batches")
        print("PASS: SQLite WAL recovery retained the previous live chunks and FTS index")
        print("PASS: packaged restart removed only abandoned candidate rows")
        print("PASS: packaged /reindex recovered the interrupted document from SQLite after source deletion")
    finally:
        EmbeddingHandler.release_request.set()
        EmbeddingHandler.block_request_number = None
        if reindex_thread is not None:
            reindex_thread.join(timeout=2)
        if process is not None:
            stop_process(process)
        if log_handle is not None:
            log_handle.close()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--exe", required=True, type=Path)
    parser.add_argument("--work-dir", required=True, type=Path)
    args = parser.parse_args()

    exe = args.exe.resolve()
    work_dir = args.work_dir.resolve()
    if not exe.is_file():
        raise FileNotFoundError(f"Packaged executable not found: {exe}")

    app_dir = work_dir / "app"
    default_app_dir = work_dir / "default-app"
    docs_dir = work_dir / "documents"
    data_dir = work_dir / "data"
    app_dir.mkdir(parents=True, exist_ok=True)
    default_app_dir.mkdir(parents=True, exist_ok=True)
    docs_dir.mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)
    staged_exe = app_dir / "LanternKB.exe"
    shutil.copy2(exe, staged_exe)

    # First launch with no config: prove the frozen executable writes its
    # default JSON and SQLite files beside itself and shuts down cleanly.
    default_exe = default_app_dir / "LanternKB.exe"
    shutil.copy2(exe, default_exe)
    default_port = free_port()
    default_env = packaged_process_environment(default_port)
    default_log = work_dir / "packaged-default-server.log"
    default_process = None
    with default_log.open("w", encoding="utf-8") as default_handle:
        try:
            default_process = subprocess.Popen(
                [str(default_exe)],
                cwd=str(default_app_dir),
                env=default_env,
                stdout=default_handle,
                stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
            )
            default_health = wait_for_health(default_port, default_process, default_log)
            expected_default_db = default_app_dir / "lantern_knowledge.sqlite3"
            if default_health.get("database") != expected_default_db.name:
                raise AssertionError(f"Default database path was not beside the EXE: {default_health}")
            default_config_path = default_app_dir / "lantern_kb.json"
            if not default_config_path.is_file() or not expected_default_db.is_file():
                raise AssertionError("First launch did not create its default config and SQLite files.")
            default_config = json.loads(default_config_path.read_text(encoding="utf-8"))
            default_hybrid = default_config.get("retrieval", {}).get("hybrid", {})
            expected_hybrid_defaults = {
                "enabled": False,
                "semantic_candidate_k": 30,
                "lexical_candidate_k": 30,
                "fused_candidate_k": 20,
                "rrf_constant": 60,
                "lexical_max_query_chars": 512,
                "lexical_max_tokens": 32,
            }
            for key, value in expected_hybrid_defaults.items():
                if default_hybrid.get(key) != value:
                    raise AssertionError(
                        f"First-launch config did not persist retrieval.hybrid.{key}: "
                        f"expected {value!r}, got {default_hybrid.get(key)!r}"
                    )
        finally:
            if default_process is not None:
                stop_process(default_process)
    default_log_text = default_log.read_text(encoding="utf-8", errors="replace")
    if default_process.returncode not in {0, 3} or "Application shutdown complete." not in default_log_text:
        raise AssertionError(
            f"Default packaged server did not shut down cleanly "
            f"(exit={default_process.returncode}). Log:\\n{default_log_text}"
        )

    pdf_path = docs_dir / "package-reference.pdf"
    docx_path = docs_dir / "package-reference.docx"
    create_searchable_pdf(pdf_path, PDF_TEXT)
    document = Document()
    document.add_paragraph(DOCX_TEXT)
    table = document.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "Frozen executable table content"
    table.cell(0, 1).text = "extracted successfully"
    document.save(docx_path)

    # Confirm the generated fixtures really contain extractable source text.
    assert PDF_TEXT in (PdfReader(str(pdf_path)).pages[0].extract_text() or "")
    assert DOCX_TEXT in "\n".join(
        paragraph.text for paragraph in Document(str(docx_path)).paragraphs
    )

    mock_server = ThreadingHTTPServer(("127.0.0.1", 0), EmbeddingHandler)
    mock_port = int(mock_server.server_address[1])
    mock_thread = threading.Thread(target=mock_server.serve_forever, daemon=True)
    mock_thread.start()

    app_port = free_port()
    database_path = data_dir / "packaged-knowledge.sqlite3"
    config_path = app_dir / "lantern_kb.json"
    config = {
        "paths": {
            "documents_directory": str(docs_dir),
            "database_file": str(database_path),
        },
        "server": {"host": "127.0.0.1", "port": app_port},
        # This smoke test exercises explicit manual reindex and graceful
        # shutdown. Disable the independent startup scanner so the manual
        # request cannot race it for the shared ingestion lock.
        "ingestion": {
            "auto_scan": {
                "enabled": False,
                "interval_seconds": 300,
                "scan_on_startup": False,
            }
        },
        "upstream": {
            "ollama_url": f"http://127.0.0.1:{mock_port}",
            "embedding_model": "lanternkb-package-smoke",
            "default_model": "package-smoke-model",
            "fallback_models": ["package-smoke-model"],
        },
        "retrieval": {
            "embedding_retries": 1,
            "retry_backoff_seconds": 0,
            "embedding_commit_batch_size": 1,
            # Exercise FTS5 inside the frozen executable, not just Python CI.
            "hybrid": {"enabled": True},
        },
        "timeouts": {
            "connect_seconds": 3,
            "chat_read_seconds": 10,
            "document_embedding_read_seconds": 10,
        },
    }
    config_path.write_text(json.dumps(config, indent=2), encoding="utf-8")

    log_path = work_dir / "packaged-server.log"
    log_handle = log_path.open("w", encoding="utf-8")
    process = None
    try:
        hard_stop_packaged_reindex_smoke(staged_exe, work_dir, mock_port)
        runtime_env = packaged_process_environment(app_port, config_path=config_path)
        process = subprocess.Popen(
            [str(staged_exe)],
            cwd=str(app_dir),
            env=runtime_env,
            stdout=log_handle,
            stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
        )
        initial_health = wait_for_health(app_port, process, log_path)
        if initial_health.get("documents") != 0:
            raise AssertionError(f"Expected empty initial DB: {initial_health}")

        result = request_json(
            f"http://127.0.0.1:{app_port}/reindex", method="POST"
        )
        expected = {
            "status": "imported",
            "new_documents": 2,
            "documents_in_database": 2,
            "searchable_chunks": 3,
            "cache_ready": True,
            "cache_readiness": "ready",
        }
        for key, value in expected.items():
            if result.get(key) != value:
                raise AssertionError(
                    f"/reindex {key}: expected {value!r}, got {result.get(key)!r}; "
                    f"full response: {result}"
                )
        index_result = result.get("retrieval_index", {})
        if (
            index_result.get("status") != "ready"
            or index_result.get("indexed_rows") != 3
            or index_result.get("expected_rows") != 3
        ):
            raise AssertionError(
                f"Packaged FTS5 index did not become ready after ingestion: {index_result}"
            )
        if EmbeddingHandler.requests_seen < 2:
            raise AssertionError(
                "The executable did not call the controlled embedding endpoint."
            )

        healthy = request_json(f"http://127.0.0.1:{app_port}/health")
        if not healthy.get("cache_ready") or healthy.get("cached_rows") != 3:
            raise AssertionError(f"Cache not ready after ingestion: {healthy}")
        if (
            healthy.get("hybrid_retrieval_enabled") is not True
            or healthy.get("hybrid_retrieval_index_status") != "ready"
            or healthy.get("hybrid_retrieval_indexed_rows") != 3
            or healthy.get("hybrid_retrieval_expected_rows") != 3
        ):
            raise AssertionError(
                f"Packaged hybrid index was not ready for chat retrieval: {healthy}"
            )

        # Hold one real document-embedding request open, signal the packaged
        # server to stop, then release Ollama. Uvicorn must let the active
        # /reindex request finish before closing the application lifespan.
        shutdown_path = docs_dir / "shutdown-reference.txt"
        shutdown_path.write_text(SHUTDOWN_TEXT, encoding="utf-8")
        EmbeddingHandler.request_started.clear()
        EmbeddingHandler.release_request.clear()
        EmbeddingHandler.block_next_request.set()
        reindex_result: dict | None = None
        reindex_errors: list[BaseException] = []

        def run_blocked_reindex() -> None:
            nonlocal reindex_result
            try:
                reindex_result = request_json(
                    f"http://127.0.0.1:{app_port}/reindex", method="POST"
                )
            except BaseException as exc:
                reindex_errors.append(exc)

        reindex_thread = threading.Thread(target=run_blocked_reindex, daemon=True)
        reindex_thread.start()
        if not EmbeddingHandler.request_started.wait(timeout=10):
            EmbeddingHandler.release_request.set()
            raise AssertionError("The controlled embedding request never started.")

        if os.name == "nt":
            process.send_signal(signal.CTRL_BREAK_EVENT)
        else:
            process.terminate()
        # Give the server a moment to enter graceful shutdown before allowing
        # the in-flight upstream request to complete.
        time.sleep(0.25)
        EmbeddingHandler.release_request.set()
        reindex_thread.join(timeout=10)
        if reindex_thread.is_alive():
            raise AssertionError("The in-flight /reindex request did not finish during shutdown.")
        if reindex_errors:
            raise AssertionError(f"In-flight /reindex failed during shutdown: {reindex_errors[0]}")
        if not isinstance(reindex_result, dict) or reindex_result.get("status") != "imported":
            raise AssertionError(f"In-flight /reindex did not complete successfully: {reindex_result}")
        process.wait(timeout=15)
        shutdown_log = log_path.read_text(encoding="utf-8", errors="replace")
        # Uvicorn re-raises the captured Windows SIGBREAK after its lifespan
        # shutdown. Python reports that conventional signal exit as code 3;
        # the server log must independently prove graceful completion.
        if (
            process.returncode not in {0, 3}
            or "Application shutdown complete." not in shutdown_log
            or "Finished server process" not in shutdown_log
        ):
            raise AssertionError(
                f"Graceful shutdown did not complete cleanly "
                f"(exit={process.returncode}). Log:\\n{shutdown_log}"
            )
        process = None

        with closing(sqlite3.connect(database_path)) as db:
            integrity = db.execute("PRAGMA integrity_check").fetchone()[0]
            stored_count = db.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
        if integrity != "ok" or stored_count != 3:
            raise AssertionError(
                f"SQLite was not coherent after active-request shutdown: "
                f"integrity={integrity!r}, documents={stored_count}"
            )
        with closing(sqlite3.connect(database_path)) as db:
            index_state = db.execute(
                """
                SELECT status, embedding_model, indexed_rows, expected_rows
                FROM retrieval_index_state WHERE singleton_id = 1
                """
            ).fetchone()
            fts_rows = db.execute("SELECT COUNT(*) FROM chunks_fts").fetchone()[0]
            fts_match = db.execute(
                "SELECT COUNT(*) FROM chunks_fts WHERE chunks_fts MATCH ?",
                ("Frozen",),
            ).fetchone()[0]
        if (
            index_state != ("ready", "lanternkb-package-smoke", 4, 4)
            or fts_rows != 4
            or fts_match < 1
        ):
            raise AssertionError(
                f"Packaged FTS5 index was not durable after shutdown: "
                f"state={index_state!r}, rows={fts_rows}, match={fts_match}"
            )

        # Create a real SQLite backup copy while the service is stopped, then
        # restart against that copy. This verifies recovery from a separate DB
        # file rather than merely reopening the original working database.
        backup_path = data_dir / "packaged-knowledge-backup.sqlite3"
        with closing(sqlite3.connect(database_path)) as source_db, closing(sqlite3.connect(backup_path)) as backup_db:
            source_db.backup(backup_db)
        with closing(sqlite3.connect(backup_path)) as backup_db:
            backup_integrity = backup_db.execute("PRAGMA integrity_check").fetchone()[0]
            backup_count = backup_db.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
        if backup_integrity != "ok" or backup_count != 3:
            raise AssertionError(
                f"SQLite backup copy was invalid: integrity={backup_integrity!r}, "
                f"documents={backup_count}"
            )
        with closing(sqlite3.connect(backup_path)) as backup_db:
            backup_index_state = backup_db.execute(
                """
                SELECT status, embedding_model, indexed_rows, expected_rows
                FROM retrieval_index_state WHERE singleton_id = 1
                """
            ).fetchone()
            backup_fts_rows = backup_db.execute(
                "SELECT COUNT(*) FROM chunks_fts"
            ).fetchone()[0]
        if (
            backup_index_state != ("ready", "lanternkb-package-smoke", 4, 4)
            or backup_fts_rows != 4
        ):
            raise AssertionError(
                f"SQLite backup did not preserve the FTS5 index: "
                f"state={backup_index_state!r}, rows={backup_fts_rows}"
            )

        # Delete the originals and restart the frozen service from the separate
        # backup copy. Startup must rebuild its cache from SQLite alone.
        for source in docs_dir.iterdir():
            source.unlink()
        runtime_config = json.loads(config_path.read_text(encoding="utf-8"))
        runtime_config["paths"]["database_file"] = str(backup_path)
        config_path.write_text(json.dumps(runtime_config, indent=2), encoding="utf-8")

        restarted_log = work_dir / "packaged-server-restarted.log"
        with restarted_log.open("w", encoding="utf-8") as restarted_handle:
            process = subprocess.Popen(
                [str(staged_exe)],
                cwd=str(app_dir),
                env=runtime_env,
                stdout=restarted_handle,
                stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
            )
            restarted_health = wait_for_health(app_port, process, restarted_log)

        if restarted_health.get("database") != backup_path.name:
            raise AssertionError(
                f"Restart did not use the separate SQLite backup copy: {restarted_health}"
            )
        if (
            restarted_health.get("documents") != 3
            or restarted_health.get("chunks") != 4
            or not restarted_health.get("cache_ready")
            or restarted_health.get("cached_rows") != 4
        ):
            raise AssertionError(
                f"SQLite-backup restart did not restore the cache: {restarted_health}"
            )
        if (
            restarted_health.get("hybrid_retrieval_enabled") is not True
            or restarted_health.get("hybrid_retrieval_index_status") != "ready"
            or restarted_health.get("hybrid_retrieval_indexed_rows") != 4
            or restarted_health.get("hybrid_retrieval_expected_rows") != 4
        ):
            raise AssertionError(
                f"SQLite-backup restart did not restore ready hybrid retrieval: {restarted_health}"
            )
        with closing(sqlite3.connect(backup_path)) as db:
            restarted_index_state = db.execute(
                """
                SELECT status, embedding_model, indexed_rows, expected_rows
                FROM retrieval_index_state WHERE singleton_id = 1
                """
            ).fetchone()
            restarted_fts_rows = db.execute(
                "SELECT COUNT(*) FROM chunks_fts"
            ).fetchone()[0]
            restarted_fts_match = db.execute(
                "SELECT COUNT(*) FROM chunks_fts WHERE chunks_fts MATCH ?",
                ("Frozen",),
            ).fetchone()[0]
        if (
            restarted_index_state != ("ready", "lanternkb-package-smoke", 4, 4)
            or restarted_fts_rows != 4
            or restarted_fts_match < 1
        ):
            raise AssertionError(
                f"Restart from the SQLite backup lost its FTS5 index: "
                f"state={restarted_index_state!r}, rows={restarted_fts_rows}, "
                f"match={restarted_fts_match}"
            )

        with closing(sqlite3.connect(backup_path)) as db:
            stored = "\n".join(
                row[0]
                for row in db.execute(
                    "SELECT extracted_text FROM documents ORDER BY filename"
                )
            )
        for expected_text in (PDF_TEXT, DOCX_TEXT, TABLE_TEXT, SHUTDOWN_TEXT):
            if expected_text not in stored:
                raise AssertionError(
                    f"SQLite did not retain {expected_text!r}. Stored text: {stored!r}"
                )

        # Now leave a real proxied chat stream open and shut down the packaged
        # server. Uvicorn should disconnect the downstream client, which must
        # cancel the HTTPX upstream stream and release the mock server handler.
        EmbeddingHandler.chat_stream_started.clear()
        EmbeddingHandler.chat_stream_closed.clear()
        EmbeddingHandler.release_chat_stream.clear()
        chat_status: int | None = None
        chat_body = bytearray()
        chat_errors: list[BaseException] = []
        chat_client_started = threading.Event()

        def run_blocked_chat_stream() -> None:
            nonlocal chat_status
            request = urllib.request.Request(
                f"http://127.0.0.1:{app_port}/v1/chat/completions",
                data=json.dumps({
                    "model": "package-smoke-model",
                    "stream": True,
                    "messages": [{"role": "user", "content": "active stream shutdown test"}],
                }).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            try:
                with urllib.request.urlopen(request, timeout=10) as response:
                    chat_status = response.status
                    first_line = response.readline()
                    chat_body.extend(first_line)
                    chat_client_started.set()
                    try:
                        chat_body.extend(response.read())
                    except http.client.IncompleteRead as exc:
                        chat_body.extend(exc.partial)
            except BaseException as exc:
                chat_errors.append(exc)
                chat_client_started.set()

        chat_thread = threading.Thread(target=run_blocked_chat_stream, daemon=True)
        chat_thread.start()
        if not EmbeddingHandler.chat_stream_started.wait(timeout=10):
            EmbeddingHandler.release_chat_stream.set()
            raise AssertionError("The controlled upstream chat stream never started.")
        if not chat_client_started.wait(timeout=10):
            EmbeddingHandler.release_chat_stream.set()
            raise AssertionError("The downstream client never received the chat stream.")
        if chat_status != 200 or b"stream-started" not in chat_body:
            EmbeddingHandler.release_chat_stream.set()
            raise AssertionError(
                f"Packaged chat stream did not start successfully: "
                f"status={chat_status}, body={bytes(chat_body)!r}, errors={chat_errors!r}"
            )
        captured_payload = EmbeddingHandler.chat_payload or {}
        system_context = "\\n".join(
            str(message.get("content", ""))
            for message in captured_payload.get("messages", [])
            if isinstance(message, dict) and message.get("role") == "system"
        )
        if not any(text in system_context for text in (PDF_TEXT, DOCX_TEXT, SHUTDOWN_TEXT)):
            EmbeddingHandler.release_chat_stream.set()
            raise AssertionError(
                "The restarted service did not retrieve imported text from the separate SQLite backup copy."
            )

        stop_process(process)
        process.wait(timeout=15)
        chat_thread.join(timeout=10)
        if chat_thread.is_alive():
            EmbeddingHandler.release_chat_stream.set()
            raise AssertionError("The downstream chat stream did not close during server shutdown.")
        if not EmbeddingHandler.chat_stream_closed.wait(timeout=5):
            EmbeddingHandler.release_chat_stream.set()
            raise AssertionError("The upstream HTTPX stream was not closed during server shutdown.")
        restarted_shutdown_log = restarted_log.read_text(encoding="utf-8", errors="replace")
        if "Hybrid RRF retrieval keep rank=" not in restarted_shutdown_log:
            raise AssertionError(
                "Packaged chat did not execute the hybrid RRF context-retrieval path."
            )
        if (
            process.returncode not in {0, 3}
            or "Application shutdown complete." not in restarted_shutdown_log
            or "Finished server process" not in restarted_shutdown_log
        ):
            raise AssertionError(
                f"Server did not finish cleanly after active chat stream "
                f"(exit={process.returncode}). Log:\\n{restarted_shutdown_log}"
            )
        process = None

        with closing(sqlite3.connect(backup_path)) as db:
            final_integrity = db.execute("PRAGMA integrity_check").fetchone()[0]
        if final_integrity != "ok":
            raise AssertionError(f"SQLite backup integrity changed after chat-stream shutdown: {final_integrity}")
        if not database_path.is_file():
            raise AssertionError("The original SQLite database disappeared during backup recovery testing.")

        print("PASS: frozen EXE extracted and imported PDF and DOCX through /reindex")
        print("PASS: /reindex called the controlled local embedding endpoint")
        print("PASS: SQLite retained extracted text after source-file deletion")
        print("PASS: graceful shutdown waited for an active /reindex embedding request")
        print("PASS: SQLite integrity and committed document data survived active-request shutdown")
        print("PASS: a separate SQLite backup copy restored all imported knowledge and cache vectors")
        print("PASS: restarted frozen EXE rebuilt a ready cache from the backup copy")
        print("PASS: active packaged chat shutdown closed the downstream and upstream streams")
        print("PASS: SQLite integrity remained OK after active chat-stream shutdown")
        print(f"Original database preserved: {database_path}")
        print(f"Verified recovery database: {backup_path}")
        return 0
    finally:
        # Release controlled upstream handlers even when an assertion fails,
        # so the test harness itself cannot leave non-daemon server threads.
        EmbeddingHandler.release_request.set()
        EmbeddingHandler.release_chat_stream.set()
        if process is not None:
            stop_process(process)
        log_handle.close()
        mock_server.shutdown()
        mock_server.server_close()
        mock_thread.join(timeout=5)


if __name__ == "__main__":
    raise SystemExit(main())
