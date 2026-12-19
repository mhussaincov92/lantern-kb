"""
Lantern local knowledge-base service.

Lantern continues to use:
  GET  /v1/models
  POST /v1/chat/completions
  POST /reindex

Documents are imported into SQLite. Once imported, the original source file
is not needed for retrieval. Missing source files are never treated as deletions.
"""

from __future__ import annotations

import asyncio
import csv
import hashlib
import json
import logging
import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

import numpy as np
import requests
from docx import Document
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pypdf import PdfReader

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

OLLAMA_URL = os.getenv("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
EMBED_MODEL = os.getenv("EMBED_MODEL", "nomic-embed-text")
DEFAULT_MODEL = os.getenv(
    "DEFAULT_MODEL", "huihui_ai/gemma-4-abliterated:E4b-qat"
)
FALLBACK_MODELS = [
    "huihui_ai/gemma-4-abliterated:E4b-qat",
    "gemma4:e4b",
]

BASE_DIR = Path(os.getenv("LANTERN_KB_DIR", Path(__file__).resolve().parent))
DOCS_DIR = Path(os.getenv("DOCS_DIR", BASE_DIR / "docs"))
DATABASE_FILE = Path(
    os.getenv("KB_DATABASE", BASE_DIR / "lantern_knowledge.sqlite3")
)

CHUNK_SIZE = int(os.getenv("CHUNK_SIZE", "850"))
CHUNK_STEP = int(os.getenv("CHUNK_STEP", "700"))
AUTO_IMPORT_ON_CHAT = os.getenv("AUTO_IMPORT_ON_CHAT", "true").lower() in {
    "1", "true", "yes", "on"
}
MIN_SIMILARITY_SCORE = float(os.getenv("MIN_SIMILARITY_SCORE", "0.42"))
TOP_K = int(os.getenv("TOP_K", "5"))
EMBED_MAX_RETRIES = int(os.getenv("EMBED_MAX_RETRIES", "3"))
EMBED_RETRY_BACKOFF = float(os.getenv("EMBED_RETRY_BACKOFF", "1.0"))
EMBED_COMMIT_BATCH_SIZE = max(1, int(os.getenv("EMBED_COMMIT_BATCH_SIZE", "4")))

SUPPORTED_EXTS = {
    ".txt", ".md", ".log", ".pdf", ".docx", ".csv", ".json"
}

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(message)s",
)
log = logging.getLogger("lantern-kb")

app = FastAPI(title="Lantern Knowledge Base", version="2.0.5")
import_lock = threading.Lock()
_thread_http = threading.local()


def get_http_session() -> requests.Session:
    session = getattr(_thread_http, "session", None)
    if session is None:
        session = requests.Session()
        _thread_http.session = session
    return session


# ---------------------------------------------------------------------------
# SQLite storage
# ---------------------------------------------------------------------------

def connect_db() -> sqlite3.Connection:
    DATABASE_FILE.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(DATABASE_FILE, timeout=30)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA busy_timeout = 30000")
    return connection


@contextmanager
def database() -> Iterator[sqlite3.Connection]:
    connection = connect_db()
    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def initialise_database() -> None:
    with database() as db:
        db.execute("PRAGMA journal_mode = WAL")
        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS documents (
                id              INTEGER PRIMARY KEY,
                content_hash    TEXT NOT NULL UNIQUE,
                filename        TEXT NOT NULL,
                extracted_text  TEXT NOT NULL,
                imported_at     TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS source_files (
                path            TEXT PRIMARY KEY,
                document_id     INTEGER NOT NULL,
                file_mtime_ns   INTEGER NOT NULL,
                file_size       INTEGER NOT NULL,
                imported_at     TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(document_id) REFERENCES documents(id)
            );

            CREATE TABLE IF NOT EXISTS chunks (
                id              INTEGER PRIMARY KEY,
                document_id     INTEGER NOT NULL,
                chunk_number    INTEGER NOT NULL,
                start_offset    INTEGER NOT NULL,
                end_offset      INTEGER NOT NULL,
                embedding       BLOB NOT NULL,
                embedding_model TEXT NOT NULL,
                FOREIGN KEY(document_id) REFERENCES documents(id)
                    ON DELETE CASCADE,
                UNIQUE(document_id, chunk_number, embedding_model)
            );

            CREATE INDEX IF NOT EXISTS idx_chunks_document
                ON chunks(document_id);
            CREATE INDEX IF NOT EXISTS idx_chunks_embedding_model
                ON chunks(embedding_model);
            """
        )
    log.info("Knowledge database ready: %s", DATABASE_FILE)


# ---------------------------------------------------------------------------
# Document extraction and chunking
# ---------------------------------------------------------------------------

def extract_file_text(path: Path) -> str:
    extension = path.suffix.lower()

    if extension in {".txt", ".md", ".log"}:
        return path.read_text(encoding="utf-8", errors="replace")

    if extension == ".pdf":
        reader = PdfReader(str(path))
        return "\n".join(page.extract_text() or "" for page in reader.pages)

    if extension == ".docx":
        doc = Document(str(path))
        parts = [paragraph.text for paragraph in doc.paragraphs if paragraph.text.strip()]
        for table in doc.tables:
            for row in table.rows:
                cells = [cell.text.strip() for cell in row.cells]
                row_text = " | ".join(cell for cell in cells if cell)
                if row_text:
                    parts.append(row_text)
        return "\n".join(parts)

    if extension == ".csv":
        with path.open("r", encoding="utf-8-sig", errors="replace", newline="") as file:
            reader = csv.reader(file)
            return "\n".join(
                ", ".join(row)
                for row in reader
                if any(cell.strip() for cell in row)
            )

    if extension == ".json":
        with path.open("r", encoding="utf-8-sig", errors="replace") as file:
            return json.dumps(json.load(file), indent=2, ensure_ascii=False)

    return ""


def split_into_chunks(text: str) -> list[tuple[int, int, str]]:
    """Return character offsets and excerpts; chunk text is not duplicated in SQLite."""
    cleaned = text.strip()
    if not cleaned:
        return []

    step = max(1, CHUNK_STEP)
    size = max(1, CHUNK_SIZE)

    pieces = []
    for start in range(0, len(cleaned), step):
        raw_piece = cleaned[start : start + size]
        left_trim = len(raw_piece) - len(raw_piece.lstrip())
        right_edge = len(raw_piece.rstrip())
        excerpt_start = start + left_trim
        excerpt_end = start + right_edge
        if excerpt_end > excerpt_start:
            pieces.append(
                (excerpt_start, excerpt_end, cleaned[excerpt_start:excerpt_end])
            )
        if start + size >= len(cleaned):
            break
    return pieces


# ---------------------------------------------------------------------------
# Ollama embeddings & vector helpers
# ---------------------------------------------------------------------------

def embed_text(text: str, timeout: int | None = 120) -> np.ndarray:
    last_exc: Exception | None = None
    attempts = max(1, EMBED_MAX_RETRIES)
    session = get_http_session()

    for attempt in range(1, attempts + 1):
        try:
            response = session.post(
                f"{OLLAMA_URL}/api/embeddings",
                json={"model": EMBED_MODEL, "prompt": text},
                timeout=timeout,
            )
            response.raise_for_status()
            payload = response.json()
            vector = payload.get("embedding")

            if not isinstance(vector, list) or not vector:
                raise ValueError(
                    f"Ollama returned an invalid embedding response: {payload!r}"
                )

            result = np.asarray(vector, dtype=np.float32)
            if result.ndim != 1 or not np.isfinite(result).all():
                raise ValueError("Ollama returned an invalid or non-finite embedding.")
            norm = float(np.linalg.norm(result))
            if norm == 0.0 or not np.isfinite(norm):
                raise ValueError("Ollama returned a zero or non-finite norm embedding.")
            return result
        except requests.RequestException as exc:
            last_exc = exc
            if attempt < attempts:
                sleep_for = EMBED_RETRY_BACKOFF * (2 ** (attempt - 1))
                log.warning(
                    "Embedding attempt %d/%d failed (%s); retrying in %.1fs",
                    attempt,
                    attempts,
                    exc,
                    sleep_for,
                )
                time.sleep(sleep_for)
            else:
                raise

    raise RuntimeError(f"Embedding failed after {attempts} attempts: {last_exc}")


def decode_and_normalize_blob(
    blob: bytes | memoryview | None,
    expected_dim: int | None,
    chunk_id: int | str,
    document_id: int,
) -> np.ndarray | None:
    if blob is None:
        log.warning(
            "Skipping missing embedding BLOB for doc=%s chunk=%s",
            document_id,
            chunk_id,
        )
        return None

    raw = bytes(blob)
    if len(raw) == 0 or (len(raw) % 4) != 0:
        log.warning(
            "Skipping malformed embedding BLOB (bytes=%d) for doc=%s chunk=%s",
            len(raw),
            document_id,
            chunk_id,
        )
        return None

    vector = np.frombuffer(raw, dtype="<f4").copy()
    if vector.ndim != 1 or vector.size == 0:
        log.warning(
            "Skipping empty/invalid embedding shape %s for doc=%s chunk=%s",
            vector.shape,
            document_id,
            chunk_id,
        )
        return None

    if expected_dim is not None and vector.shape[0] != expected_dim:
        log.warning(
            "Skipping incompatible embedding dimension (%s vs %d) for doc=%s chunk=%s",
            vector.shape,
            expected_dim,
            document_id,
            chunk_id,
        )
        return None

    if not np.isfinite(vector).all():
        log.warning(
            "Skipping non-finite embedding vector for doc=%s chunk=%s",
            document_id,
            chunk_id,
        )
        return None

    norm = float(np.linalg.norm(vector))
    if norm == 0.0 or not np.isfinite(norm):
        log.warning(
            "Skipping zero/invalid-norm embedding vector for doc=%s chunk=%s",
            document_id,
            chunk_id,
        )
        return None

    return vector / norm


# ---------------------------------------------------------------------------
# Importing & SQLite-backed incremental embedding backfill
# ---------------------------------------------------------------------------

def _flush_chunk_batch(
    db: sqlite3.Connection,
    batch: list[tuple[int, int, int, int, bytes, str]],
) -> None:
    if not batch:
        return
    db.execute("BEGIN IMMEDIATE")
    try:
        db.executemany(
            """
            INSERT INTO chunks
                (document_id, chunk_number, start_offset,
                 end_offset, embedding, embedding_model)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(document_id, chunk_number, embedding_model)
            DO UPDATE SET
                start_offset = excluded.start_offset,
                end_offset = excluded.end_offset,
                embedding = excluded.embedding
            """,
            batch,
        )
        db.commit()
    except Exception:
        db.rollback()
        raise


def _ensure_document_chunks(
    db: sqlite3.Connection,
    document_id: int,
    filename: str,
    extracted_text: str,
    model_name: str,
    force: bool = False,
    reference_dim: int | None = None,
) -> tuple[bool, int, int, int | None]:
    """
    Ensure every expected chunk for document_id exists and has a valid,
    finite, non-zero, dimension-consistent embedding under model_name.

    Commits in small batches so interrupted imports preserve completed work.
    Returns (did_work, chunks_written, chunk_failures, updated_reference_dim).
    """
    pieces = split_into_chunks(extracted_text)
    if not pieces:
        return (False, 0, 0, reference_dim)

    existing_rows = db.execute(
        """
        SELECT chunk_number, start_offset, end_offset, embedding
        FROM chunks
        WHERE document_id = ? AND embedding_model = ?
        """,
        (document_id, model_name),
    ).fetchall()
    existing_by_num = {int(r["chunk_number"]): r for r in existing_rows}

    dim_ref = reference_dim
    if dim_ref is None and not force:
        for r in existing_rows:
            norm_vec = decode_and_normalize_blob(
                r["embedding"], None, f"#{r['chunk_number']}", document_id
            )
            if norm_vec is not None:
                dim_ref = int(norm_vec.shape[0])
                break

    pending_work: list[tuple[int, int, int, str]] = []
    for number, (start_offset, end_offset, piece) in enumerate(pieces, start=1):
        current = existing_by_num.get(number)
        needs_embed = force or current is None
        if not needs_embed and current is not None:
            if (
                int(current["start_offset"]) != start_offset
                or int(current["end_offset"]) != end_offset
            ):
                needs_embed = True
            else:
                norm_vec = decode_and_normalize_blob(
                    current["embedding"],
                    dim_ref,
                    f"#{number}",
                    document_id,
                )
                if norm_vec is None:
                    needs_embed = True

        if needs_embed:
            pending_work.append((number, start_offset, end_offset, piece))

    if not pending_work:
        return (False, 0, 0, dim_ref)

    batch: list[tuple[int, int, int, int, bytes, str]] = []
    written = 0
    chunk_failures = 0

    for number, start_offset, end_offset, piece in pending_work:
        try:
            vec = embed_text(piece).astype("<f4")
            if dim_ref is None:
                dim_ref = int(vec.shape[0])
            elif vec.shape[0] != dim_ref:
                raise ValueError(
                    f"Embedding dimension mismatch: expected {dim_ref}, "
                    f"received {vec.shape[0]} for doc={document_id}, "
                    f"chunk={number}"
                )
            batch.append(
                (
                    document_id,
                    number,
                    start_offset,
                    end_offset,
                    vec.tobytes(),
                    model_name,
                )
            )
            if len(batch) >= EMBED_COMMIT_BATCH_SIZE:
                _flush_chunk_batch(db, batch)
                written += len(batch)
                batch.clear()
        except Exception:
            chunk_failures += 1
            log.exception(
                "Failed embedding chunk %d for doc=%d (%s) model=%s",
                number,
                document_id,
                filename,
                model_name,
            )
            if batch:
                try:
                    _flush_chunk_batch(db, batch)
                    written += len(batch)
                    batch.clear()
                except Exception:
                    log.exception(
                        "Failed flushing partial batch for doc=%d (%s)",
                        document_id,
                        filename,
                    )

    if batch:
        try:
            _flush_chunk_batch(db, batch)
            written += len(batch)
            batch.clear()
        except Exception:
            chunk_failures += len(batch)
            log.exception(
                "Failed flushing final batch for doc=%d (%s)",
                document_id,
                filename,
            )

    return (written > 0, written, chunk_failures, dim_ref)


def import_documents(force: bool = False) -> dict:
    """
    Import new or changed files from DOCS_DIR into SQLite (single document
    registration path), then ensure every SQLite document has valid chunks for
    EMBED_MODEL—even if original source files are missing.
    """
    DOCS_DIR.mkdir(parents=True, exist_ok=True)

    with import_lock:
        imported = 0
        unchanged = 0
        duplicates = 0
        skipped = 0
        failures = 0
        backfilled_docs = 0
        backfilled_chunks = 0

        paths = sorted(
            path for path in DOCS_DIR.rglob("*")
            if path.is_file() and path.suffix.lower() in SUPPORTED_EXTS
        )

        db = connect_db()
        try:
            for path in paths:
                try:
                    stat = path.stat()
                    source_path = str(path.resolve())

                    if not force:
                        previous = db.execute(
                            """
                            SELECT file_mtime_ns, file_size
                            FROM source_files WHERE path = ?
                            """,
                            (source_path,),
                        ).fetchone()

                        if (
                            previous
                            and previous["file_mtime_ns"] == stat.st_mtime_ns
                            and previous["file_size"] == stat.st_size
                        ):
                            unchanged += 1
                            continue

                    extracted = extract_file_text(path).strip()
                    if not extracted:
                        log.warning("No extractable text; skipped %s", path.name)
                        skipped += 1
                        continue

                    content_hash = hashlib.sha256(
                        extracted.encode("utf-8")
                    ).hexdigest()

                    db.execute("BEGIN IMMEDIATE")
                    try:
                        existing = db.execute(
                            "SELECT id FROM documents WHERE content_hash = ?",
                            (content_hash,),
                        ).fetchone()

                        if existing:
                            document_id = int(existing["id"])
                            duplicates += 1
                        else:
                            cursor = db.execute(
                                """
                                INSERT INTO documents
                                    (content_hash, filename, extracted_text)
                                VALUES (?, ?, ?)
                                """,
                                (content_hash, path.name, extracted),
                            )
                            document_id = int(cursor.lastrowid)
                            imported += 1

                        db.execute(
                            """
                            INSERT INTO source_files
                                (path, document_id, file_mtime_ns, file_size, imported_at)
                            VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)
                            ON CONFLICT(path) DO UPDATE SET
                                document_id = excluded.document_id,
                                file_mtime_ns = excluded.file_mtime_ns,
                                file_size = excluded.file_size,
                                imported_at = CURRENT_TIMESTAMP
                            """,
                            (source_path, document_id, stat.st_mtime_ns, stat.st_size),
                        )
                        db.commit()
                    except Exception:
                        db.rollback()
                        raise

                    log.info("Registered/verified: %s", path.name)

                except Exception:
                    failures += 1
                    log.exception("Could not import %s", path)

            # Single embedding/backfill pass across all SQLite documents so new
            # documents are never embedded twice when force=True, and missing
            # source files never cause deletions.
            docs_to_check = db.execute(
                "SELECT id, filename, extracted_text FROM documents ORDER BY id"
            ).fetchall()

            reference_dim: int | None = None
            for doc_row in docs_to_check:
                doc_id = int(doc_row["id"])
                try:
                    did_work, written, chunk_failures, reference_dim = (
                        _ensure_document_chunks(
                            db=db,
                            document_id=doc_id,
                            filename=doc_row["filename"],
                            extracted_text=doc_row["extracted_text"],
                            model_name=EMBED_MODEL,
                            force=force,
                            reference_dim=reference_dim,
                        )
                    )
                    if chunk_failures:
                        failures += chunk_failures
                    if did_work:
                        backfilled_docs += 1
                        backfilled_chunks += written
                        log.info(
                            "Backfilled %d chunk(s) for doc=%d (%s) model=%s",
                            written,
                            doc_id,
                            doc_row["filename"],
                            EMBED_MODEL,
                        )
                except Exception:
                    failures += 1
                    log.exception(
                        "Failed backfilling embeddings for doc=%d (%s)",
                        doc_id,
                        doc_row["filename"],
                    )

            document_count = db.execute(
                "SELECT COUNT(*) AS count FROM documents"
            ).fetchone()["count"]
            chunk_count = db.execute(
                "SELECT COUNT(*) AS count FROM chunks WHERE embedding_model = ?",
                (EMBED_MODEL,),
            ).fetchone()["count"]
        finally:
            db.close()

        did_any_work = bool(imported or backfilled_docs or backfilled_chunks)
        if failures > 0:
            status = "partial" if did_any_work else "error"
        elif did_any_work:
            status = "imported"
        else:
            status = "unchanged"

        result = {
            "status": status,
            "new_documents": imported,
            "backfilled_documents": backfilled_docs,
            "backfilled_chunks": backfilled_chunks,
            "duplicate_contents": duplicates,
            "unchanged_sources": unchanged,
            "skipped_sources": skipped,
            "failed_sources": failures,
            "documents_in_database": document_count,
            "searchable_chunks": chunk_count,
            "database": str(DATABASE_FILE),
        }
        log.info("Import check: %s", result)
        return result


# ---------------------------------------------------------------------------
# Retrieval (two-stage: score embeddings first, fetch text only for top_k)
# ---------------------------------------------------------------------------

def retrieve(
    query: str,
    top_k: int = TOP_K,
    min_score: float = MIN_SIMILARITY_SCORE,
) -> str:
    if AUTO_IMPORT_ON_CHAT:
        try:
            import_documents()
        except Exception:
            log.exception("Automatic document import failed; searching stored data.")

    clean_query = query.replace("/no_think", "").strip()
    if len(clean_query) < 3:
        return ""

    try:
        query_vector = embed_text(clean_query, timeout=60)
    except Exception:
        log.exception("Query embedding failed; continuing without RAG context.")
        return ""

    query_norm = float(np.linalg.norm(query_vector))
    if query_norm == 0.0 or not np.isfinite(query_norm):
        return ""
    query_vector = query_vector / query_norm
    expected_dim = int(query_vector.shape[0])

    with database() as db:
        rows = db.execute(
            """
            SELECT id, document_id, chunk_number, start_offset,
                   end_offset, embedding
            FROM chunks
            WHERE embedding_model = ?
            """,
            (EMBED_MODEL,),
        ).fetchall()

    if not rows:
        log.info("Knowledge database contains no searchable chunks yet.")
        return ""

    candidates: list[tuple[float, int, int, int, int]] = []
    for row in rows:
        chunk_id = int(row["id"])
        doc_id = int(row["document_id"])
        norm_vec = decode_and_normalize_blob(
            row["embedding"], expected_dim, chunk_id, doc_id
        )
        if norm_vec is None:
            continue

        score = float(np.dot(norm_vec, query_vector))
        if not np.isfinite(score):
            continue
        candidates.append(
            (
                score,
                doc_id,
                int(row["chunk_number"]),
                int(row["start_offset"]),
                int(row["end_offset"]),
            )
        )

    candidates.sort(key=lambda item: item[0], reverse=True)
    limit = max(1, top_k)
    selected_meta = [
        item for item in candidates[:limit] if item[0] >= min_score
    ]

    if not selected_meta:
        log.info("No stored passages met the similarity threshold.")
        return ""

    doc_ids = sorted({item[1] for item in selected_meta})
    placeholders = ",".join("?" for _ in doc_ids)
    with database() as db:
        doc_rows = db.execute(
            f"SELECT id, filename, extracted_text FROM documents WHERE id IN ({placeholders})",
            doc_ids,
        ).fetchall()

    docs_by_id = {
        int(r["id"]): (r["filename"], r["extracted_text"]) for r in doc_rows
    }

    formatted_parts = []
    log.info("Knowledge search: %r (threshold=%.2f)", clean_query, min_score)
    for score, doc_id, chunk_number, start_offset, end_offset in selected_meta:
        doc_entry = docs_by_id.get(doc_id)
        if not doc_entry:
            continue
        filename, extracted_text = doc_entry
        excerpt = extracted_text[start_offset:end_offset]
        log.info("  KEEP %.3f | %s | chunk %s", score, filename, chunk_number)
        formatted_parts.append(
            f"[Source: {filename}, section {chunk_number}]\n{excerpt}"
        )

    return "\n\n---\n\n".join(formatted_parts)


# ---------------------------------------------------------------------------
# Lantern-compatible API
# ---------------------------------------------------------------------------

@app.on_event("startup")
def startup() -> None:
    initialise_database()
    try:
        import_documents()
    except Exception:
        log.exception("Initial document import failed; service will remain available.")


@app.get("/health")
def health() -> dict:
    with database() as db:
        documents = db.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
        chunks = db.execute(
            "SELECT COUNT(*) FROM chunks WHERE embedding_model = ?",
            (EMBED_MODEL,),
        ).fetchone()[0]
    return {
        "status": "ok",
        "documents": documents,
        "chunks": chunks,
        "database": str(DATABASE_FILE),
    }


@app.post("/reindex")
def reindex(force: bool = False):
    try:
        return JSONResponse(import_documents(force=force))
    except Exception as exc:
        log.exception("Import/reindex failed")
        raise HTTPException(status_code=502, detail=f"Import failed: {exc}") from exc


@app.get("/v1/models")
def list_models() -> dict:
    models = []
    try:
        response = get_http_session().get(f"{OLLAMA_URL}/api/tags", timeout=3)
        response.raise_for_status()
        for model in response.json().get("models", []):
            name = model.get("name", "")
            if name and "embed" not in name.lower():
                models.append(name)
    except Exception:
        log.warning("Could not retrieve Ollama model list; using fallback models.")

    if not models:
        models = FALLBACK_MODELS

    return {
        "object": "list",
        "data": [
            {
                "id": f"{model}-kb",
                "object": "model",
                "cached": True,
                "loaded": True,
            }
            for model in models
        ],
    }


def extract_user_text(messages: list) -> tuple[int | None, str]:
    for index in range(len(messages) - 1, -1, -1):
        message = messages[index]
        if not isinstance(message, dict) or message.get("role") != "user":
            continue

        content = message.get("content", "")
        if isinstance(content, str):
            return index, content

        if isinstance(content, list):
            text_parts = [
                part.get("text", "")
                for part in content
                if isinstance(part, dict) and part.get("type") == "text"
            ]
            return index, " ".join(text_parts)

        return index, ""
    return None, ""


@app.post("/v1/chat/completions")
async def chat_completions(request: Request):
    try:
        body = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Request body must be valid JSON.") from exc

    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Request body must be a JSON object.")

    messages = body.get("messages")
    if not isinstance(messages, list):
        raise HTTPException(status_code=400, detail="'messages' must be a list.")

    requested_model = str(body.get("model") or DEFAULT_MODEL)
    actual_model = (
        requested_model[:-3]
        if requested_model.endswith("-kb")
        else requested_model
    )

    last_user_index, user_text = extract_user_text(messages)
    context = await asyncio.to_thread(retrieve, user_text)

    outgoing_messages = list(messages)
    if context and last_user_index is not None:
        original_message = dict(outgoing_messages[last_user_index])
        original_content = original_message.get("content", "")

        instruction = (
            "Answer the user's question using the local knowledge-base excerpts "
            "below when they are relevant. Do not invent facts or citations. "
            "When using an excerpt, identify its source filename and section. "
            "If the excerpts do not contain the answer, say so.\n\n"
            "=== LOCAL KNOWLEDGE BASE ===\n"
            f"{context}\n"
            "============================\n\n"
            "User question:\n"
        )

        if isinstance(original_content, str):
            original_message["content"] = instruction + original_content
        elif isinstance(original_content, list):
            original_message["content"] = [
                {"type": "text", "text": instruction},
                *original_content,
            ]
        else:
            original_message["content"] = instruction + str(original_content)

        outgoing_messages[last_user_index] = original_message

    payload = dict(body)
    payload["model"] = actual_model
    payload["messages"] = outgoing_messages
    payload.setdefault("stream", True)

    if not payload["stream"]:
        def synchronous_chat():
            response = get_http_session().post(
                f"{OLLAMA_URL}/v1/chat/completions",
                json=payload,
                timeout=(10, None),
            )
            response.raise_for_status()
            return response.json()

        try:
            result = await asyncio.to_thread(synchronous_chat)
            return JSONResponse(result)
        except requests.RequestException as exc:
            detail = str(exc)
            if getattr(exc, "response", None) is not None:
                detail = exc.response.text[:1000]
            raise HTTPException(
                status_code=502, detail=f"Upstream Ollama error: {detail}"
            ) from exc
        except Exception as exc:
            log.exception("Non-streaming chat failed")
            raise HTTPException(status_code=502, detail=f"Chat failed: {exc}") from exc

    def event_stream():
        try:
            with get_http_session().post(
                f"{OLLAMA_URL}/v1/chat/completions",
                json=payload,
                stream=True,
                timeout=(10, None),
            ) as response:
                if not response.ok:
                    error_text = response.text[:1000]
                    yield (
                        "data: "
                        + json.dumps(
                            {
                                "error": {
                                    "message": error_text,
                                    "status": response.status_code,
                                }
                            }
                        )
                        + "\n\n"
                    )
                    yield "data: [DONE]\n\n"
                    return

                for line in response.iter_lines(decode_unicode=True):
                    if line is not None:
                        yield line + "\n"
        except requests.RequestException as exc:
            log.exception("Streaming request to Ollama failed")
            yield (
                "data: "
                + json.dumps({"error": {"message": str(exc)}})
                + "\n\n"
            )
            yield "data: [DONE]\n\n"

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},