#!/usr/bin/env python3
"""Read-only SQLite storage report for a stopped database or verified copy.

The report separates SQLite page allocation from logical TEXT/BLOB payload
sizes. It never creates, migrates, checkpoints, vacuums, or writes to the input
database. Run it against a stopped database or a consistent backup/copy, not
a busy live knowledge base.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path
from typing import Any

REPORT_VERSION = 1
_TEXT_BLOB_TYPE_MARKERS = ("CHAR", "CLOB", "TEXT", "BLOB", "JSON")


def _quote_identifier(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def _open_read_only(database_path: Path) -> sqlite3.Connection:
    """Open an existing database in SQLite read-only mode without creating it."""
    resolved = database_path.expanduser().resolve(strict=True)
    if not resolved.is_file():
        raise ValueError(f"Database path is not a regular file: {resolved.name}")
    connection = sqlite3.connect(
        resolved.as_uri() + "?mode=ro",
        uri=True,
        timeout=15.0,
    )
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only = ON")
    connection.execute("BEGIN")
    return connection


def _read_dbstat_sizes(connection: sqlite3.Connection) -> list[dict[str, Any]] | None:
    """Return actual per-B-tree page allocation, or None when dbstat is absent."""
    try:
        rows = connection.execute(
            """
            SELECT name, COUNT(*) AS page_count,
                   SUM(pgsize) AS allocated_bytes,
                   SUM(payload) AS payload_bytes,
                   SUM(unused) AS unused_bytes
            FROM dbstat
            GROUP BY name
            ORDER BY SUM(pgsize) DESC, name
            """
        ).fetchall()
    except sqlite3.Error:
        return None
    return [dict(row) for row in rows]


def _table_column_names(
    connection: sqlite3.Connection, table_name: str
) -> list[tuple[str, str]]:
    rows = connection.execute(
        f"PRAGMA table_info({_quote_identifier(table_name)})"
    ).fetchall()
    result: list[tuple[str, str]] = []
    for row in rows:
        name = str(row["name"])
        declared_type = str(row["type"] or "").upper()
        if any(marker in declared_type for marker in _TEXT_BLOB_TYPE_MARKERS):
            result.append((name, declared_type or "UNDECLARED"))
    return result


def _table_logical_payload(
    connection: sqlite3.Connection, table_name: str
) -> dict[str, Any]:
    """Count rows and sum stored bytes for declared TEXT/BLOB-like columns."""
    columns = _table_column_names(connection, table_name)
    expressions = ["COUNT(*) AS row_count"]
    for index, (column_name, _declared_type) in enumerate(columns):
        quoted = _quote_identifier(column_name)
        expressions.append(
            f"COALESCE(SUM(length(CAST({quoted} AS BLOB))), 0) AS payload_{index}"
        )
    sql = f"SELECT {', '.join(expressions)} FROM {_quote_identifier(table_name)}"
    row = connection.execute(sql).fetchone()
    per_column = {
        column_name: int(row[f"payload_{index}"] or 0)
        for index, (column_name, _declared_type) in enumerate(columns)
    }
    return {
        "row_count": int(row["row_count"]),
        "logical_payload_bytes": sum(per_column.values()),
        "logical_payload_bytes_by_column": per_column,
    }


def _column_total(
    tables: dict[str, dict[str, Any]], table_name: str, column_name: str
) -> int | None:
    table = tables.get(table_name)
    if table is None:
        return None
    value = table["logical_payload_bytes_by_column"].get(column_name)
    return int(value) if value is not None else None


def inspect_database(database_path: Path, *, top: int = 20) -> dict[str, Any]:
    """Inspect a SQLite file without making any changes to it."""
    if isinstance(top, bool) or not isinstance(top, int) or not 1 <= top <= 200:
        raise ValueError("top must be an integer between 1 and 200")
    path = database_path.expanduser().resolve(strict=True)
    if not path.is_file():
        raise ValueError("Database path must refer to a regular file")

    connection = _open_read_only(path)
    try:
        schema_rows = connection.execute(
            """
            SELECT name, type, tbl_name FROM sqlite_schema
            WHERE type IN ('table', 'index')
            ORDER BY type, name
            """
        ).fetchall()
        schema_types = {str(row["name"]): str(row["type"]) for row in schema_rows}

        table_reports: list[dict[str, Any]] = []
        for row in schema_rows:
            name = str(row["name"])
            if row["type"] != "table" or name.startswith("sqlite_"):
                continue
            try:
                stats = _table_logical_payload(connection, name)
            except sqlite3.Error as exc:
                stats = {
                    "row_count": None,
                    "logical_payload_bytes": None,
                    "logical_payload_bytes_by_column": {},
                    "measurement_error": str(exc),
                }
            table_reports.append({"name": name, **stats})

        dbstat_rows = _read_dbstat_sizes(connection)
        dbstat_by_name = {str(item["name"]): item for item in dbstat_rows or []}
        for item in table_reports:
            allocation = dbstat_by_name.get(item["name"])
            item["allocated_bytes"] = int(allocation["allocated_bytes"]) if allocation else None
            item["allocated_pages"] = int(allocation["page_count"]) if allocation else None
            item["sqlite_payload_bytes"] = int(allocation["payload_bytes"]) if allocation else None
            item["unused_page_bytes"] = int(allocation["unused_bytes"]) if allocation else None
        tables_by_name = {item["name"]: item for item in table_reports}

        block_breakdown: list[dict[str, Any]] | None = None
        largest_block_json: int | None = None
        if "source_blocks" in tables_by_name:
            source_columns = {
                str(column["name"])
                for column in connection.execute(
                    'PRAGMA table_info("source_blocks")'
                ).fetchall()
            }
            if {"block_type", "block_json"}.issubset(source_columns):
                block_breakdown = [
                    {
                        "block_type": str(row["block_type"]),
                        "row_count": int(row["row_count"]),
                        "block_json_bytes": int(row["block_json_bytes"]),
                    }
                    for row in connection.execute(
                        """
                        SELECT block_type, COUNT(*) AS row_count,
                               COALESCE(SUM(length(CAST(block_json AS BLOB))), 0)
                                   AS block_json_bytes
                        FROM source_blocks GROUP BY block_type
                        ORDER BY block_json_bytes DESC, block_type
                        """
                    ).fetchall()
                ]
                largest = connection.execute(
                    "SELECT MAX(length(CAST(block_json AS BLOB))) AS largest FROM source_blocks"
                ).fetchone()
                largest_block_json = int(largest["largest"] or 0)

        image_block_text_payload: dict[str, Any] | None = None
        if "source_blocks" in tables_by_name:
            block_columns = {
                str(column["name"])
                for column in connection.execute(
                    'PRAGMA table_info("source_blocks")'
                ).fetchall()
            }
            if {"block_type", "block_json"}.issubset(block_columns):
                field_totals = {
                    field: 0
                    for field in ("alt_text", "caption", "ocr_text", "section", "context_text")
                }
                image_rows = 0
                invalid_image_json_rows = 0
                largest_context_bytes = 0
                for image_row in connection.execute(
                    "SELECT block_json FROM source_blocks WHERE block_type = 'image'"
                ):
                    image_rows += 1
                    try:
                        image_payload = json.loads(str(image_row["block_json"]))
                    except (TypeError, ValueError, json.JSONDecodeError):
                        invalid_image_json_rows += 1
                        continue
                    if not isinstance(image_payload, dict):
                        invalid_image_json_rows += 1
                        continue
                    for field in field_totals:
                        value = image_payload.get(field)
                        if isinstance(value, str):
                            value_bytes = len(value.encode("utf-8"))
                            field_totals[field] += value_bytes
                            if field == "context_text":
                                largest_context_bytes = max(largest_context_bytes, value_bytes)
                image_block_text_payload = {
                    "image_block_rows": image_rows,
                    "invalid_image_json_rows": invalid_image_json_rows,
                    "inline_text_bytes_by_field": field_totals,
                    "inline_text_bytes_total": sum(field_totals.values()),
                    "largest_inline_context_text_bytes": largest_context_bytes,
                }

        image_occurrence_context_storage: dict[str, Any] | None = None
        if "image_occurrences" in tables_by_name:
            occurrence_columns = {
                str(column["name"])
                for column in connection.execute(
                    'PRAGMA table_info("image_occurrences")'
                ).fetchall()
            }
            inline_bytes = _column_total(
                tables_by_name, "image_occurrences", "context_text"
            ) or 0
            required_context_columns = {
                "context_start_offset",
                "context_end_offset",
                "context_compaction_attempted",
            }
            if required_context_columns.issubset(occurrence_columns):
                context_stats = connection.execute(
                    """
                    SELECT
                        COUNT(*) AS row_count,
                        SUM(CASE
                            WHEN context_start_offset IS NOT NULL
                             AND context_end_offset IS NOT NULL
                             AND context_end_offset > context_start_offset
                            THEN 1 ELSE 0 END
                        ) AS compacted_rows,
                        COALESCE(SUM(CASE
                            WHEN context_start_offset IS NOT NULL
                             AND context_end_offset IS NOT NULL
                             AND context_end_offset > context_start_offset
                            THEN context_end_offset - context_start_offset
                            ELSE 0 END
                        ), 0) AS canonical_range_characters,
                        SUM(CASE WHEN context_text <> '' THEN 1 ELSE 0 END)
                            AS inline_rows,
                        SUM(CASE WHEN context_compaction_attempted = 0 THEN 1 ELSE 0 END)
                            AS pending_rows
                    FROM image_occurrences
                    """
                ).fetchone()
                whitespace_bytes = 0
                for column_name in (
                    "context_leading_whitespace",
                    "context_trailing_whitespace",
                ):
                    if column_name in occurrence_columns:
                        whitespace_bytes += int(connection.execute(
                            f"SELECT COALESCE(SUM(length(CAST({column_name} AS BLOB))), 0) "
                            "FROM image_occurrences"
                        ).fetchone()[0] or 0)
                image_occurrence_context_storage = {
                    "schema_available": True,
                    "row_count": int(context_stats["row_count"] or 0),
                    "compacted_rows": int(context_stats["compacted_rows"] or 0),
                    "canonical_range_characters": int(
                        context_stats["canonical_range_characters"] or 0
                    ),
                    "inline_rows": int(context_stats["inline_rows"] or 0),
                    "inline_context_text_bytes": int(inline_bytes),
                    "pending_rows": int(context_stats["pending_rows"] or 0),
                    "range_whitespace_bytes": whitespace_bytes,
                }
            else:
                image_occurrence_context_storage = {
                    "schema_available": False,
                    "row_count": int(tables_by_name["image_occurrences"]["row_count"] or 0),
                    "compacted_rows": 0,
                    "canonical_range_characters": 0,
                    "inline_rows": None,
                    "inline_context_text_bytes": int(inline_bytes),
                    "pending_rows": None,
                    "range_whitespace_bytes": None,
                }

        chunk_embedding_storage: dict[str, Any] | None = None
        if "chunks" in tables_by_name:
            chunk_columns = {
                str(column["name"])
                for column in connection.execute(
                    'PRAGMA table_info("chunks")'
                ).fetchall()
            }
            if "embedding" in chunk_columns:
                embedding_stats = connection.execute(
                    """
                    SELECT COUNT(*) AS row_count,
                           COALESCE(SUM(length(embedding)), 0) AS total_bytes,
                           MIN(length(embedding)) AS smallest_bytes,
                           MAX(length(embedding)) AS largest_bytes,
                           AVG(length(embedding)) AS average_bytes
                    FROM chunks
                    """
                ).fetchone()
                chunk_embedding_storage = {
                    "row_count": int(embedding_stats["row_count"]),
                    "total_bytes": int(embedding_stats["total_bytes"]),
                    "smallest_bytes": (
                        int(embedding_stats["smallest_bytes"])
                        if embedding_stats["smallest_bytes"] is not None else None
                    ),
                    "largest_bytes": (
                        int(embedding_stats["largest_bytes"])
                        if embedding_stats["largest_bytes"] is not None else None
                    ),
                    "average_bytes": (
                        float(embedding_stats["average_bytes"])
                        if embedding_stats["average_bytes"] is not None else None
                    ),
                }

        page_size = int(connection.execute("PRAGMA page_size").fetchone()[0])
        page_count = int(connection.execute("PRAGMA page_count").fetchone()[0])
        freelist_count = int(connection.execute("PRAGMA freelist_count").fetchone()[0])
        journal_mode = str(connection.execute("PRAGMA journal_mode").fetchone()[0])
        user_version = int(connection.execute("PRAGMA user_version").fetchone()[0])

        object_reports = []
        if dbstat_rows is not None:
            for item in dbstat_rows:
                name = str(item["name"])
                object_reports.append(
                    {
                        "name": name,
                        "object_type": schema_types.get(name, "internal-or-shadow"),
                        "page_count": int(item["page_count"]),
                        "allocated_bytes": int(item["allocated_bytes"]),
                        "sqlite_payload_bytes": int(item["payload_bytes"]),
                        "unused_page_bytes": int(item["unused_bytes"]),
                    }
                )
        index_reports = [item for item in object_reports if item["object_type"] == "index"]
        wal_path = Path(str(path) + "-wal")
        shm_path = Path(str(path) + "-shm")
        main_bytes = path.stat().st_size
        wal_bytes = wal_path.stat().st_size if wal_path.exists() else 0
        shm_bytes = shm_path.stat().st_size if shm_path.exists() else 0

        return {
            "report_version": REPORT_VERSION,
            "database_name": path.name,
            "connection_mode": "read-only",
            "snapshot_scope": "one SQLite read transaction",
            "journal_mode": journal_mode,
            "sqlite_user_version": user_version,
            "sqlite_version": sqlite3.sqlite_version,
            "database_main_file_bytes": main_bytes,
            "database_wal_file_bytes": wal_bytes,
            "database_shm_file_bytes": shm_bytes,
            "database_total_file_bytes": main_bytes + wal_bytes + shm_bytes,
            "sqlite_page_size": page_size,
            "sqlite_page_count": page_count,
            "sqlite_allocated_page_bytes": page_size * page_count,
            "sqlite_freelist_pages": freelist_count,
            "sqlite_freelist_bytes": freelist_count * page_size,
            "dbstat_available": dbstat_rows is not None,
            "table_count": len(table_reports),
            "tables": sorted(
                table_reports,
                key=lambda item: (
                    item["allocated_bytes"] is not None,
                    item["allocated_bytes"] or item["logical_payload_bytes"] or 0,
                ),
                reverse=True,
            ),
            "indexes": sorted(
                index_reports, key=lambda item: item["allocated_bytes"], reverse=True
            )[:top],
            "largest_sqlite_objects": object_reports[:top],
            "key_payloads": {
                "canonical_extracted_text_bytes": _column_total(tables_by_name, "documents", "extracted_text"),
                "source_block_json_bytes": _column_total(tables_by_name, "source_blocks", "block_json"),
                "source_block_json_by_type": block_breakdown,
                "largest_source_block_json_bytes": largest_block_json,
                "image_block_text_payload": image_block_text_payload,
                "chunk_embedding_storage": chunk_embedding_storage,
                "unique_image_asset_blob_bytes": _column_total(tables_by_name, "image_assets", "data"),
                "image_occurrence_context_text_bytes": _column_total(tables_by_name, "image_occurrences", "context_text"),
                "image_occurrence_context_storage": image_occurrence_context_storage,
                "chunk_embedding_blob_bytes": _column_total(tables_by_name, "chunks", "embedding"),
                "chunk_context_text_bytes": _column_total(tables_by_name, "chunks", "chunk_context"),
                "staged_embedding_blob_bytes": _column_total(tables_by_name, "chunk_rebuild_staging", "embedding"),
                "fts_indexed_text_bytes": _column_total(tables_by_name, "chunks_fts", "chunk_text"),
            },
            "measurement_notes": [
                "dbstat allocated_bytes are SQLite page allocation by table/index object, including overflow pages.",
                "logical_payload_bytes count declared TEXT/BLOB-like column contents; they are not disk allocation and must not be summed as a substitute for dbstat.",
                "WAL and SHM sizes are filesystem sidecar measurements at report time.",
                "The report does not run integrity_check, checkpoint, VACUUM, migrations, or writes.",
            ],
        }
    finally:
        connection.rollback()
        connection.close()


def _format_bytes(value: int | None) -> str:
    if value is None:
        return "not available"
    amount = float(value)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if amount < 1024.0 or unit == "TiB":
            return f"{amount:,.2f} {unit}"
        amount /= 1024.0
    return f"{value:,} B"


def format_report(report: dict[str, Any], *, top: int = 20) -> str:
    """Format concise, screen-reader-friendly text output."""
    lines = [
        f"SQLite storage report: {report['database_name']}",
        "Connection: read-only; one consistent SQLite read transaction.",
        "",
        "Database files:",
        f"  Main file: {_format_bytes(report['database_main_file_bytes'])}",
        f"  WAL sidecar: {_format_bytes(report['database_wal_file_bytes'])}",
        f"  SHM sidecar: {_format_bytes(report['database_shm_file_bytes'])}",
        f"  Total live files: {_format_bytes(report['database_total_file_bytes'])}",
        "",
        "SQLite page accounting:",
        f"  Page size: {report['sqlite_page_size']:,} bytes",
        f"  Allocated pages: {report['sqlite_page_count']:,}",
        f"  Allocated page bytes: {_format_bytes(report['sqlite_allocated_page_bytes'])}",
        f"  Free-list pages: {report['sqlite_freelist_pages']:,}",
        f"  Free-list bytes: {_format_bytes(report['sqlite_freelist_bytes'])}",
        f"  dbstat page breakdown: {'available' if report['dbstat_available'] else 'unavailable; logical payload estimates only'}",
        "",
        "Key stored content (logical bytes, not allocated page size):",
    ]
    labels = [
        ("Canonical extracted text", "canonical_extracted_text_bytes"),
        ("Structural block JSON", "source_block_json_bytes"),
        ("Unique image BLOBs", "unique_image_asset_blob_bytes"),
        ("Image occurrence context still inline", "image_occurrence_context_text_bytes"),
        ("Chunk embedding BLOBs", "chunk_embedding_blob_bytes"),
        ("Chunk context text", "chunk_context_text_bytes"),
        ("Staged embedding BLOBs", "staged_embedding_blob_bytes"),
        ("FTS indexed text", "fts_indexed_text_bytes"),
    ]
    for label, key in labels:
        lines.append(f"  {label}: {_format_bytes(report['key_payloads'][key])}")
    breakdown = report["key_payloads"]["source_block_json_by_type"]
    if breakdown is not None:
        lines.append("  Structural JSON by block type:")
        for item in breakdown:
            lines.append(
                f"    {item['block_type']}: {item['row_count']:,} rows; "
                f"{_format_bytes(item['block_json_bytes'])}"
            )
        lines.append(
            "  Largest individual block JSON: "
            + _format_bytes(report["key_payloads"]["largest_source_block_json_bytes"])
        )
    image_text = report["key_payloads"].get("image_block_text_payload")
    if image_text is not None:
        lines.extend(["", "Inline text still stored in image-block JSON:"])
        for field, byte_count in image_text["inline_text_bytes_by_field"].items():
            lines.append(f"  {field}: {_format_bytes(int(byte_count))}")
        lines.append(
            "  Total inline image-block text: "
            + _format_bytes(int(image_text["inline_text_bytes_total"]))
        )
        lines.append(
            "  Largest inline image context: "
            + _format_bytes(int(image_text["largest_inline_context_text_bytes"]))
        )
        if image_text["invalid_image_json_rows"]:
            lines.append(
                f"  Invalid image JSON rows: {image_text['invalid_image_json_rows']:,}"
            )

    occurrence_context = report["key_payloads"].get("image_occurrence_context_storage")
    if occurrence_context is not None:
        lines.extend(["", "Image occurrence context storage:"])
        if occurrence_context["schema_available"]:
            lines.append(f"  Total occurrence rows: {occurrence_context['row_count']:,}")
            lines.append(
                f"  Context stored by canonical range: {occurrence_context['compacted_rows']:,} rows"
            )
            lines.append(
                "  Canonical range characters: "
                f"{occurrence_context['canonical_range_characters']:,}"
            )
            lines.append(f"  Context still inline: {occurrence_context['inline_rows']:,} rows")
            lines.append(f"  Pending migration rows: {occurrence_context['pending_rows']:,}")
            lines.append(
                "  Whitespace retained alongside ranges: "
                + _format_bytes(occurrence_context["range_whitespace_bytes"])
            )
        else:
            lines.append("  Range-compaction columns are not present in this database.")

    embedding_text = report["key_payloads"].get("chunk_embedding_storage")
    if embedding_text is not None:
        lines.extend(["", "Stored chunk embeddings:"])
        lines.append(f"  Rows: {embedding_text['row_count']:,}")
        lines.append(f"  Total bytes: {_format_bytes(embedding_text['total_bytes'])}")
        if embedding_text["average_bytes"] is not None:
            lines.append(f"  Average bytes per vector: {_format_bytes(int(embedding_text['average_bytes']))}")

    lines.extend(["", "Largest SQLite objects:"])
    if report["dbstat_available"]:
        for item in report["largest_sqlite_objects"][:top]:
            lines.append(
                f"  {item['name']} ({item['object_type']}): "
                f"{_format_bytes(item['allocated_bytes'])}; {item['page_count']:,} pages"
            )
    else:
        lines.append("  Not available on this SQLite build.")
    lines.extend(["", "Table logical payload estimates:"])
    for item in report["tables"][:top]:
        count = item["row_count"] if item["row_count"] is not None else "unknown"
        lines.append(
            f"  {item['name']}: {count} rows; "
            f"{_format_bytes(item['logical_payload_bytes'])} text/BLOB payload"
        )
    lines.extend([
        "",
        "Note: run this against a stopped database or a verified copy, not a busy live knowledge base.",
    ])
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path, help="Existing SQLite database file to inspect read-only")
    parser.add_argument("--top", type=int, default=20, help="Number of largest objects/tables to show (1-200)")
    parser.add_argument("--json", action="store_true", help="Write machine-readable JSON instead of text")
    args = parser.parse_args()
    report = inspect_database(args.database, top=args.top)
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print(format_report(report, top=args.top))


if __name__ == "__main__":
    main()
