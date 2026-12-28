"""Row-aware table chunking and transactional replacement tests."""

from __future__ import annotations

from dataclasses import asdict, replace
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

import lantern_kb as kb
import retrieval_index
import structured_extraction


class RowAwareChunkingTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory(prefix="lantern-row-chunk-tests-")
        self.root = Path(self.temp_dir.name)
        self.docs = self.root / "docs"
        self.docs.mkdir()
        self.original_database = kb.DATABASE_FILE
        self.original_docs_dir = kb.DOCS_DIR
        self.original_chunk_size = kb.CHUNK_SIZE
        self.original_chunk_step = kb.CHUNK_STEP
        self.original_cache_state = kb._cache_state
        kb.DATABASE_FILE = self.root / "knowledge.sqlite3"
        kb.DOCS_DIR = self.docs
        kb._cache_state = kb.CacheRuntimeState()
        kb._shutdown_event.clear()
        kb.initialise_database()
        self.vector = np.asarray([1.0, 0.25, 0.125], dtype=np.float32)

    def tearDown(self):
        kb.DATABASE_FILE = self.original_database
        kb.DOCS_DIR = self.original_docs_dir
        kb.CHUNK_SIZE = self.original_chunk_size
        kb.CHUNK_STEP = self.original_chunk_step
        kb._cache_state = self.original_cache_state
        kb._shutdown_event.clear()
        self.temp_dir.cleanup()

    def add_table_document(
        self,
        table: structured_extraction.TableBlock,
        *,
        filename: str = "table.md",
        before: str = "",
        after: str = "",
        table_text_override: str | None = None,
        source_serializer_version: int | None = None,
    ) -> tuple[int, str, str, tuple[tuple[int, int], ...], Path]:
        serialized_table_text, _prefix, row_spans, _suffix = (
            structured_extraction.serialize_table_for_chunking(table, 1)
        )
        table_text = (
            serialized_table_text
            if table_text_override is None
            else table_text_override
        )
        stored_serializer_version = (
            structured_extraction.CANONICAL_TEXT_SERIALIZER_VERSION
            if source_serializer_version is None
            else source_serializer_version
        )
        parts = []
        if before:
            parts.append(before.strip())
        table_start = len(before.strip()) + (2 if before.strip() else 0)
        parts.append(table_text)
        if after:
            parts.append(after.strip())
        canonical = "\n\n".join(parts)
        table_end = table_start + len(table_text)
        source = self.docs / filename
        source.write_text(canonical, encoding="utf-8")
        source_path = str(source.resolve())
        digest = hashlib.sha256(source.read_bytes()).hexdigest()

        with kb.database() as db:
            cursor = db.execute(
                """
                INSERT INTO documents(content_hash, filename, extracted_text)
                VALUES (?, ?, ?)
                """,
                (hashlib.sha256(canonical.encode("utf-8")).hexdigest(), filename, canonical),
            )
            document_id = int(cursor.lastrowid)
            metadata = source.stat()
            db.execute(
                """
                INSERT INTO source_files(
                    path, document_id, file_mtime_ns, file_size, extraction_version,
                    extraction_profile
                ) VALUES (?, ?, ?, ?, 0, ?)
                """,
                (source_path, document_id, metadata.st_mtime_ns, metadata.st_size, "a" * 64),
            )
            db.execute(
                """
                INSERT INTO source_extractions(
                    source_path, document_id, source_identity, source_sha256,
                    extraction_profile, block_schema_version, serializer_version
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    source_path, document_id, source_path, digest, "a" * 64,
                    1, stored_serializer_version,
                ),
            )
            db.execute(
                """
                INSERT INTO source_blocks(
                    source_path, block_index, block_type, start_offset, end_offset,
                    page_number, section_path_json, location, block_json
                ) VALUES (?, 0, 'table', ?, ?, ?, ?, ?, ?)
                """,
                (
                    source_path,
                    table_start,
                    table_end,
                    table.page_number,
                    json.dumps(list(table.section_path)),
                    table.location,
                    json.dumps({"type": "table", **asdict(table)}, ensure_ascii=False),
                ),
            )
        return document_id, canonical, table_text, row_spans, source

    @staticmethod
    def table(
        row_count: int = 4,
        *,
        headers: tuple[str, ...] = ("Part", "Value", "Notes"),
        header_rows: tuple[tuple[str, ...], ...] | None = None,
        caption: str = "Measured component values",
        merged_cells: tuple[tuple[int, int, int, int], ...] = (),
        section_path: tuple[str, ...] = ("Hardware", "Measurements"),
        page_number: int | None = 2,
        location: str = "chapter 2, table 1",
        value_length: int = 12,
    ) -> structured_extraction.TableBlock:
        rows = tuple(
            (
                f"ROW-{number:03d}",
                f"{number * 17:05d}",
                (f"note-{number}-" + "x" * value_length) if number % 2 else "",
            )
            for number in range(1, row_count + 1)
        )
        if header_rows is None:
            header_rows = (headers,) if headers else ()
        return structured_extraction.TableBlock(
            rows=rows,
            headers=headers,
            header_rows=header_rows,
            caption=caption,
            header_source="docx-marked" if header_rows else "",
            merged_cells=merged_cells,
            alignments=("left", "right", "left"),
            page_number=page_number,
            section_path=section_path,
            location=location,
        )

    def specs_for(self, document_id: int, canonical: str):
        with kb.database() as db:
            return kb.build_document_chunk_specs(db, document_id, canonical)

    def test_table_serializer_exposes_exact_canonical_row_spans(self):
        table = self.table(row_count=3, merged_cells=((0, 1, 2, 1),))
        table_text, prefix, row_spans, suffix = (
            structured_extraction.serialize_table_for_chunking(table, 3)
        )
        line_separator = "\n"
        expected_rows = [
            line for line in table_text.split(line_separator)
            if line.startswith("Row ")
        ]

        self.assertTrue(table_text.startswith(prefix))
        self.assertIn(line_separator, prefix)
        self.assertNotIn("\\n", prefix)
        self.assertTrue(suffix.startswith("Merged cells:"))
        self.assertIn(line_separator, suffix)
        self.assertNotIn("\\n", suffix)
        self.assertEqual(len(row_spans), 3)
        self.assertEqual(len(expected_rows), 3)
        self.assertEqual(
            table_text,
            line_separator.join([
                *prefix.split(line_separator),
                *expected_rows,
                *suffix.split(line_separator),
            ]),
        )

        cursor = len(prefix) + len(line_separator)
        for expected_row, (start, end) in zip(expected_rows, row_spans):
            self.assertEqual(start, cursor)
            self.assertEqual(end, start + len(expected_row))
            row_text = table_text[start:end]
            self.assertEqual(row_text, expected_row)
            self.assertTrue(row_text.startswith("Row "))
            self.assertNotIn(line_separator, row_text)
            self.assertEqual(
                table_text[start - len(line_separator):start],
                line_separator,
            )
            self.assertEqual(table_text[end:end + len(line_separator)], line_separator)
            cursor = end + len(line_separator)

        self.assertEqual(table_text[cursor:], suffix)


    def test_table_serializer_keeps_embedded_cell_newlines_inside_one_row(self):
        cell_value = "first line\nsecond line"
        table = structured_extraction.TableBlock(
            rows=((cell_value, "42"), ("third", "99")),
            headers=("Description", "Value"),
            header_rows=(("Description", "Value"),),
            header_source="fixture-marked",
            caption="Embedded newline fixture",
            location="fixture table",
        )
        table_text, prefix, row_spans, suffix = (
            structured_extraction.serialize_table_for_chunking(table, 4)
        )

        expected_first_row = (
            'Row 1: "Description"="first line\\nsecond line" | "Value"="42"'
        )
        self.assertEqual(len(row_spans), 2)
        start, end = row_spans[0]
        self.assertEqual(table_text[start:end], expected_first_row)
        self.assertIn("\\n", table_text[start:end])
        self.assertNotIn("\n", table_text[start:end])
        self.assertEqual(
            table_text,
            "\n".join([
                *prefix.split("\n"),
                expected_first_row,
                table_text[row_spans[1][0]:row_spans[1][1]],
                *suffix.split("\n"),
            ]),
        )
        second_start, second_end = row_spans[1]
        self.assertEqual(
            table_text[second_start:second_end],
            'Row 2: "Description"="third" | "Value"="99"',
        )

    def test_legacy_table_without_its_source_uses_indivisible_canonical_fallback(self):
        table = self.table(row_count=12)
        current_text, _prefix, _row_spans, _suffix = (
            structured_extraction.serialize_table_for_chunking(table, 1)
        )
        legacy_text = current_text.replace("\n", "\\n")
        document_id, canonical, _table_text, _rows, source = self.add_table_document(
            table,
            table_text_override=legacy_text,
            source_serializer_version=1,
        )
        source.unlink()

        kb.CHUNK_SIZE = 96
        specs = self.specs_for(document_id, canonical)

        self.assertFalse(source.exists())
        self.assertEqual(len(specs), 1)
        spec = specs[0]
        self.assertEqual(spec.chunk_layout_version, kb.ROW_AWARE_CHUNK_LAYOUT_VERSION)
        self.assertEqual(spec.start_offset, 0)
        self.assertEqual(spec.end_offset, len(legacy_text))
        self.assertEqual(canonical[spec.start_offset:spec.end_offset], legacy_text)
        self.assertIn("Document section: Hardware > Measurements", spec.chunk_context)
        with kb.database() as db:
            stored = db.execute(
                "SELECT extracted_text FROM documents WHERE id = ?",
                (document_id,),
            ).fetchone()
        self.assertEqual(stored["extracted_text"], legacy_text)

    def test_non_integer_table_offsets_fall_back_to_one_indivisible_document_chunk(self):
        table = self.table(row_count=12)
        document_id, canonical, _table_text, _rows, source = self.add_table_document(table)
        with kb.database() as db:
            db.execute(
                "UPDATE source_blocks SET start_offset = ?, end_offset = ? WHERE source_path = ?",
                ("not-an-offset", "not-an-offset", str(source.resolve())),
            )

        specs = self.specs_for(document_id, canonical)

        self.assertEqual(len(specs), 1)
        self.assertEqual(specs[0].start_offset, 0)
        self.assertEqual(specs[0].end_offset, len(canonical))
        self.assertEqual(canonical[specs[0].start_offset:specs[0].end_offset], canonical)
        self.assertEqual(specs[0].chunk_context, "")

    def test_malformed_section_metadata_falls_back_without_losing_table_text(self):
        table = self.table(row_count=12)
        document_id, canonical, _table_text, _rows, source = self.add_table_document(table)
        with kb.database() as db:
            db.execute(
                "UPDATE source_blocks SET section_path_json = ? WHERE source_path = ?",
                ("{malformed-json", str(source.resolve())),
            )

        specs = self.specs_for(document_id, canonical)

        self.assertEqual(len(specs), 1)
        self.assertEqual(specs[0].start_offset, 0)
        self.assertEqual(specs[0].end_offset, len(canonical))
        self.assertEqual(canonical[specs[0].start_offset:specs[0].end_offset], canonical)
        self.assertEqual(specs[0].chunk_context, "")

    def test_overlapping_source_table_blocks_fall_back_to_one_indivisible_chunk(self):
        table = self.table(row_count=12)
        document_id, canonical, _table_text, _rows, source = self.add_table_document(table)
        source_path = str(source.resolve())
        with kb.database() as db:
            original = db.execute(
                """
                SELECT start_offset, end_offset, page_number, section_path_json,
                       location, block_json
                FROM source_blocks WHERE source_path = ? AND block_index = 0
                """,
                (source_path,),
            ).fetchone()
            db.execute(
                """
                INSERT INTO source_blocks(
                    source_path, block_index, block_type, start_offset, end_offset,
                    page_number, section_path_json, location, block_json
                ) VALUES (?, 1, 'table', ?, ?, ?, ?, ?, ?)
                """,
                (
                    source_path, int(original[0]) + 1, original[1], original[2],
                    original[3], "overlapping duplicate range", original[5],
                ),
            )

        specs = self.specs_for(document_id, canonical)

        self.assertEqual(len(specs), 1)
        self.assertEqual(specs[0].start_offset, 0)
        self.assertEqual(specs[0].end_offset, len(canonical))
        self.assertEqual(canonical[specs[0].start_offset:specs[0].end_offset], canonical)
        self.assertEqual(specs[0].chunk_context, "")

    def test_table_context_larger_than_safe_repetition_limit_is_rejected_without_truncation(self):
        caption = "Large source caption " + (
            "c" * (kb.MAX_TABLE_CHUNK_CONTEXT_CHARS + 1)
        )
        table = self.table(row_count=2, caption=caption)
        document_id, canonical, _table_text, _rows, _source = self.add_table_document(table)
        kb.CHUNK_SIZE = 120

        with self.assertRaisesRegex(ValueError, "too large to repeat safely"):
            self.specs_for(document_id, canonical)

    def test_repeated_table_context_expansion_limit_is_enforced(self):
        caption = "Repeated source context " + ("x" * 1400)
        table = self.table(row_count=48, caption=caption)
        document_id, canonical, _table_text, _rows, _source = self.add_table_document(table)
        kb.CHUNK_SIZE = 150

        with self.assertRaisesRegex(ValueError, "expansion limit"):
            self.specs_for(document_id, canonical)

    def test_row_aware_chunk_count_limit_is_enforced(self):
        table = self.table(row_count=8)
        document_id, canonical, _table_text, _rows, _source = self.add_table_document(table)
        kb.CHUNK_SIZE = 120

        with patch.object(kb, "MAX_CHUNKS_PER_DOCUMENT", 2):
            with self.assertRaisesRegex(ValueError, "more than 2 chunks"):
                self.specs_for(document_id, canonical)

    def test_small_table_stays_as_one_real_canonical_range(self):
        table = self.table(row_count=2, merged_cells=((1, 0, 2, 1),))
        document_id, canonical, table_text, _rows, _source = self.add_table_document(table)
        kb.CHUNK_SIZE = 4096
        specs = self.specs_for(document_id, canonical)

        self.assertEqual(len(specs), 1)
        spec = specs[0]
        self.assertEqual(spec.chunk_layout_version, kb.ROW_AWARE_CHUNK_LAYOUT_VERSION)
        self.assertEqual(canonical[spec.start_offset:spec.end_offset], table_text)
        self.assertIn("Document section: Hardware > Measurements", spec.chunk_context)
        self.assertIn("Merged cell source value at row 2, column 1", spec.chunk_context)
        self.assertIn('"ROW-001"', spec.chunk_context)
        self.assertEqual(spec.start_offset, 0)
        self.assertEqual(spec.end_offset, len(canonical))

    def test_large_table_groups_only_complete_consecutive_rows_and_repeats_context(self):
        table = self.table(row_count=24, value_length=20)
        document_id, canonical, table_text, row_spans, _source = self.add_table_document(table)
        kb.CHUNK_SIZE = 640
        kb.CHUNK_STEP = 400
        specs = self.specs_for(document_id, canonical)

        self.assertGreater(len(specs), 1)
        observed_rows = []
        for spec in specs:
            excerpt = canonical[spec.start_offset:spec.end_offset]
            self.assertTrue(excerpt.startswith("Row "))
            self.assertEqual(spec.chunk_layout_version, kb.ROW_AWARE_CHUNK_LAYOUT_VERSION)
            self.assertIn("Document section: Hardware > Measurements", spec.chunk_context)
            self.assertIn("Source page: 2", spec.chunk_context)
            self.assertIn("Caption: Measured component values", spec.chunk_context)
            self.assertIn("Headers (source-confirmed: docx-marked):", spec.chunk_context)
            self.assertIn("Header row 1:", spec.chunk_context)
            rows_in_chunk = [line for line in excerpt.splitlines() if line.startswith("Row ")]
            self.assertGreaterEqual(len(rows_in_chunk), 1)
            # No logical row may be split at a chunk edge.
            self.assertTrue(excerpt.endswith(rows_in_chunk[-1]))
            observed_rows.extend(rows_in_chunk)

        expected_rows = [line for line in table_text.splitlines() if line.startswith("Row ")]
        self.assertEqual(observed_rows, expected_rows)
        for number, row_span in enumerate(row_spans, start=1):
            start, end = row_span
            canonical_row = table_text[start:end]
            self.assertIn(canonical_row, canonical)

    def test_deduplicated_source_files_keep_separate_section_and_page_context(self):
        table = self.table(row_count=10)
        document_id, canonical, table_text, _rows, first_source = (
            self.add_table_document(table, filename="first-source.md")
        )
        second_payload = asdict(table)
        second_payload["page_number"] = 9
        second_payload["section_path"] = ("Second archive", "Measurements")
        second_table = structured_extraction.TableBlock(**second_payload)
        second_source = self.docs / "second-source.md"
        second_source.write_text(canonical, encoding="utf-8")
        second_stat = second_source.stat()
        second_path = str(second_source.resolve())

        with kb.database() as db:
            db.execute(
                """
                INSERT INTO source_files(
                    path, document_id, file_mtime_ns, file_size,
                    extraction_version, extraction_profile
                ) VALUES (?, ?, ?, ?, 0, ?)
                """,
                (
                    second_path, document_id, second_stat.st_mtime_ns,
                    second_stat.st_size, "b" * 64,
                ),
            )
            db.execute(
                """
                INSERT INTO source_extractions(
                    source_path, document_id, source_identity, source_sha256,
                    extraction_profile, block_schema_version, serializer_version
                ) VALUES (?, ?, ?, ?, ?, 1, ?)
                """,
                (
                    second_path, document_id, second_path,
                    hashlib.sha256(second_source.read_bytes()).hexdigest(),
                    "b" * 64,
                    structured_extraction.CANONICAL_TEXT_SERIALIZER_VERSION,
                ),
            )
            db.execute(
                """
                INSERT INTO source_blocks(
                    source_path, block_index, block_type, start_offset, end_offset,
                    page_number, section_path_json, location, block_json
                ) VALUES (?, 0, 'table', 0, ?, ?, ?, ?, ?)
                """,
                (
                    second_path,
                    len(table_text),
                    second_table.page_number,
                    json.dumps(list(second_table.section_path)),
                    second_table.location,
                    json.dumps({"type": "table", **asdict(second_table)}, ensure_ascii=False),
                ),
            )

        kb.CHUNK_SIZE = 420
        specs = self.specs_for(document_id, canonical)
        self.assertGreater(len(specs), 1)
        for spec in specs:
            self.assertIn("Source document: first-source.md", spec.chunk_context)
            self.assertIn("Source document: second-source.md", spec.chunk_context)
            self.assertIn("Document section: Hardware > Measurements", spec.chunk_context)
            self.assertIn("Document section: Second archive > Measurements", spec.chunk_context)
            self.assertIn("Source page: 2", spec.chunk_context)
            self.assertIn("Source page: 9", spec.chunk_context)
        self.assertEqual(canonical[:len(table_text)], table_text)
        self.assertTrue(first_source.exists())

    def test_headerless_table_preserves_positions_and_never_claims_source_headers(self):
        table = structured_extraction.TableBlock(
            rows=(
                ("alpha", "", "gamma"),
                ("delta", "epsilon", ""),
                ("zeta", "", "theta"),
            ),
            caption="Headerless record set",
            section_path=("Appendix",),
            page_number=5,
            location="appendix rows",
        )
        document_id, canonical, _table_text, _rows, _source = self.add_table_document(table)
        kb.CHUNK_SIZE = 150
        specs = self.specs_for(document_id, canonical)

        self.assertGreater(len(specs), 1)
        for spec in specs:
            self.assertIn("No source-confirmed header row", spec.chunk_context)
            self.assertNotIn("Headers (source-confirmed:", spec.chunk_context)
            self.assertIn('Empty cells are represented by ""', spec.chunk_context)
            excerpt = canonical[spec.start_offset:spec.end_offset]
            self.assertTrue(
                "Column 1" in excerpt or "Column 1" in spec.chunk_context
            )
            self.assertTrue(
                "Column 2" in excerpt or "Column 2" in spec.chunk_context
            )
        materialized = "\n".join(spec.materialize(canonical) for spec in specs)
        self.assertIn('"Column 1"="alpha" | "Column 2"="" | "Column 3"="gamma"', materialized)
        self.assertIn('"Column 1"="delta" | "Column 2"="epsilon" | "Column 3"=""', materialized)

    def test_merged_cells_blank_cells_caption_heading_and_page_provenance_are_repeated(self):
        table = self.table(
            row_count=8,
            merged_cells=((1, 0, 2, 1), (2, 1, 1, 2)),
            caption="Merged-cell layout",
            section_path=("Service manual", "Repair data"),
            page_number=7,
            location="page 7, table 3",
        )
        source_rows = list(table.rows)
        source_rows[1] = (
            source_rows[1][0],
            "ROW-002",
            source_rows[1][2],
        )
        table = replace(table, rows=tuple(source_rows))
        document_id, canonical, _table_text, _rows, _source = self.add_table_document(table)
        kb.CHUNK_SIZE = 400
        specs = self.specs_for(document_id, canonical)

        self.assertGreater(len(specs), 1)
        for spec in specs:
            self.assertIn("Caption: Merged-cell layout", spec.chunk_context)
            self.assertIn("Document section: Service manual > Repair data", spec.chunk_context)
            self.assertIn("Source page: 7", spec.chunk_context)
            self.assertIn("Source location: page 7, table 3", spec.chunk_context)
            self.assertIn("Merged cells:", spec.chunk_context)
            self.assertIn("Merged cell source value at row 2, column 1", spec.chunk_context)
            self.assertIn('"ROW-001"', spec.chunk_context)
            self.assertIn("Merged cell source value at row 3, column 2", spec.chunk_context)
            self.assertIn('"ROW-002"', spec.chunk_context)
            self.assertIn('Empty cells are represented by ""', spec.chunk_context)
        for spec in specs:
            self.assertEqual(
                canonical[spec.start_offset:spec.end_offset],
                spec.materialize(canonical).split(kb.CHUNK_CONTEXT_SEPARATOR, 1)[-1],
            )

    def test_single_oversized_row_is_kept_whole_without_truncating_values(self):
        large_value = "MEASURED-VALUE-" + ("z" * 900)
        table = structured_extraction.TableBlock(
            rows=(("oversized-row", large_value, ""), ("small-row", "42", "ok")),
            headers=("Identifier", "Full value", "Comment"),
            header_rows=(("Identifier", "Full value", "Comment"),),
            caption="Long source value",
            section_path=("Diagnostics",),
        )
        document_id, canonical, _table_text, _rows, _source = self.add_table_document(table)
        kb.CHUNK_SIZE = 120
        specs = self.specs_for(document_id, canonical)

        first_row_specs = [
            spec for spec in specs
            if "oversized-row" in canonical[spec.start_offset:spec.end_offset]
        ]
        self.assertEqual(len(first_row_specs), 1)
        oversized_spec = first_row_specs[0]
        oversized_excerpt = canonical[
            oversized_spec.start_offset:oversized_spec.end_offset
        ]
        self.assertGreater(len(oversized_excerpt), kb.CHUNK_SIZE)
        self.assertIn(large_value, oversized_excerpt)
        self.assertTrue(oversized_excerpt.endswith('"Column 3' + '"=""'))

    def test_prose_keeps_character_windows_outside_row_aware_table(self):
        before = "Introductory prose " * 40
        after = "Closing prose " * 35
        table = self.table(row_count=10)
        document_id, canonical, _table_text, _rows, _source = self.add_table_document(
            table, before=before, after=after
        )
        kb.CHUNK_SIZE = 200
        kb.CHUNK_STEP = 150
        specs = self.specs_for(document_id, canonical)

        prose = [spec for spec in specs if spec.chunk_layout_version == 1]
        rows = [spec for spec in specs if spec.chunk_layout_version == kb.ROW_AWARE_CHUNK_LAYOUT_VERSION]
        self.assertGreater(len(prose), 1)
        self.assertGreater(len(rows), 1)
        self.assertTrue(any(canonical[s.start_offset:s.end_offset].startswith("Introductory") for s in prose))
        self.assertTrue(any(canonical[s.start_offset:s.end_offset].startswith("Closing") for s in prose))
        for left, right in zip(specs, specs[1:]):
            self.assertLessEqual(left.start_offset, right.start_offset)
        for spec in specs:
            self.assertTrue(
                0 <= spec.start_offset < spec.end_offset <= len(canonical)
            )

    def test_restart_and_original_source_deletion_leave_table_structure_and_chunks(self):
        table = self.table(row_count=14)
        document_id, canonical, _table_text, _rows, source = self.add_table_document(table)
        kb.CHUNK_SIZE = 320
        with kb.database() as db, patch.object(kb, "embed_text", return_value=self.vector):
            did_work, written, failures, dimension = kb._ensure_document_chunks(
                db, document_id, source.name, canonical, "row-aware-test"
            )
        self.assertTrue(did_work)
        self.assertEqual(failures, 0)
        self.assertGreater(written, 1)
        self.assertEqual(dimension, 3)

        before = self.specs_for(document_id, canonical)
        source.unlink()
        kb._cache_state = kb.CacheRuntimeState()
        with kb.database() as db:
            rows = db.execute(
                """
                SELECT chunk_number, start_offset, end_offset, chunk_context,
                       chunk_layout_version, embedding
                FROM chunks WHERE document_id = ? ORDER BY chunk_number
                """,
                (document_id,),
            ).fetchall()
        self.assertEqual(len(rows), len(before))
        for row, spec in zip(rows, before):
            self.assertEqual(int(row["start_offset"]), spec.start_offset)
            self.assertEqual(int(row["end_offset"]), spec.end_offset)
            self.assertEqual(row["chunk_context"], spec.chunk_context)
            self.assertEqual(int(row["chunk_layout_version"]), spec.chunk_layout_version)
            self.assertEqual(len(bytes(row["embedding"])), 12)

        generation = kb.rebuild_and_publish_cache("row-aware-test")
        self.assertEqual(generation.row_count, len(before))
        self.assertEqual(generation.chunk_contexts, tuple(spec.chunk_context for spec in before))
        path = str(source.resolve())
        restored = kb.load_source_extraction(path)
        self.assertIsNotNone(restored)
        self.assertEqual(len(restored["blocks"]), 1)

    def test_semantic_and_keyword_retrieval_use_identical_logical_chunk_text(self):
        table = self.table(row_count=18)
        document_id, canonical, _table_text, _rows, source = self.add_table_document(table)
        kb.CHUNK_SIZE = 500
        with kb.database() as db, patch.object(kb, "embed_text", return_value=self.vector):
            kb._ensure_document_chunks(
                db, document_id, source.name, canonical, "aligned-test"
            )
        lexical_state = retrieval_index.ensure_index(kb.database, "aligned-test")
        self.assertEqual(lexical_state["status"], "ready")
        cache = kb.rebuild_and_publish_cache("aligned-test")
        lexical = retrieval_index.search_lexical_candidates(
            kb.read_only_database,
            "aligned-test",
            "ROW-011",
            limit=30,
        )
        self.assertEqual(lexical["status"], "ready")
        self.assertTrue(lexical["candidates"])

        semantic = kb._rank_semantic_candidates(
            self.vector,
            cache,
            limit=30,
            min_score=-1.0,
        )
        semantic_by_key = {item["passage_key"]: item for item in semantic}
        with kb.database() as db:
            for candidate in lexical["candidates"]:
                key = candidate["passage_key"]
                self.assertIn(key, semantic_by_key)
                self.assertEqual(
                    candidate["chunk_context"],
                    semantic_by_key[key]["chunk_context"],
                )
                row = db.execute(
                    "SELECT extracted_text FROM documents WHERE id = ?",
                    (document_id,),
                ).fetchone()
                body = row["extracted_text"][
                    candidate["start_offset"]:candidate["end_offset"]
                ]
                expected_text = (
                    candidate["chunk_context"] + kb.CHUNK_CONTEXT_SEPARATOR + body
                    if candidate["chunk_context"] else body
                )
                fts_text = db.execute(
                    f"SELECT chunk_text FROM {retrieval_index.FTS_TABLE} WHERE rowid = ?",
                    (candidate["chunk_id"],),
                ).fetchone()["chunk_text"]
                self.assertEqual(fts_text, expected_text)

        # Exercise the final retrieval formatting path, not just the two
        # candidate indexes. A matching row must arrive with the table meaning
        # needed to interpret its value (caption, headings and provenance).
        matching = [
            candidate for candidate in lexical["candidates"]
            if "ROW-011" in canonical[
                candidate["start_offset"]:candidate["end_offset"]
            ]
        ]
        self.assertTrue(matching, "The lexical search did not find the requested table row.")
        formatted, generation = kb._format_ranked_candidates(
            matching[:1],
            top_k=1,
            generation=cache.generation,
            ranking_name="row-aware acceptance",
        )
        self.assertEqual(generation, cache.generation)
        self.assertIn("Measured component values", formatted)
        self.assertIn('"Part"', formatted)
        self.assertIn('"Value"', formatted)
        self.assertIn('"Notes"', formatted)
        self.assertIn("ROW-011", formatted)
        self.assertIn("Document section: Hardware > Measurements", formatted)
        self.assertIn("Source page: 2", formatted)
        self.assertIn("Source location: chapter 2, table 1", formatted)

    def test_embedding_failure_keeps_previous_chunks_embeddings_cache_and_fts(self):
        table = self.table(row_count=18)
        document_id, canonical, _table_text, _rows, source = self.add_table_document(table)
        kb.CHUNK_SIZE = 1600
        with kb.database() as db, patch.object(kb, "embed_text", return_value=self.vector):
            kb._ensure_document_chunks(db, document_id, source.name, canonical, "failure-test")
        self.assertEqual(retrieval_index.ensure_index(kb.database, "failure-test")["status"], "ready")
        active = kb.rebuild_and_publish_cache("failure-test")
        with kb.database() as db:
            old_rows = [
                tuple(row)
                for row in db.execute(
                    """
                    SELECT chunk_number, start_offset, end_offset, chunk_context,
                           chunk_layout_version, embedding
                    FROM chunks WHERE document_id = ? AND embedding_model = ?
                    ORDER BY chunk_number
                    """,
                    (document_id, "failure-test"),
                )
            ]
            old_fts = [
                tuple(row)
                for row in db.execute(
                    f"SELECT rowid, chunk_text FROM {retrieval_index.FTS_TABLE} ORDER BY rowid"
                )
            ]

        kb.CHUNK_SIZE = 250
        with kb.database() as db, patch.object(
            kb, "embed_text", side_effect=[self.vector, RuntimeError("injected embed failure")]
        ):
            did_work, written, failures, _dimension = kb._ensure_document_chunks(
                db, document_id, source.name, canonical, "failure-test"
            )
        self.assertFalse(did_work)
        self.assertEqual(failures, 1)
        self.assertGreaterEqual(written, 0)
        self.assertIs(kb.get_active_cache()[0], active)
        self.assertFalse(kb.get_active_cache()[1])
        with kb.database() as db:
            new_rows = [
                tuple(row)
                for row in db.execute(
                    """
                    SELECT chunk_number, start_offset, end_offset, chunk_context,
                           chunk_layout_version, embedding
                    FROM chunks WHERE document_id = ? AND embedding_model = ?
                    ORDER BY chunk_number
                    """,
                    (document_id, "failure-test"),
                )
            ]
            new_fts = [
                tuple(row)
                for row in db.execute(
                    f"SELECT rowid, chunk_text FROM {retrieval_index.FTS_TABLE} ORDER BY rowid"
                )
            ]
            stage_count = db.execute(
                "SELECT COUNT(*) FROM chunk_rebuild_staging"
            ).fetchone()[0]
        self.assertEqual(new_rows, old_rows)
        self.assertEqual(new_fts, old_fts)
        self.assertEqual(stage_count, 0)
        self.assertEqual(retrieval_index.get_status(kb.database)["status"], "ready")

    def test_failed_atomic_fts_swap_rolls_back_chunks_and_previous_index(self):
        table = self.table(row_count=15)
        document_id, canonical, _table_text, _rows, source = self.add_table_document(table)
        kb.CHUNK_SIZE = 1600
        with kb.database() as db, patch.object(kb, "embed_text", return_value=self.vector):
            kb._ensure_document_chunks(db, document_id, source.name, canonical, "swap-failure-test")
        self.assertEqual(
            retrieval_index.ensure_index(kb.database, "swap-failure-test")["status"],
            "ready",
        )
        active = kb.rebuild_and_publish_cache("swap-failure-test")
        with kb.database() as db:
            before = [
                tuple(row)
                for row in db.execute(
                    """
                    SELECT chunk_number, start_offset, end_offset, chunk_context,
                           chunk_layout_version, embedding
                    FROM chunks WHERE document_id = ? AND embedding_model = ?
                    ORDER BY chunk_number
                    """,
                    (document_id, "swap-failure-test"),
                )
            ]
            before_fts = [
                tuple(row)
                for row in db.execute(
                    f"SELECT rowid, chunk_text FROM {retrieval_index.FTS_TABLE} ORDER BY rowid"
                )
            ]

        kb.CHUNK_SIZE = 280
        with kb.database() as db, patch.object(
            kb, "embed_text", return_value=self.vector
        ), patch.object(
            retrieval_index,
            "index_document_chunks_in_transaction",
            side_effect=RuntimeError("injected FTS replacement failure"),
        ):
            did_work, _written, failures, _dimension = kb._ensure_document_chunks(
                db, document_id, source.name, canonical, "swap-failure-test"
            )
        self.assertFalse(did_work)
        self.assertEqual(failures, 1)
        self.assertIs(kb.get_active_cache()[0], active)
        self.assertFalse(kb.get_active_cache()[1])

        with kb.database() as db:
            after = [
                tuple(row)
                for row in db.execute(
                    """
                    SELECT chunk_number, start_offset, end_offset, chunk_context,
                           chunk_layout_version, embedding
                    FROM chunks WHERE document_id = ? AND embedding_model = ?
                    ORDER BY chunk_number
                    """,
                    (document_id, "swap-failure-test"),
                )
            ]
            after_fts = [
                tuple(row)
                for row in db.execute(
                    f"SELECT rowid, chunk_text FROM {retrieval_index.FTS_TABLE} ORDER BY rowid"
                )
            ]
            stage_count = db.execute(
                "SELECT COUNT(*) FROM chunk_rebuild_staging"
            ).fetchone()[0]
        self.assertEqual(after, before)
        self.assertEqual(after_fts, before_fts)
        self.assertEqual(stage_count, 0)
        self.assertEqual(retrieval_index.get_status(kb.database)["status"], "ready")


if __name__ == "__main__":
    unittest.main()
