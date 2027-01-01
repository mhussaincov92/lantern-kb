#!/usr/bin/env python3
"""Disposable 1,000-EPUB storage and source-loss stress check.

Creates a synthetic corpus, imports it into a temporary SQLite database,
removes every source EPUB, then rebuilds chunks and verifies that extracted
text, structure, image occurrences and original image bytes remain available.
No network, Ollama service, user database or original document is used.
"""

from __future__ import annotations

import argparse
import base64
import json
import random
from contextlib import closing
import sqlite3
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from unittest.mock import patch

import numpy as np

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))

import lantern_kb as kb
import structured_extraction
from sqlite_storage_report import inspect_database


PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+nmN8AAAAASUVORK5CYII="
)


def write_epub(path: Path, number: int, text_kib_per_document: int = 0) -> None:
    """Create a valid EPUB with two chapters, optional large text, and a shared image."""
    title = f"Storage Stress Book {number:04d}"
    chapter_one = " ".join(
        f"Book {number:04d} chapter one paragraph {paragraph:02d} "
        "retains its original words in the durable local knowledge database."
        for paragraph in range(1, 7)
    )
    chapter_two = " ".join(
        f"Book {number:04d} chapter two paragraph {paragraph:02d} "
        "remains searchable after the original EPUB source is removed."
        for paragraph in range(1, 7)
    )
    if text_kib_per_document:
        # Random-looking base64 keeps ZIP compression from making a nominally
        # large corpus unrealistically small. The seed makes every test repeatable.
        target_chars = text_kib_per_document * 1024
        first_chars = target_chars // 2
        second_chars = target_chars - first_chars

        def payload(seed: int, count: int) -> str:
            generator = random.Random(seed)
            raw = generator.randbytes((count * 3 // 4) + 4)
            return base64.b64encode(raw).decode("ascii")[:count]

        chapter_one += " " + payload(number * 1009 + 1, first_chars)
        chapter_two += " " + payload(number * 1009 + 2, second_chars)

    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as book:
        book.writestr(
            "mimetype",
            "application/epub+zip",
            compress_type=zipfile.ZIP_STORED,
        )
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
                <dc:creator>LanternKB synthetic stress fixture</dc:creator>
              </metadata>
              <manifest>
                <item id="chapter1" href="text/chapter1.xhtml"
                  media-type="application/xhtml+xml"/>
                <item id="chapter2" href="text/chapter2.xhtml"
                  media-type="application/xhtml+xml"/>
                <item id="shared-image" href="images/shared.png"
                  media-type="image/png"/>
              </manifest>
              <spine>
                <itemref idref="chapter1"/>
                <itemref idref="chapter2"/>
              </spine>
            </package>""",
        )
        book.writestr(
            "OPS/text/chapter1.xhtml",
            f"""<?xml version="1.0"?>
            <html xmlns="http://www.w3.org/1999/xhtml"><body>
              <h1>Chapter One of {title}</h1>
              <p>{chapter_one}</p>
              <figure><img src="../images/shared.png" alt="Shared stress-test illustration"/>
                <figcaption>One shared original image, retained independently of the source.</figcaption>
              </figure>
            </body></html>""",
        )
        book.writestr(
            "OPS/text/chapter2.xhtml",
            f"""<?xml version="1.0"?>
            <html xmlns="http://www.w3.org/1999/xhtml"><body>
              <h1>Chapter Two of {title}</h1>
              <p>{chapter_two}</p>
              <figure><img src="../images/shared.png" alt="Shared stress-test illustration"/>
                <figcaption>The same binary asset appears in another chapter.</figcaption>
              </figure>
            </body></html>""",
        )
        book.writestr("OPS/images/shared.png", PNG_BYTES)


def storage_report(database_path: Path, source_bytes: int, elapsed_seconds: float) -> dict:
    with closing(sqlite3.connect(database_path)) as connection:
        connection.row_factory = sqlite3.Row
        counts = {
            "documents": connection.execute("SELECT COUNT(*) FROM documents").fetchone()[0],
            "source_files": connection.execute("SELECT COUNT(*) FROM source_files").fetchone()[0],
            "source_extractions": connection.execute("SELECT COUNT(*) FROM source_extractions").fetchone()[0],
            "source_blocks": connection.execute("SELECT COUNT(*) FROM source_blocks").fetchone()[0],
            "chunks": connection.execute("SELECT COUNT(*) FROM chunks").fetchone()[0],
            "image_assets": connection.execute("SELECT COUNT(*) FROM image_assets").fetchone()[0],
            "image_occurrences": connection.execute("SELECT COUNT(*) FROM image_occurrences").fetchone()[0],
        }
        byte_totals = {
            "canonical_text_bytes": connection.execute(
                "SELECT COALESCE(SUM(length(CAST(extracted_text AS BLOB))), 0) FROM documents"
            ).fetchone()[0],
            "structural_json_bytes": connection.execute(
                "SELECT COALESCE(SUM(length(CAST(block_json AS BLOB))), 0) FROM source_blocks"
            ).fetchone()[0],
            "image_asset_bytes": connection.execute(
                "SELECT COALESCE(SUM(byte_size), 0) FROM image_assets"
            ).fetchone()[0],
            "image_occurrence_context_bytes": connection.execute(
                "SELECT COALESCE(SUM(length(CAST(context_text AS BLOB))), 0) FROM image_occurrences"
            ).fetchone()[0],
        }
        try:
            table_pages = [
                dict(row)
                for row in connection.execute(
                    """
                    SELECT name, SUM(pgsize) AS bytes
                    FROM dbstat
                    GROUP BY name
                    ORDER BY bytes DESC
                    """
                )
            ]
        except sqlite3.OperationalError:
            table_pages = None
        page_size = connection.execute("PRAGMA page_size").fetchone()[0]
        page_count = connection.execute("PRAGMA page_count").fetchone()[0]
        integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
        foreign_key_errors = connection.execute("PRAGMA foreign_key_check").fetchall()

    main_bytes = database_path.stat().st_size if database_path.exists() else 0
    wal_path = Path(f"{database_path}-wal")
    shm_path = Path(f"{database_path}-shm")
    wal_bytes = wal_path.stat().st_size if wal_path.exists() else 0
    shm_bytes = shm_path.stat().st_size if shm_path.exists() else 0
    return {
        "source_epub_bytes": source_bytes,
        "database_main_file_bytes": main_bytes,
        "database_wal_bytes": wal_bytes,
        "database_shm_bytes": shm_bytes,
        "database_total_live_file_bytes": main_bytes + wal_bytes + shm_bytes,
        "sqlite_page_size": page_size,
        "sqlite_page_count": page_count,
        "sqlite_integrity": integrity,
        "foreign_key_errors": len(foreign_key_errors),
        "import_and_recovery_elapsed_seconds": round(elapsed_seconds, 2),
        **counts,
        **byte_totals,
        "largest_sqlite_objects_by_dbstat": table_pages[:12] if table_pages is not None else "dbstat unavailable",
    }


def run(
    document_count: int,
    work_dir: Path | None = None,
    *,
    text_kib_per_document: int = 0,
    recover_chunks: bool = True,
    minimum_source_mib: float = 0.0,
) -> dict:
    if document_count < 1 or document_count > 5000:
        raise ValueError("--documents must be between 1 and 5000")
    if (
        isinstance(text_kib_per_document, bool)
        or not isinstance(text_kib_per_document, int)
        or not 0 <= text_kib_per_document <= 8192
    ):
        raise ValueError("--text-kib-per-document must be between 0 and 8192")

    if (
        isinstance(minimum_source_mib, bool)
        or not isinstance(minimum_source_mib, (int, float))
        or minimum_source_mib < 0
    ):
        raise ValueError("--minimum-source-mib must be a non-negative number")

    temporary = None
    if work_dir is None:
        temporary = tempfile.TemporaryDirectory(prefix="lanternkb-storage-stress-")
        root = Path(temporary.name)
    else:
        root = work_dir.resolve()
        root.mkdir(parents=True, exist_ok=True)
        if any(root.iterdir()):
            raise ValueError("--work-dir must be empty; refusing to reuse an existing directory.")

    docs = root / "epubs"
    docs.mkdir()
    database_path = root / "storage-stress.sqlite3"
    if database_path.exists():
        raise FileExistsError(database_path)

    old_database = kb.DATABASE_FILE
    old_docs = kb.DOCS_DIR
    old_cache = kb._cache_state
    source_bytes = 0
    started = time.monotonic()
    first_import_seconds = 0.0
    unchanged_scan_seconds = 0.0
    try:
        kb.DATABASE_FILE = database_path
        kb.DOCS_DIR = docs
        kb._cache_state = kb.CacheRuntimeState()
        kb._shutdown_event.clear()
        kb.initialise_database()

        for number in range(document_count):
            epub = docs / f"book-{number:04d}.epub"
            write_epub(epub, number, text_kib_per_document)
            source_bytes += epub.stat().st_size

        actual_source_mib = source_bytes / (1024 * 1024)
        if minimum_source_mib and actual_source_mib < minimum_source_mib:
            raise AssertionError(
                f"Generated EPUB corpus is only {actual_source_mib:.2f} MiB; "
                f"the requested minimum is {minimum_source_mib:.2f} MiB."
            )

        # First pass isolates extraction/storage from vector size and model speed.
        with (
            patch.object(kb, "_document_source_roots", return_value=(docs,)),
            patch.object(kb, "EMBEDDING_INDEXING_ENABLED", False),
            patch.object(kb, "FILE_STABILITY_CHECK_SECONDS", 0),
        ):
            import_started = time.monotonic()
            imported = kb.import_documents()
            first_import_seconds = time.monotonic() - import_started
            if imported["failed_sources"] or imported["new_documents"] != document_count:
                raise AssertionError(f"EPUB import did not complete cleanly: {imported}")

            # The unchanged scan measures discovery/stat/SQLite lookup cost
            # without re-extracting, embedding, or verifying every file hash.
            scan_started = time.monotonic()
            unchanged = kb.import_documents(
                automatic=True,
                verify_unchanged_content=False,
            )
            unchanged_scan_seconds = time.monotonic() - scan_started
        if unchanged.get("failed_sources") or unchanged.get("reprocessed_sources"):
            raise AssertionError(f"Unchanged EPUB scan unexpectedly reprocessed sources: {unchanged}")
        if unchanged.get("unchanged_sources") != document_count:
            raise AssertionError(f"Unchanged EPUB scan did not recognise every source: {unchanged}")

        # Estimate the old full-JSON structural representation from the
        # compatibility loader before deleting sources. This is the equivalent
        # legacy payload size for the same imported corpus, not a second DB.
        legacy_structural_json_bytes = 0
        with kb.database() as db:
            source_paths = [
                str(row["path"])
                for row in db.execute("SELECT path FROM source_files ORDER BY path")
            ]
        for source_path in source_paths:
            source_record = kb.load_source_extraction(source_path)
            if source_record is None:
                raise AssertionError("A source extraction vanished during storage comparison.")
            for block in source_record["blocks"]:
                legacy_payload = json.dumps(
                    block["data"],
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode("utf-8")
                legacy_structural_json_bytes += len(legacy_payload)

        compact_structural_json_bytes = 0
        with kb.database() as db:
            compact_structural_json_bytes = int(
                db.execute(
                    "SELECT COALESCE(SUM(length(CAST(block_json AS BLOB))), 0) FROM source_blocks"
                ).fetchone()[0]
            )

        digest = structured_extraction.hashlib.sha256(PNG_BYTES).hexdigest()
        with kb.database() as db:
            document_row = db.execute(
                "SELECT id, extracted_text FROM documents WHERE filename = ?",
                ("book-0000.epub",),
            ).fetchone()
            if document_row is None:
                raise AssertionError("First synthetic EPUB was not persisted.")
            document_id = int(document_row["id"])
            if "Book 0000 chapter two paragraph 06" not in document_row["extracted_text"]:
                raise AssertionError("Canonical EPUB text is incomplete.")
            image_asset_count = db.execute("SELECT COUNT(*) FROM image_assets").fetchone()[0]
            image_occurrence_count = db.execute("SELECT COUNT(*) FROM image_occurrences").fetchone()[0]
            occurrence_context_stats = db.execute(
                """
                SELECT
                    COUNT(*) AS row_count,
                    SUM(CASE WHEN context_compaction_attempted = 1 THEN 1 ELSE 0 END)
                        AS attempted_rows,
                    SUM(CASE WHEN context_start_offset IS NOT NULL
                              AND context_end_offset IS NOT NULL
                        THEN 1 ELSE 0 END) AS compacted_rows
                FROM image_occurrences WHERE document_id = ?
                """,
                (document_id,),
            ).fetchone()
            if image_asset_count != 1:
                raise AssertionError(f"Expected one SHA-256-deduplicated image asset, got {image_asset_count}.")
            if image_occurrence_count != document_count * 2:
                raise AssertionError(
                    f"Expected {document_count * 2} image occurrences, got {image_occurrence_count}."
                )
            if int(occurrence_context_stats["row_count"] or 0) != 2:
                raise AssertionError("Image occurrence context row count is inconsistent.")
            if int(occurrence_context_stats["attempted_rows"] or 0) != 2:
                raise AssertionError("New EPUB occurrence contexts were not processed.")
            if text_kib_per_document >= 32 and int(
                occurrence_context_stats["compacted_rows"] or 0
            ) < 1:
                raise AssertionError("Long EPUB occurrence context was not compacted.")
            source_record = db.execute(
                """
                SELECT storage_format_version
                FROM source_extractions
                WHERE source_path = ?
                """,
                (str((docs / "book-0000.epub").resolve()),),
            ).fetchone()
            if source_record is None or source_record["storage_format_version"] != 3:
                raise AssertionError("New EPUB did not use compact structural storage.")
            raw_text_payloads = [
                json.loads(row["block_json"])
                for row in db.execute(
                    """
                    SELECT block_json FROM source_blocks
                    WHERE source_path = ? AND block_type = 'text'
                    """,
                    (str((docs / "book-0000.epub").resolve()),),
                )
            ]
            if not raw_text_payloads or any("text" in item for item in raw_text_payloads):
                raise AssertionError("A persisted text block still contains duplicate prose.")

            raw_image_payloads = [
                json.loads(row["block_json"])
                for row in db.execute(
                    """
                    SELECT block_json FROM source_blocks
                    WHERE source_path = ? AND block_type = 'image'
                    """,
                    (str((docs / "book-0000.epub").resolve()),),
                )
            ]
            if len(raw_image_payloads) != 2:
                raise AssertionError("Both original image occurrence records must remain.")
            if any(item.get("storage_format") != 3 for item in raw_image_payloads):
                raise AssertionError("Image source blocks are not using compact format v3.")
            if text_kib_per_document >= 32 and any(
                "context_text" in item or "context_text_range" not in item
                for item in raw_image_payloads
            ):
                raise AssertionError(
                    "Long EPUB image context is still duplicated in structural JSON."
                )

        # Remove every original EPUB. All following checks must rely on SQLite.
        for epub in docs.glob("*.epub"):
            epub.unlink()
        if any(docs.iterdir()):
            raise AssertionError("Synthetic source EPUBs were not fully removed.")

        retained = kb.load_source_extraction(str((docs / "book-0000.epub").resolve()))
        if retained is None:
            raise AssertionError("Structural provenance disappeared with its EPUB source.")
        retained_text_blocks = [
            item["data"]["text"]
            for item in retained["blocks"]
            if item["block_type"] == "text"
        ]
        if not any(
            "Book 0000 chapter one paragraph 01" in text
            for text in retained_text_blocks
        ):
            raise AssertionError("Text block could not be reconstructed after source deletion.")

        retained_image_blocks = [
            item["data"]
            for item in retained["blocks"]
            if item["block_type"] == "image"
        ]
        if len(retained_image_blocks) != 2:
            raise AssertionError("Image block metadata was not retained after source deletion.")
        retained_contexts = [
            image.get("context_text", "")
            for image in retained_image_blocks
        ]
        if not any(
            "Book 0000 chapter one paragraph 01" in context
            for context in retained_contexts
        ):
            raise AssertionError("First-chapter image context could not be reconstructed.")
        if not any(
            "Book 0000 chapter two paragraph 01" in context
            for context in retained_contexts
        ):
            raise AssertionError("Second-chapter image context could not be reconstructed.")

        retained_asset = kb.load_image_asset(digest)
        if retained_asset is None or retained_asset["data"] != PNG_BYTES:
            raise AssertionError("Original embedded image bytes did not survive source deletion.")
        retained_occurrences = kb.list_document_image_occurrences(document_id)
        if len(retained_occurrences) != 2:
            raise AssertionError("Image occurrence metadata did not survive source deletion.")
        retained_contexts = [str(item["context_text"]) for item in retained_occurrences]
        if not any("Book 0000 chapter one paragraph 01" in value for value in retained_contexts):
            raise AssertionError("Chapter-one occurrence context could not be rebuilt from SQLite.")
        if not any("Book 0000 chapter two paragraph 01" in value for value in retained_contexts):
            raise AssertionError("Chapter-two occurrence context could not be rebuilt from SQLite.")
        with kb.database() as db:
            if db.execute("SELECT COUNT(*) FROM image_occurrences").fetchone()[0] != document_count * 2:
                raise AssertionError("Image occurrence provenance was lost after source deletion.")

        chunk_count = 0
        if recover_chunks:
            # Second pass proves chunking can be rebuilt from canonical SQLite text,
            # with every original EPUB absent. Embeddings are deterministic/fake.
            test_vector = np.zeros(768, dtype=np.float32)
            test_vector[0] = 1.0
            with (
                patch.object(kb, "_document_source_roots", return_value=(docs,)),
                patch.object(kb, "EMBEDDING_INDEXING_ENABLED", True),
                patch.object(kb, "EMBED_MODEL", "storage-stress-deterministic"),
                patch.object(kb, "embed_text", return_value=test_vector),
                patch.object(kb, "FILE_STABILITY_CHECK_SECONDS", 0),
            ):
                recovered = kb.import_documents()
            if recovered["failed_sources"] or recovered["indexing_failures"]:
                raise AssertionError(f"Chunk recovery failed after source deletion: {recovered}")
            if recovered["backfilled_documents"] != document_count:
                raise AssertionError(
                    f"Expected {document_count} documents to be indexed from SQLite, "
                    f"got {recovered['backfilled_documents']}."
                )
            with kb.database() as db:
                chunk_count = db.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
                if chunk_count < document_count:
                    raise AssertionError(f"Expected chunks for every document, got {chunk_count}.")
                vector_sizes = db.execute(
                    "SELECT MIN(length(embedding)), MAX(length(embedding)) FROM chunks"
                ).fetchone()
                expected_vector_bytes = int(test_vector.nbytes)
                if tuple(int(value) for value in vector_sizes) != (
                    expected_vector_bytes, expected_vector_bytes
                ):
                    raise AssertionError(
                        "Stored stress-test embeddings do not match the 768-dimensional "
                        f"float32 vector size of {expected_vector_bytes} bytes: {tuple(vector_sizes)}"
                    )
        else:
            with kb.database() as db:
                chunk_count = int(db.execute("SELECT COUNT(*) FROM chunks").fetchone()[0])
            if chunk_count:
                raise AssertionError("Chunk recovery was disabled but chunks unexpectedly exist.")

        elapsed = time.monotonic() - started
        report = storage_report(database_path, source_bytes, elapsed)
        report["source_corpus_mib"] = round(source_bytes / (1024 * 1024), 2)
        report["sqlite_storage_breakdown"] = inspect_database(database_path, top=20)
        report["legacy_equivalent_structural_json_bytes"] = legacy_structural_json_bytes
        report["compact_structural_json_bytes_before_source_deletion"] = compact_structural_json_bytes
        report["estimated_structural_json_bytes_saved"] = max(
            0, legacy_structural_json_bytes - compact_structural_json_bytes
        )
        report["estimated_structural_json_reduction_percent"] = round(
            max(0, legacy_structural_json_bytes - compact_structural_json_bytes)
            * 100 / legacy_structural_json_bytes,
            2,
        ) if legacy_structural_json_bytes else 0.0
        report["source_files_remaining"] = len(list(docs.glob("*.epub")))
        report["source_deleted_text_and_images_retained"] = True
        report["source_deleted_image_occurrence_contexts_retained"] = True
        report["chunks_rebuilt_without_original_sources"] = chunk_count if recover_chunks else None
        report["chunk_recovery_exercised"] = recover_chunks
        report["stress_embedding_dimensions"] = 768 if recover_chunks else None
        report["stress_embedding_vector_bytes"] = 768 * 4 if recover_chunks else None
        report["text_kib_per_document_requested"] = text_kib_per_document
        report["first_pass_import_seconds"] = round(first_import_seconds, 3)
        report["unchanged_scan_seconds"] = round(unchanged_scan_seconds, 3)
        report["first_pass_documents_per_second"] = round(
            document_count / first_import_seconds, 2
        ) if first_import_seconds > 0 else None
        report["first_pass_source_mib_per_second"] = round(
            source_bytes / (1024 * 1024) / first_import_seconds, 2
        ) if first_import_seconds > 0 else None
        report["unchanged_scan_documents_per_second"] = round(
            document_count / unchanged_scan_seconds, 2
        ) if unchanged_scan_seconds > 0 else None
        report["test_result"] = "PASS"
        return report
    finally:
        kb.DATABASE_FILE = old_database
        kb.DOCS_DIR = old_docs
        kb._cache_state = old_cache
        kb._shutdown_event.clear()
        if temporary is not None:
            temporary.cleanup()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--documents", type=int, default=1000)
    parser.add_argument("--text-kib-per-document", type=int, default=0)
    parser.add_argument(
        "--minimum-source-mib",
        type=float,
        default=0.0,
        help="Fail unless the generated EPUB archives reach at least this many MiB.",
    )
    parser.add_argument("--skip-chunk-recovery", action="store_true")
    parser.add_argument("--work-dir", type=Path, default=None)
    args = parser.parse_args()
    print(json.dumps(
        run(
            args.documents,
            args.work_dir,
            text_kib_per_document=args.text_kib_per_document,
            recover_chunks=not args.skip_chunk_recovery,
            minimum_source_mib=args.minimum_source_mib,
        ),
        indent=2,
    ))


if __name__ == "__main__":
    main()
