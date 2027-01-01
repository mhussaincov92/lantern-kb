#!/usr/bin/env python3
"""High-count mixed-format ingestion stress test using disposable data only.

The default workload creates 20,000 unique documents in eight supported
formats, then imports 1,000 byte-identical copies from different paths to
exercise content deduplication. Three malformed archive/document files are
included to prove that bad inputs do not stop later valid files.

The test imports in bounded batches, checks disk and database ceilings after
each batch, performs an unchanged rescan, and reports SQLite storage. It never
uses a configured knowledge database or an embedding service.
"""
from __future__ import annotations

import argparse
import base64
import csv
import json
import random
import shutil
import sqlite3
import tempfile
import time
import zipfile
from collections import Counter
from contextlib import closing
from pathlib import Path
from typing import Any
from unittest.mock import patch

from docx import Document
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
import sys
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))
if str(REPOSITORY_ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT / "tools"))

import lantern_kb as kb
from sqlite_storage_report import inspect_database

FORMAT_EXTENSIONS = ("txt", "md", "html", "csv", "json", "docx", "pdf", "epub")
MAX_DOCUMENTS = 20_000
MAX_DUPLICATE_SOURCES = 4_000
MAX_BATCH_SIZE = 2_000
MAX_TEXT_KIB_PER_DOCUMENT = 64
MIB = 1024 * 1024
GIB = 1024 * MIB
BROKEN_SOURCE_COUNT = 3


def validate_parameters(
    *,
    documents: int,
    text_kib_per_document: int,
    duplicate_sources: int,
    batch_size: int,
    max_source_mib: float,
    max_database_mib: float,
    minimum_free_gib: float,
) -> None:
    if isinstance(documents, bool) or not isinstance(documents, int) or not 1 <= documents <= MAX_DOCUMENTS:
        raise ValueError(f"--documents must be between 1 and {MAX_DOCUMENTS}")
    if (
        isinstance(text_kib_per_document, bool)
        or not isinstance(text_kib_per_document, int)
        or not 1 <= text_kib_per_document <= MAX_TEXT_KIB_PER_DOCUMENT
    ):
        raise ValueError(
            f"--text-kib-per-document must be between 1 and {MAX_TEXT_KIB_PER_DOCUMENT}"
        )
    if (
        isinstance(duplicate_sources, bool)
        or not isinstance(duplicate_sources, int)
        or not 0 <= duplicate_sources <= min(documents, MAX_DUPLICATE_SOURCES)
    ):
        raise ValueError(
            f"--duplicate-sources must be between 0 and {min(documents, MAX_DUPLICATE_SOURCES)}"
        )
    if (
        isinstance(batch_size, bool)
        or not isinstance(batch_size, int)
        or not 100 <= batch_size <= MAX_BATCH_SIZE
    ):
        raise ValueError(f"--batch-size must be between 100 and {MAX_BATCH_SIZE}")
    for value, label, maximum in (
        (max_source_mib, "--max-source-mib", 1024.0),
        (max_database_mib, "--max-database-mib", 4096.0),
        (minimum_free_gib, "--minimum-free-gib", 64.0),
    ):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0 or value > maximum:
            raise ValueError(f"{label} must be greater than 0 and no more than {maximum:g}")


def _payload(document_number: int, text_kib: int) -> str:
    target_chars = text_kib * 1024
    generator = random.Random(document_number * 1009 + 71)
    raw = generator.randbytes((target_chars * 3 // 4) + 8)
    return base64.b64encode(raw).decode("ascii")[:target_chars]


def _write_pdf(path: Path, title: str, body: str) -> None:
    """Create a small, valid, searchable native-text PDF without extra libraries."""
    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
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

    lines = [f"Document: {title}"]
    lines.extend(body[index:index + 108] for index in range(0, len(body), 108))
    commands = ["BT /F1 7 Tf 40 750 Td 9 TL"]
    for line in lines:
        escaped = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        commands.append(f"({escaped}) Tj T*")
    commands.append("ET")
    stream = DecodedStreamObject()
    stream.set_data("\n".join(commands).encode("ascii"))
    page[NameObject("/Contents")] = writer._add_object(stream)
    with path.open("wb") as handle:
        writer.write(handle)


def _write_docx(path: Path, title: str, body: str) -> None:
    document = Document()
    document.add_heading(title, level=1)
    document.add_paragraph(body)
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "Document ID"
    table.cell(0, 1).text = "Content"
    table.cell(1, 0).text = title
    table.cell(1, 1).text = body[:160]
    document.save(path)


def _write_epub(path: Path, title: str, body: str) -> None:
    chapter_one = body[:len(body) // 2]
    chapter_two = body[len(body) // 2:]
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as book:
        book.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        book.writestr(
            "META-INF/container.xml",
            """<?xml version="1.0"?>
            <container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
              <rootfiles><rootfile full-path="OPS/package.opf"
                media-type="application/oebps-package+xml"/></rootfiles>
            </container>""",
        )
        book.writestr(
            "OPS/package.opf",
            f"""<?xml version="1.0"?>
            <package xmlns="http://www.idpf.org/2007/opf" version="3.0">
              <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
                <dc:title>{title}</dc:title>
                <dc:creator>LanternKB count stress fixture</dc:creator>
              </metadata>
              <manifest><item id="chapter" href="text/chapter.xhtml"
                media-type="application/xhtml+xml"/></manifest>
              <spine><itemref idref="chapter"/></spine>
            </package>""",
        )
        book.writestr(
            "OPS/text/chapter.xhtml",
            f"""<?xml version="1.0"?>
            <html xmlns="http://www.w3.org/1999/xhtml"><body>
              <h1>{title}</h1><h2>Part one</h2><p>{chapter_one}</p>
              <h2>Part two</h2><p>{chapter_two}</p>
            </body></html>""",
        )


def write_document(path: Path, document_number: int, text_kib: int) -> str:
    extension = FORMAT_EXTENSIONS[document_number % len(FORMAT_EXTENSIONS)]
    title = f"Mixed Format Stress Document {document_number:06d}"
    body = _payload(document_number, text_kib)
    if extension == "txt" or extension == "log":
        path.write_text(f"{title}\n\n{body}\n", encoding="utf-8")
    elif extension == "md":
        path.write_text(f"# {title}\n\n{body}\n\n| ID | Status |\n|---|---|\n| {document_number} | retained |\n", encoding="utf-8")
    elif extension == "html":
        path.write_text(
            f"<!doctype html><html><head><title>{title}</title></head>"
            f"<body><main><h1>{title}</h1><p>{body}</p></main></body></html>",
            encoding="utf-8",
        )
    elif extension == "csv":
        with path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(("document_id", "part", "content"))
            for part, start in enumerate(range(0, len(body), 256), start=1):
                writer.writerow((document_number, part, body[start:start + 256]))
    elif extension == "json":
        path.write_text(
            json.dumps(
                {"document_id": document_number, "title": title, "content": body},
                ensure_ascii=False,
                separators=(",", ":"),
            ),
            encoding="utf-8",
        )
    elif extension == "docx":
        _write_docx(path, title, body)
    elif extension == "pdf":
        _write_pdf(path, title, body)
    elif extension == "epub":
        _write_epub(path, title, body)
    else:
        raise AssertionError(f"Unhandled test format: {extension}")
    return extension


def _live_database_bytes(database_path: Path) -> int:
    return sum(
        candidate.stat().st_size
        for candidate in (
            database_path,
            Path(str(database_path) + "-wal"),
            Path(str(database_path) + "-shm"),
        )
        if candidate.exists()
    )


def _check_resource_limits(
    *,
    root: Path,
    database_path: Path,
    source_bytes: int,
    max_source_bytes: int,
    max_database_bytes: int,
    minimum_free_bytes: int,
    phase: str,
) -> dict[str, int]:
    database_bytes = _live_database_bytes(database_path)
    free_bytes = shutil.disk_usage(root).free
    if source_bytes > max_source_bytes:
        raise RuntimeError(
            f"Generated source corpus exceeded its {max_source_bytes:,}-byte ceiling "
            f"during {phase}: {source_bytes:,} bytes."
        )
    if database_bytes > max_database_bytes:
        raise RuntimeError(
            f"SQLite files exceeded their {max_database_bytes:,}-byte ceiling "
            f"during {phase}: {database_bytes:,} bytes."
        )
    if free_bytes < minimum_free_bytes:
        raise RuntimeError(
            f"Free disk space fell below the {minimum_free_bytes:,}-byte safety reserve "
            f"during {phase}: {free_bytes:,} bytes remain."
        )
    return {
        "source_bytes": source_bytes,
        "database_live_file_bytes": database_bytes,
        "free_disk_bytes": free_bytes,
    }


def run(
    *,
    documents: int = 20_000,
    text_kib_per_document: int = 8,
    duplicate_sources: int = 1_000,
    batch_size: int = 1_000,
    max_source_mib: float = 384.0,
    max_database_mib: float = 2_048.0,
    minimum_free_gib: float = 4.0,
    work_dir: Path | None = None,
) -> dict[str, Any]:
    validate_parameters(
        documents=documents,
        text_kib_per_document=text_kib_per_document,
        duplicate_sources=duplicate_sources,
        batch_size=batch_size,
        max_source_mib=max_source_mib,
        max_database_mib=max_database_mib,
        minimum_free_gib=minimum_free_gib,
    )

    temporary = None
    if work_dir is None:
        temporary = tempfile.TemporaryDirectory(prefix="lanternkb-document-count-stress-")
        root = Path(temporary.name)
    else:
        root = work_dir.expanduser().resolve()
        root.mkdir(parents=True, exist_ok=True)
        if any(root.iterdir()):
            raise ValueError("--work-dir must be empty; refusing to reuse an existing directory.")

    database_path = root / "document-count-stress.sqlite3"
    if database_path.exists():
        raise FileExistsError(database_path)
    minimum_free_bytes = int(minimum_free_gib * GIB)
    max_source_bytes = int(max_source_mib * MIB)
    max_database_bytes = int(max_database_mib * MIB)
    initial_free = shutil.disk_usage(root).free
    if initial_free < minimum_free_bytes + (512 * MIB):
        if temporary is not None:
            temporary.cleanup()
        raise RuntimeError(
            "Not enough free disk for the bounded stress test: "
            f"{initial_free:,} bytes free; at least "
            f"{minimum_free_bytes + 512 * MIB:,} bytes required before starting."
        )

    old_database = kb.DATABASE_FILE
    old_docs = kb.DOCS_DIR
    old_cache = kb._cache_state
    source_bytes = 0
    generated_sources = 0
    unique_type_counts: Counter[str] = Counter()
    duplicate_type_counts: Counter[str] = Counter()
    source_type_bytes: Counter[str] = Counter()
    import_seconds = 0.0
    generation_seconds = 0.0
    batch_metrics: list[dict[str, Any]] = []
    source_roots: list[Path] = []
    source_paths_by_index: dict[int, Path] = {}
    started = time.monotonic()

    try:
        kb.DATABASE_FILE = database_path
        kb.DOCS_DIR = root / "documents"
        kb.DOCS_DIR.mkdir()
        kb._cache_state = kb.CacheRuntimeState()
        kb._shutdown_event.clear()
        kb.initialise_database()

        active_roots: tuple[Path, ...] = ()
        with (
            patch.object(kb, "_document_source_roots", side_effect=lambda: active_roots),
            patch.object(kb, "EMBEDDING_INDEXING_ENABLED", False),
            patch.object(kb, "FILE_STABILITY_CHECK_SECONDS", 0),
            patch.object(kb, "PDF_OCR_ENABLED", False),
            patch.object(kb, "IMAGE_OCR_ENABLED", False),
            patch.object(kb.log, "info"),
        ):
            for batch_start in range(0, documents, batch_size):
                batch_end = min(documents, batch_start + batch_size)
                batch_number = len(source_roots)
                batch_root = kb.DOCS_DIR / f"batch-{batch_number:03d}"
                batch_root.mkdir()
                source_roots.append(batch_root)
                generation_started = time.monotonic()
                for number in range(batch_start, batch_end):
                    extension = FORMAT_EXTENSIONS[number % len(FORMAT_EXTENSIONS)]
                    if number == documents - 1:
                        filename = f"zz-valid-after-errors.{extension}"
                    else:
                        filename = f"document-{number:06d}.{extension}"
                    path = batch_root / filename
                    written_extension = write_document(path, number, text_kib_per_document)
                    size = path.stat().st_size
                    source_bytes += size
                    generated_sources += 1
                    unique_type_counts[written_extension] += 1
                    source_type_bytes[written_extension] += size
                    source_paths_by_index[number] = path
                    if source_bytes > max_source_bytes:
                        raise RuntimeError(
                            f"Generated source files exceeded --max-source-mib "
                            f"({max_source_mib:g} MiB) while creating document {number}."
                        )

                if batch_end == documents:
                    # These malformed files sort before the final valid document.
                    # The importer must report each failure and continue.
                    (batch_root / "zz-broken.epub").write_bytes(b"PK\x03\x04truncated-epub")
                    (batch_root / "zz-broken.docx").write_bytes(b"not-a-docx-zip")
                    (batch_root / "zz-broken.pdf").write_bytes(b"%PDF-1.7\ntruncated-pdf")
                    generated_sources += BROKEN_SOURCE_COUNT

                generation_seconds += time.monotonic() - generation_started
                active_roots = (batch_root,)
                before = time.monotonic()
                imported = kb.import_documents()
                elapsed = time.monotonic() - before
                import_seconds += elapsed
                expected_new = batch_end - batch_start
                expected_failures = BROKEN_SOURCE_COUNT if batch_end == documents else 0
                if imported["new_documents"] != expected_new:
                    raise AssertionError(
                        f"Batch {batch_number + 1} stored {imported['new_documents']} new "
                        f"documents; expected {expected_new}: {imported}"
                    )
                if imported["failed_sources"] != expected_failures:
                    raise AssertionError(
                        f"Batch {batch_number + 1} reported {imported['failed_sources']} "
                        f"failed sources; expected {expected_failures}: {imported}"
                    )
                if (
                    imported["source_failures"] != expected_failures
                    or imported["indexing_failures"]
                ):
                    raise AssertionError(
                        "Unexpected source/indexing failure count; "
                        f"expected {expected_failures} isolated malformed files: {imported}"
                    )
                limits = _check_resource_limits(
                    root=root,
                    database_path=database_path,
                    source_bytes=source_bytes,
                    max_source_bytes=max_source_bytes,
                    max_database_bytes=max_database_bytes,
                    minimum_free_bytes=minimum_free_bytes,
                    phase=f"batch {batch_number + 1}",
                )
                batch_metrics.append({
                    "batch": batch_number + 1,
                    "documents": expected_new,
                    "import_seconds": round(elapsed, 3),
                    "documents_per_second": round(expected_new / elapsed, 2) if elapsed > 0 else None,
                    "database_live_file_bytes": limits["database_live_file_bytes"],
                    "free_disk_bytes_after_batch": limits["free_disk_bytes"],
                })

            duplicate_root = kb.DOCS_DIR / "duplicate-sources"
            duplicate_root.mkdir()
            duplicate_generation_started = time.monotonic()
            for number in range(duplicate_sources):
                original = source_paths_by_index[number]
                duplicate = duplicate_root / f"duplicate-{number:06d}{original.suffix}"
                shutil.copy2(original, duplicate)
                size = duplicate.stat().st_size
                source_bytes += size
                generated_sources += 1
                duplicate_type_counts[original.suffix[1:]] += 1
                source_type_bytes[f"duplicate_{original.suffix[1:]}"] += size
                if source_bytes > max_source_bytes:
                    raise RuntimeError(
                        f"Duplicate sources exceeded --max-source-mib ({max_source_mib:g} MiB)."
                    )
            generation_seconds += time.monotonic() - duplicate_generation_started
            active_roots = (duplicate_root,)
            before = time.monotonic()
            duplicates = kb.import_documents()
            duplicate_elapsed = time.monotonic() - before
            import_seconds += duplicate_elapsed
            if duplicates["new_documents"] != 0 or duplicates["duplicate_contents"] != duplicate_sources:
                raise AssertionError(
                    "Identical files under new paths were not content-deduplicated: "
                    f"{duplicates}"
                )
            if (
                duplicates["failed_sources"]
                or duplicates["source_failures"]
                or duplicates["indexing_failures"]
            ):
                raise AssertionError(f"Duplicate-path registration failed: {duplicates}")
            source_roots.append(duplicate_root)
            limits = _check_resource_limits(
                root=root,
                database_path=database_path,
                source_bytes=source_bytes,
                max_source_bytes=max_source_bytes,
                max_database_bytes=max_database_bytes,
                minimum_free_bytes=minimum_free_bytes,
                phase="duplicate-source batch",
            )

            # One final scan crosses all 20,000 unique sources and duplicate paths.
            # Invalid files are retried and must fail independently again.
            active_roots = tuple(source_roots)
            scan_started = time.monotonic()
            unchanged = kb.import_documents(
                automatic=True,
                verify_unchanged_content=False,
            )
            unchanged_seconds = time.monotonic() - scan_started
            expected_sources = documents + duplicate_sources
            if unchanged["unchanged_sources"] != expected_sources:
                raise AssertionError(
                    f"Unchanged scan found {unchanged['unchanged_sources']} unchanged paths; "
                    f"expected {expected_sources}: {unchanged}"
                )
            if unchanged["failed_sources"] != BROKEN_SOURCE_COUNT:
                raise AssertionError(
                    f"Malformed-file retry count was {unchanged['failed_sources']}; "
                    f"expected {BROKEN_SOURCE_COUNT}: {unchanged}"
                )
            if (
                unchanged["reprocessed_sources"]
                or unchanged["source_failures"] != BROKEN_SOURCE_COUNT
                or unchanged["indexing_failures"]
            ):
                raise AssertionError(
                    "Unchanged scan reprocessed valid sources or failed to isolate "
                    f"the three malformed files: {unchanged}"
                )

        with kb.database() as db:
            counts = {
                "documents": int(db.execute("SELECT COUNT(*) FROM documents").fetchone()[0]),
                "source_files": int(db.execute("SELECT COUNT(*) FROM source_files").fetchone()[0]),
                "source_extractions": int(db.execute("SELECT COUNT(*) FROM source_extractions").fetchone()[0]),
                "source_blocks": int(db.execute("SELECT COUNT(*) FROM source_blocks").fetchone()[0]),
                "chunks": int(db.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]),
                "image_assets": int(db.execute("SELECT COUNT(*) FROM image_assets").fetchone()[0]),
                "image_occurrences": int(db.execute("SELECT COUNT(*) FROM image_occurrences").fetchone()[0]),
            }
            integrity = str(db.execute("PRAGMA integrity_check").fetchone()[0])
            foreign_key_errors = len(db.execute("PRAGMA foreign_key_check").fetchall())
        expected_sources = documents + duplicate_sources
        if counts["documents"] != documents or counts["source_files"] != expected_sources:
            raise AssertionError(
                f"Final database counts do not match the workload: {counts}"
            )
        if counts["source_extractions"] != expected_sources:
            raise AssertionError(
                f"Expected {expected_sources} source extraction records: {counts}"
            )
        with kb.database() as db:
            control_document = db.execute(
                "SELECT 1 FROM documents WHERE filename = ? LIMIT 1",
                ("zz-valid-after-errors.epub",),
            ).fetchone()
        if control_document is None:
            raise AssertionError(
                "The valid document ordered after malformed EPUB/DOCX/PDF files was not imported."
            )
        if integrity != "ok" or foreign_key_errors:
            raise AssertionError(
                f"SQLite integrity failed: integrity={integrity}, foreign_keys={foreign_key_errors}"
            )

        total_elapsed = time.monotonic() - started
        report = inspect_database(database_path, top=30)
        final_limits = _check_resource_limits(
            root=root,
            database_path=database_path,
            source_bytes=source_bytes,
            max_source_bytes=max_source_bytes,
            max_database_bytes=max_database_bytes,
            minimum_free_bytes=minimum_free_bytes,
            phase="final report",
        )
        return {
            "test_result": "PASS",
            "documents_requested": documents,
            "unique_documents_imported": counts["documents"],
            "duplicate_source_paths_registered": duplicate_sources,
            "total_valid_source_paths": counts["source_files"],
            "malformed_sources_rejected_independently": BROKEN_SOURCE_COUNT,
            "valid_documents_after_malformed_files_imported": True,
            "supported_formats_tested": list(FORMAT_EXTENSIONS),
            "unique_documents_per_format": dict(unique_type_counts),
            "duplicate_source_paths_per_format": dict(duplicate_type_counts),
            "source_bytes_per_format": dict(source_type_bytes),
            "generated_source_file_count_including_malformed": generated_sources,
            "malformed_source_file_count": BROKEN_SOURCE_COUNT,
            "source_corpus_bytes": source_bytes,
            "source_corpus_mib": round(source_bytes / MIB, 2),
            "database_live_file_bytes": final_limits["database_live_file_bytes"],
            "database_live_file_mib": round(final_limits["database_live_file_bytes"] / MIB, 2),
            "free_disk_bytes_after_test": final_limits["free_disk_bytes"],
            "source_limit_mib": max_source_mib,
            "database_limit_mib": max_database_mib,
            "minimum_free_disk_gib": minimum_free_gib,
            "generation_seconds": round(generation_seconds, 3),
            "import_seconds": round(import_seconds, 3),
            "unchanged_scan_seconds": round(unchanged_seconds, 3),
            "unique_documents_per_second": round(documents / import_seconds, 2) if import_seconds > 0 else None,
            "unchanged_source_paths_per_second": round(
                (documents + duplicate_sources) / unchanged_seconds, 2
            ) if unchanged_seconds > 0 else None,
            "total_elapsed_seconds": round(total_elapsed, 3),
            "batch_metrics": batch_metrics,
            "database_counts": counts,
            "sqlite_integrity": integrity,
            "foreign_key_errors": foreign_key_errors,
            "sqlite_storage_breakdown": report,
        }
    finally:
        kb.DATABASE_FILE = old_database
        kb.DOCS_DIR = old_docs
        kb._cache_state = old_cache
        kb._shutdown_event.clear()
        if temporary is not None:
            temporary.cleanup()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--documents", type=int, default=20_000)
    parser.add_argument("--text-kib-per-document", type=int, default=8)
    parser.add_argument("--duplicate-sources", type=int, default=1_000)
    parser.add_argument("--batch-size", type=int, default=1_000)
    parser.add_argument("--max-source-mib", type=float, default=384.0)
    parser.add_argument("--max-database-mib", type=float, default=2_048.0)
    parser.add_argument("--minimum-free-gib", type=float, default=4.0)
    parser.add_argument("--work-dir", type=Path, default=None)
    args = parser.parse_args()
    result = run(
        documents=args.documents,
        text_kib_per_document=args.text_kib_per_document,
        duplicate_sources=args.duplicate_sources,
        batch_size=args.batch_size,
        max_source_mib=args.max_source_mib,
        max_database_mib=args.max_database_mib,
        minimum_free_gib=args.minimum_free_gib,
        work_dir=args.work_dir,
    )
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
