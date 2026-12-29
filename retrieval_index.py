"""Derived, rebuildable SQLite FTS5 index for LanternKB retrieval.

SQLite documents/chunks remain authoritative. This module owns only the
lexical side index and its restartable build state; it never reads source files
or contacts an embedding provider. Its `embedding_model` key is the caller's
persistent embedding-space identity, not a provider request/model name.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import re
import sqlite3
from typing import Callable, Iterator

# The FTS5 physical schema is unchanged. Existing version-2 rows remain valid
# for legacy chunks (their chunk_context is empty); row-aware replacements
# update their FTS rows atomically alongside the new SQLite chunk rows.
INDEX_VERSION = 2
FTS_TABLE = "chunks_fts"
STATE_TABLE = "retrieval_index_state"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def initialise_schema(db: sqlite3.Connection) -> None:
    """Create only the small state table; FTS5 is feature-probed separately."""
    db.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {STATE_TABLE} (
            singleton_id       INTEGER PRIMARY KEY CHECK (singleton_id = 1),
            index_version      INTEGER NOT NULL,
            embedding_model    TEXT NOT NULL,
            status             TEXT NOT NULL CHECK (
                status IN ('building', 'ready', 'dirty', 'unsupported', 'degraded')
            ),
            last_chunk_id      INTEGER NOT NULL DEFAULT 0,
            indexed_rows       INTEGER NOT NULL DEFAULT 0,
            expected_rows      INTEGER NOT NULL DEFAULT 0,
            started_at         TEXT,
            ready_at           TEXT,
            updated_at         TEXT NOT NULL,
            error_category     TEXT
        )
        """
    )


def _table_exists(db: sqlite3.Connection, table_name: str) -> bool:
    row = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table_name,),
    ).fetchone()
    return row is not None


def _fts5_available(db: sqlite3.Connection) -> bool:
    """Probe the actual SQLite runtime without leaving a permanent object."""
    probe_name = "lantern_fts5_capability_probe"
    try:
        db.execute(
            f"CREATE VIRTUAL TABLE temp.{probe_name} USING fts5(probe_text)"
        )
        db.execute(f"DROP TABLE temp.{probe_name}")
        return True
    except sqlite3.Error:
        try:
            db.execute(f"DROP TABLE IF EXISTS temp.{probe_name}")
        except sqlite3.Error:
            pass
        return False


def _fts_row_count(db: sqlite3.Connection) -> int:
    return int(db.execute(f"SELECT COUNT(*) FROM {FTS_TABLE}").fetchone()[0])


def _chunk_row_count(db: sqlite3.Connection, embedding_model: str) -> int:
    return int(
        db.execute(
            "SELECT COUNT(*) FROM chunks WHERE embedding_model = ?",
            (embedding_model,),
        ).fetchone()[0]
    )


def _state_row(db: sqlite3.Connection):
    return db.execute(
        f"SELECT * FROM {STATE_TABLE} WHERE singleton_id = 1"
    ).fetchone()


def _write_state(
    db: sqlite3.Connection,
    *,
    embedding_model: str,
    status: str,
    last_chunk_id: int = 0,
    indexed_rows: int = 0,
    expected_rows: int = 0,
    started_at: str | None = None,
    ready_at: str | None = None,
    error_category: str | None = None,
) -> None:
    now = _utc_now()
    db.execute(
        f"""
        INSERT INTO {STATE_TABLE} (
            singleton_id, index_version, embedding_model, status,
            last_chunk_id, indexed_rows, expected_rows, started_at,
            ready_at, updated_at, error_category
        )
        VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(singleton_id) DO UPDATE SET
            index_version = excluded.index_version,
            embedding_model = excluded.embedding_model,
            status = excluded.status,
            last_chunk_id = excluded.last_chunk_id,
            indexed_rows = excluded.indexed_rows,
            expected_rows = excluded.expected_rows,
            started_at = excluded.started_at,
            ready_at = excluded.ready_at,
            updated_at = excluded.updated_at,
            error_category = excluded.error_category
        """,
        (
            INDEX_VERSION,
            embedding_model,
            status,
            int(last_chunk_id),
            int(indexed_rows),
            int(expected_rows),
            started_at,
            ready_at,
            now,
            error_category,
        ),
    )


def mark_dirty(db: sqlite3.Connection, embedding_model: str) -> bool:
    """Invalidate a ready/building index inside the caller's chunk transaction."""
    state = _state_row(db)
    if state is None or state["embedding_model"] != embedding_model:
        return False
    if state["index_version"] != INDEX_VERSION:
        return False
    if state["status"] not in {"ready", "building"}:
        return False
    db.execute(
        f"""
        UPDATE {STATE_TABLE}
        SET status = 'dirty', updated_at = ?, error_category = 'chunk_set_changed'
        WHERE singleton_id = 1
        """,
        (_utc_now(),),
    )
    return True


def get_status(connection_factory: Callable[[], object]) -> dict[str, object] | None:
    """Return value-free index state for diagnostics; absent means not built."""
    try:
        with connection_factory() as db:
            initialise_schema(db)
            row = _state_row(db)
            if row is None:
                return None
            return {
                "index_version": int(row["index_version"]),
                "embedding_model": str(row["embedding_model"]),
                "embedding_identity": str(row["embedding_model"]),
                "status": str(row["status"]),
                "last_chunk_id": int(row["last_chunk_id"]),
                "indexed_rows": int(row["indexed_rows"]),
                "expected_rows": int(row["expected_rows"]),
                "started_at": row["started_at"],
                "ready_at": row["ready_at"],
                "updated_at": str(row["updated_at"]),
                "error_category": row["error_category"],
            }
    except sqlite3.Error:
        return {"status": "degraded", "error_category": "state_read_failed"}



_QUERY_TOKEN_PATTERN = re.compile(r"(?u)/?[^\W_][\w]*(?:[._:/-][\w]+)*")
MAX_LEXICAL_CANDIDATES = 256


def build_match_expression(
    query: str,
    *,
    max_query_chars: int = 512,
    max_tokens: int = 32,
) -> tuple[str | None, str, int]:
    """Build a bounded, parameterisable FTS expression from untrusted query text.

    Every token is double-quoted, so FTS operators and punctuation in the
    original query cannot become executable MATCH syntax. Dotted identifiers
    remain quoted phrases; the configured tokenizer treats dots as phrase
    separators while preserving underscores, colons, slashes and hyphens.
    """
    if not isinstance(query, str):
        return None, "invalid_query", 0
    if (
        isinstance(max_query_chars, bool)
        or not isinstance(max_query_chars, int)
        or max_query_chars < 1
    ):
        raise ValueError("max_query_chars must be a positive integer")
    if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or max_tokens < 1:
        raise ValueError("max_tokens must be a positive integer")

    cleaned = query.strip()
    if not cleaned:
        return None, "empty_query", 0
    if len(cleaned) > max_query_chars:
        return None, "query_too_long", 0

    tokens = _QUERY_TOKEN_PATTERN.findall(cleaned)
    if not tokens:
        return None, "no_search_terms", 0
    if len(tokens) > max_tokens:
        return None, "too_many_tokens", len(tokens)

    unique_tokens = []
    seen = set()
    for token in tokens:
        folded = token.casefold()
        if folded not in seen:
            seen.add(folded)
            unique_tokens.append(token)

    expression = " OR ".join(
        '"' + token.replace('"', '""') + '"'
        for token in unique_tokens
    )
    return expression, "ready", len(unique_tokens)


def _ocr_confusable_identifier_tokens(query: str) -> tuple[str, ...]:
    """Find identifier-like query tokens where one OCR glyph may be confused."""
    tokens = _QUERY_TOKEN_PATTERN.findall(query)
    identifiers = []
    for token in tokens:
        if (
            len(token) >= 4
            and any(char.isalpha() for char in token)
            and any(char.isdigit() for char in token)
            and token.casefold() not in {item.casefold() for item in identifiers}
        ):
            identifiers.append(token)
        if len(identifiers) >= 3:
            break
    return tuple(identifiers)


_OCR_CONFUSABLE_GLYPHS = {
    "O": "0",
    "0": "O",
    "I": "1",
    "1": "I",
    "B": "8",
    "8": "B",
    "S": "5",
    "5": "S",
    "Z": "2",
    "2": "Z",
}


def _ocr_confusable_variants(token: str, *, limit: int = 12) -> tuple[str, ...]:
    """Produce bounded one-character variants; never rewrite stored text."""
    variants = []
    seen = {token.casefold()}
    for index, character in enumerate(token):
        replacement = _OCR_CONFUSABLE_GLYPHS.get(character.upper())
        if replacement is None:
            continue
        if character.isalpha() and character.islower():
            replacement = replacement.lower()
        candidate = token[:index] + replacement + token[index + 1:]
        folded = candidate.casefold()
        if folded not in seen:
            seen.add(folded)
            variants.append(candidate)
        if len(variants) >= limit:
            break
    return tuple(variants)


def search_lexical_candidates(
    connection_factory: Callable[[], object],
    embedding_model: str,
    query: str,
    *,
    limit: int = 30,
    max_query_chars: int = 512,
    max_tokens: int = 32,
) -> dict[str, object]:
    """Return BM25 candidates plus a clearly labelled OCR-confusable fallback.

    Exact identifier matches always take precedence. Only when an identifier
    token has no exact index match are bounded one-character O/0, I/1, B/8,
    S/5 or Z/2 alternatives searched. Fallback candidates are tagged so the
    caller can tell the user to verify the original scan; canonical extracted
    text and stored identifiers are never silently rewritten.
    """
    if not isinstance(embedding_model, str) or not embedding_model.strip():
        raise ValueError("embedding_model must be a non-empty string")
    if (
        isinstance(limit, bool)
        or not isinstance(limit, int)
        or not 1 <= limit <= MAX_LEXICAL_CANDIDATES
    ):
        raise ValueError(
            f"limit must be an integer between 1 and {MAX_LEXICAL_CANDIDATES}"
        )

    expression, query_status, token_count = build_match_expression(
        query,
        max_query_chars=max_query_chars,
        max_tokens=max_tokens,
    )
    if expression is None:
        return {
            "status": query_status,
            "candidates": [],
            "candidate_count": 0,
            "token_count": token_count,
            "error_category": None,
        }

    model_name = embedding_model.strip()
    try:
        with connection_factory() as db:
            state = _state_row(db)
            if (
                state is None
                or int(state["index_version"]) != INDEX_VERSION
                or state["embedding_model"] != model_name
                or state["status"] != "ready"
                or int(state["indexed_rows"]) != int(state["expected_rows"])
            ):
                return {
                    "status": "not_ready",
                    "candidates": [],
                    "candidate_count": 0,
                    "token_count": token_count,
                    "error_category": "index_not_ready",
                }

            def fetch_rows(match_expression: str, row_limit: int):
                return db.execute(
                    f"""
                    SELECT
                        c.id AS chunk_id,
                        c.document_id,
                        c.chunk_number,
                        c.start_offset,
                        c.end_offset,
                        c.chunk_context,
                        {FTS_TABLE}.chunk_text AS indexed_text,
                        bm25({FTS_TABLE}) AS bm25_score
                    FROM {FTS_TABLE}
                    JOIN chunks AS c ON c.id = {FTS_TABLE}.rowid
                    WHERE {FTS_TABLE} MATCH ?
                      AND c.embedding_model = ?
                      AND CAST({FTS_TABLE}.document_id AS INTEGER) = c.document_id
                      AND CAST({FTS_TABLE}.chunk_number AS INTEGER) = c.chunk_number
                      AND CAST({FTS_TABLE}.start_offset AS INTEGER) = c.start_offset
                      AND CAST({FTS_TABLE}.end_offset AS INTEGER) = c.end_offset
                    ORDER BY bm25_score ASC,
                             c.document_id ASC,
                             c.chunk_number ASC,
                             c.start_offset ASC,
                             c.end_offset ASC
                    LIMIT ?
                    """,
                    (match_expression, model_name, row_limit),
                ).fetchall()

            exact_rows = fetch_rows(expression, limit)
            fallback_variants: dict[str, str] = {}
            for identifier in _ocr_confusable_identifier_tokens(query):
                exact_identifier_expression, _status, _count = build_match_expression(
                    identifier, max_query_chars=max_query_chars, max_tokens=1
                )
                if exact_identifier_expression is None:
                    continue
                if fetch_rows(exact_identifier_expression, 1):
                    continue
                for variant in _ocr_confusable_variants(identifier):
                    fallback_variants.setdefault(variant.casefold(), identifier)

            fallback_rows = []
            if fallback_variants:
                variant_expression = " OR ".join(
                    '"' + variant.replace('"', '""') + '"'
                    for variant in fallback_variants
                )
                fallback_rows = fetch_rows(variant_expression, limit)

        merged_rows: dict[tuple[int, int, int, int], dict[str, object]] = {}
        ordered_keys: list[tuple[int, int, int, int]] = []
        for row in fallback_rows:
            key = (
                int(row["document_id"]),
                int(row["chunk_number"]),
                int(row["start_offset"]),
                int(row["end_offset"]),
            )
            indexed_text = str(row["indexed_text"] or "")
            matched_variant = next(
                (
                    variant for variant in fallback_variants
                    if variant in indexed_text.casefold()
                ),
                "",
            )
            if not matched_variant:
                continue
            merged_rows[key] = {
                "row": row,
                "ocr_confusable_match": True,
                "ocr_confusable_query": fallback_variants[matched_variant],
                "ocr_confusable_indexed_variant": matched_variant,
            }
            ordered_keys.append(key)

        for row in exact_rows:
            key = (
                int(row["document_id"]),
                int(row["chunk_number"]),
                int(row["start_offset"]),
                int(row["end_offset"]),
            )
            if key not in merged_rows:
                merged_rows[key] = {
                    "row": row,
                    "ocr_confusable_match": False,
                    "ocr_confusable_query": "",
                    "ocr_confusable_indexed_variant": "",
                }
                ordered_keys.append(key)

        candidates = []
        for rank, key in enumerate(ordered_keys[:limit], start=1):
            record = merged_rows[key]
            row = record["row"]
            document_id, chunk_number, start_offset, end_offset = key
            candidates.append(
                {
                    "chunk_id": int(row["chunk_id"]),
                    "document_id": document_id,
                    "chunk_number": chunk_number,
                    "start_offset": start_offset,
                    "end_offset": end_offset,
                    "chunk_context": str(row["chunk_context"] or ""),
                    "passage_key": key,
                    "rank": rank,
                    "bm25_score": float(row["bm25_score"]),
                    "ocr_confusable_match": bool(record["ocr_confusable_match"]),
                    "ocr_confusable_query": str(record["ocr_confusable_query"]),
                    "ocr_confusable_indexed_variant": str(
                        record["ocr_confusable_indexed_variant"]
                    ),
                }
            )

        return {
            "status": "ready",
            "candidates": candidates,
            "candidate_count": len(candidates),
            "token_count": token_count,
            "error_category": None,
        }
    except sqlite3.Error:
        return {
            "status": "degraded",
            "candidates": [],
            "candidate_count": 0,
            "token_count": token_count,
            "error_category": "lexical_query_failed",
        }


def prepare_document_chunk_replacement(
    db: sqlite3.Connection,
    embedding_model: str,
) -> bool:
    """Return whether the active FTS rows can be updated in the caller's transaction."""
    state = _state_row(db)
    if (
        state is not None
        and int(state["index_version"]) == INDEX_VERSION
        and state["embedding_model"] == embedding_model
        and state["status"] == "ready"
        and int(state["indexed_rows"]) == int(state["expected_rows"])
        and _chunk_row_count(db, embedding_model) == int(state["expected_rows"])
        and _table_exists(db, FTS_TABLE)
        and _fts_row_count(db) == int(state["indexed_rows"])
    ):
        return True

    # An interrupted FTS build cannot remain marked ready while authoritative
    # chunk rows are being swapped. The caller will safely rebuild it later.
    if state is not None and state["embedding_model"] == embedding_model:
        db.execute(
            f"""
            UPDATE {STATE_TABLE}
            SET status = 'dirty', updated_at = ?, error_category = 'chunk_layout_changed'
            WHERE singleton_id = 1
            """,
            (_utc_now(),),
        )
    return False


def remove_document_from_ready_index(
    db: sqlite3.Connection,
    document_id: int,
    embedding_model: str,
) -> None:
    """Remove old FTS rows before their authoritative chunk rows are replaced."""
    db.execute(
        f"""
        DELETE FROM {FTS_TABLE}
        WHERE rowid IN (
            SELECT id FROM chunks
            WHERE document_id = ? AND embedding_model = ?
        )
        """,
        (int(document_id), embedding_model),
    )


def index_document_chunks_in_transaction(
    db: sqlite3.Connection,
    document_id: int,
    embedding_model: str,
) -> None:
    """Insert replacement chunk passages into an already-ready FTS index.

    This must run in the same SQLite transaction that replaced the chunk rows.
    It raises on any mismatch so the caller can roll back both FTS and chunks.
    """
    state = _state_row(db)
    if (
        state is None
        or int(state["index_version"]) != INDEX_VERSION
        or state["embedding_model"] != embedding_model
        or state["status"] != "ready"
        or not _table_exists(db, FTS_TABLE)
    ):
        raise RuntimeError("lexical_index_not_ready_for_atomic_replacement")

    cursor = db.execute(
        """
        SELECT
            c.id, c.document_id, c.chunk_number, c.start_offset, c.end_offset,
            COALESCE(c.chunk_context, '') AS chunk_context,
            substr(
                d.extracted_text,
                c.start_offset + 1,
                c.end_offset - c.start_offset
            ) AS excerpt
        FROM chunks AS c
        JOIN documents AS d ON d.id = c.document_id
        WHERE c.document_id = ? AND c.embedding_model = ?
        ORDER BY c.chunk_number
        """,
        (int(document_id), embedding_model),
    )
    try:
        for row in cursor:
            start = int(row["start_offset"])
            end = int(row["end_offset"])
            excerpt = str(row["excerpt"] or "")
            if start < 0 or end <= start or len(excerpt) != end - start:
                raise RuntimeError("invalid_chunk_offsets")
            context = str(row["chunk_context"] or "")
            chunk_text = context + ("\n\n" if context else "") + excerpt
            db.execute(
                f"""
                INSERT INTO {FTS_TABLE} (
                    rowid, chunk_text, document_id, chunk_number,
                    start_offset, end_offset
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    int(row["id"]), chunk_text, int(row["document_id"]),
                    int(row["chunk_number"]), start, end,
                ),
            )
    finally:
        cursor.close()

    db.execute(f"INSERT INTO {FTS_TABLE}({FTS_TABLE}) VALUES('integrity-check')")

    expected_rows = _chunk_row_count(db, embedding_model)
    indexed_rows = _fts_row_count(db)
    if expected_rows != indexed_rows:
        raise RuntimeError("lexical_index_row_count_mismatch")
    max_id = int(
        db.execute(
            "SELECT COALESCE(MAX(id), 0) FROM chunks WHERE embedding_model = ?",
            (embedding_model,),
        ).fetchone()[0]
    )
    db.execute(
        f"""
        UPDATE {STATE_TABLE}
        SET last_chunk_id = ?, indexed_rows = ?, expected_rows = ?,
            updated_at = ?, ready_at = ?
        WHERE singleton_id = 1
        """,
        (max_id, indexed_rows, expected_rows, _utc_now(), _utc_now()),
    )


def _create_fts_table(db: sqlite3.Connection) -> None:
    db.execute(f"DROP TABLE IF EXISTS {FTS_TABLE}")
    db.execute(
        f"""
        CREATE VIRTUAL TABLE {FTS_TABLE} USING fts5(
            chunk_text,
            document_id UNINDEXED,
            chunk_number UNINDEXED,
            start_offset UNINDEXED,
            end_offset UNINDEXED,
            tokenize = 'unicode61 remove_diacritics 2 tokenchars ''_:/-'''
        )
        """
    )


def _record_failure(
    connection_factory: Callable[[], object],
    embedding_model: str,
    error_category: str,
) -> None:
    try:
        with connection_factory() as db:
            initialise_schema(db)
            existing = _state_row(db)
            _write_state(
                db,
                embedding_model=embedding_model,
                status="degraded",
                last_chunk_id=int(existing["last_chunk_id"]) if existing else 0,
                indexed_rows=int(existing["indexed_rows"]) if existing else 0,
                expected_rows=int(existing["expected_rows"]) if existing else 0,
                started_at=existing["started_at"] if existing else _utc_now(),
                ready_at=None,
                error_category=error_category[:80],
            )
    except sqlite3.Error:
        # The caller still gets a generic degraded result. Never replace or
        # delete authoritative documents/chunks while reporting index failure.
        pass


def ensure_index(
    connection_factory: Callable[[], object],
    embedding_model: str,
    *,
    batch_size: int = 256,
    max_batches: int | None = None,
) -> dict[str, object]:
    """Build/resume the FTS5 index from SQLite chunks in bounded transactions.

    The caller must hold LanternKB's existing ingestion exclusion lock when
    this function is used in the running service. max_batches is primarily
    useful for cooperative maintenance and deterministic restart tests.
    """
    if not isinstance(embedding_model, str) or not embedding_model.strip():
        raise ValueError("embedding_model must be a non-empty string")
    if isinstance(batch_size, bool) or not isinstance(batch_size, int) or batch_size < 1:
        raise ValueError("batch_size must be a positive integer")
    if max_batches is not None and (
        isinstance(max_batches, bool) or not isinstance(max_batches, int) or max_batches < 1
    ):
        raise ValueError("max_batches must be a positive integer when supplied")

    model_name = embedding_model.strip()
    batches_committed = 0
    resumed = False

    try:
        with connection_factory() as db:
            initialise_schema(db)
            if not _fts5_available(db):
                expected = _chunk_row_count(db, model_name)
                _write_state(
                    db,
                    embedding_model=model_name,
                    status="unsupported",
                    expected_rows=expected,
                    started_at=_utc_now(),
                    error_category="fts5_unavailable",
                )
                return {
                    "status": "unsupported",
                    "embedding_model": model_name,
                    "indexed_rows": 0,
                    "expected_rows": expected,
                    "error_category": "fts5_unavailable",
                }

            expected_rows = _chunk_row_count(db, model_name)
            state = _state_row(db)
            has_fts = _table_exists(db, FTS_TABLE)
            fts_count = _fts_row_count(db) if has_fts else -1

            if (
                state is not None
                and has_fts
                and int(state["index_version"]) == INDEX_VERSION
                and state["embedding_model"] == model_name
                and state["status"] == "ready"
                and int(state["expected_rows"]) == expected_rows
                and int(state["indexed_rows"]) == expected_rows
                and fts_count == expected_rows
            ):
                return {
                    "status": "ready",
                    "embedding_model": model_name,
                    "indexed_rows": expected_rows,
                    "expected_rows": expected_rows,
                    "already_ready": True,
                    "resumed": False,
                    "error_category": None,
                }

            if (
                state is not None
                and has_fts
                and int(state["index_version"]) == INDEX_VERSION
                and state["embedding_model"] == model_name
                and state["status"] == "building"
                and int(state["expected_rows"]) == expected_rows
                and int(state["indexed_rows"]) == fts_count
                and 0 <= int(state["indexed_rows"]) <= expected_rows
            ):
                cursor_id = int(state["last_chunk_id"])
                indexed_rows = int(state["indexed_rows"])
                started_at = state["started_at"] or _utc_now()
                resumed = True
            else:
                db.execute("BEGIN IMMEDIATE")
                _create_fts_table(db)
                cursor_id = 0
                indexed_rows = 0
                started_at = _utc_now()
                _write_state(
                    db,
                    embedding_model=model_name,
                    status="building",
                    last_chunk_id=0,
                    indexed_rows=0,
                    expected_rows=expected_rows,
                    started_at=started_at,
                    error_category=None,
                )
                db.commit()

        while True:
            with connection_factory() as db:
                db.execute("BEGIN IMMEDIATE")
                rows = db.execute(
                    """
                    SELECT
                        c.id,
                        c.document_id,
                        c.chunk_number,
                        c.start_offset,
                        c.end_offset,
                        COALESCE(c.chunk_context, '') AS chunk_context,
                        COALESCE(c.chunk_context, '')
                        || CASE
                            WHEN COALESCE(c.chunk_context, '') = '' THEN ''
                            ELSE char(10) || char(10)
                           END
                        || substr(
                            d.extracted_text,
                            c.start_offset + 1,
                            c.end_offset - c.start_offset
                        ) AS chunk_text
                    FROM chunks AS c
                    JOIN documents AS d ON d.id = c.document_id
                    WHERE c.embedding_model = ? AND c.id > ?
                    ORDER BY c.id
                    LIMIT ?
                    """,
                    (model_name, cursor_id, batch_size),
                ).fetchall()

                if not rows:
                    actual_expected = _chunk_row_count(db, model_name)
                    actual_indexed = _fts_row_count(db)
                    if (
                        actual_expected != expected_rows
                        or actual_indexed != expected_rows
                        or indexed_rows != expected_rows
                    ):
                        raise RuntimeError("index_row_count_mismatch")
                    db.execute(f"INSERT INTO {FTS_TABLE}({FTS_TABLE}) VALUES('integrity-check')")
                    _write_state(
                        db,
                        embedding_model=model_name,
                        status="ready",
                        last_chunk_id=cursor_id,
                        indexed_rows=indexed_rows,
                        expected_rows=expected_rows,
                        started_at=started_at,
                        ready_at=_utc_now(),
                        error_category=None,
                    )
                    db.commit()
                    return {
                        "status": "ready",
                        "embedding_model": model_name,
                        "indexed_rows": indexed_rows,
                        "expected_rows": expected_rows,
                        "already_ready": False,
                        "resumed": resumed,
                        "error_category": None,
                    }

                for row in rows:
                    start_offset = int(row["start_offset"])
                    end_offset = int(row["end_offset"])
                    chunk_text = row["chunk_text"]
                    chunk_context = str(row["chunk_context"] or "")
                    expected_passage_length = (
                        end_offset - start_offset
                        + len(chunk_context)
                        + (2 if chunk_context else 0)
                    )
                    if (
                        start_offset < 0
                        or end_offset <= start_offset
                        or not isinstance(chunk_text, str)
                        or len(chunk_text) != expected_passage_length
                    ):
                        raise RuntimeError("invalid_chunk_offsets")

                    row_id = int(row["id"])
                    db.execute(
                        f"DELETE FROM {FTS_TABLE} WHERE rowid = ?",
                        (row_id,),
                    )
                    db.execute(
                        f"""
                        INSERT INTO {FTS_TABLE} (
                            rowid, chunk_text, document_id, chunk_number,
                            start_offset, end_offset
                        )
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (
                            row_id,
                            chunk_text,
                            int(row["document_id"]),
                            int(row["chunk_number"]),
                            start_offset,
                            end_offset,
                        ),
                    )

                cursor_id = int(rows[-1]["id"])
                indexed_rows += len(rows)
                state_update = db.execute(
                    f"""
                    UPDATE {STATE_TABLE}
                    SET last_chunk_id = ?, indexed_rows = ?, updated_at = ?,
                        error_category = NULL
                    WHERE singleton_id = 1 AND status = 'building'
                    """,
                    (cursor_id, indexed_rows, _utc_now()),
                )
                if state_update.rowcount != 1:
                    raise RuntimeError("index_build_state_lost")
                db.commit()

            batches_committed += 1
            if max_batches is not None and batches_committed >= max_batches:
                return {
                    "status": "building",
                    "embedding_model": model_name,
                    "indexed_rows": indexed_rows,
                    "expected_rows": expected_rows,
                    "already_ready": False,
                    "resumed": resumed,
                    "error_category": None,
                }

    except Exception as exc:
        category = type(exc).__name__
        _record_failure(connection_factory, model_name, category)
        return {
            "status": "degraded",
            "embedding_model": model_name,
            "error_category": category,
        }
