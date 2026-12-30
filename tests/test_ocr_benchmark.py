import json
import sqlite3
import unittest
from pathlib import Path

from package_ocr_benchmark import (
    _chunk_pages,
    _table_page_segments,
    extract_page_text,
    levenshtein_distance,
    normalise_whitespace,
    parse_ground_truth,
    parse_ground_truth_text,
    score_text,
)


class BenchmarkScoringTests(unittest.TestCase):
    def test_levenshtein_distance(self):
        self.assertEqual(levenshtein_distance("kitten", "sitting"), 3)
        self.assertEqual(levenshtein_distance("", "abc"), 3)
        self.assertEqual(levenshtein_distance("same", "same"), 0)

    def test_normalisation_preserves_identifier_punctuation(self):
        self.assertEqual(normalise_whitespace(" VP-1O\n  Gate 4 "), "vp-1o gate 4")
        result = score_text("VP-1O", "VP-10")
        self.assertEqual(result["char_errors"], 1)
        self.assertAlmostEqual(result["cer"], 0.2)

    def test_word_error_rate_uses_tokens(self):
        result = score_text("Gate 4 not Gate 9", "Gate 4 not Gate 8")
        self.assertEqual(result["word_errors"], 1)
        self.assertAlmostEqual(result["wer"], 0.2)

    def test_page_spans_slice_canonical_text(self):
        text = "FIRST PAGESECOND PAGE"
        pages = extract_page_text(text, [
            {"page_number": 1, "start_offset": 0, "end_offset": 10},
            {"page_number": 2, "start_offset": 10, "end_offset": len(text)},
        ])
        self.assertEqual(pages, {1: "FIRST PAGE", 2: "SECOND PAGE"})

    def test_ground_truth_page_sections(self):
        source = (
            "Preamble\n==========\nPAGE 01 - native\n==========\n"
            "first page text\n==========\nPAGE 02 - scan\n==========\n"
            "second page text"
        )
        self.assertEqual(parse_ground_truth_text(source), {
            1: "first page text", 2: "second page text"
        })

    def test_page_text_reconstructs_native_table_rows_by_original_page(self):
        from structured_extraction import TableBlock, serialize_table_for_chunking

        table = TableBlock(
            rows=(("A-01", "17"), ("B-02", "22")),
            headers=("ASSET", "COUNT"),
            header_rows=(("ASSET", "COUNT"),),
            header_source="PDF detected header",
            caption="Equipment register",
            location="PDF pages 2–3, continued table",
            page_number=2,
            source_pages=(2, 3),
            row_page_numbers=(2, 3),
        )
        canonical, _prefix, _row_spans, _suffix = serialize_table_for_chunking(table, 1)
        payload = {
            "type": "table",
            "rows": [list(row) for row in table.rows],
            "headers": list(table.headers),
            "header_rows": [list(row) for row in table.header_rows],
            "header_source": table.header_source,
            "caption": table.caption,
            "page_number": table.page_number,
            "source_pages": list(table.source_pages),
            "row_page_numbers": list(table.row_page_numbers),
            "location": table.location,
            "section_path": list(table.section_path),
            "merged_cells": [],
            "alignments": [],
            "layout_bbox": None,
            "layout_page_size": None,
        }
        blocks = [{
            "block_index": 0,
            "block_type": "table",
            "page_number": 2,
            "start_offset": 0,
            "end_offset": len(canonical),
            "block_json": payload,
        }]
        pages = extract_page_text(canonical, [], blocks)
        self.assertIn("ASSET COUNT", pages[2])
        self.assertIn("A-01 17", pages[2])
        self.assertIn("B-02 22", pages[3])
        self.assertNotIn("Row 1", pages[2])
        segments = _table_page_segments(
            table, 100, 100 + len(canonical), number=1
        )
        self.assertEqual(
            [segment[2] for segment in segments],
            [2, 2, 3, 3],
        )

        canonical_twelve, _prefix, row_spans_twelve, _suffix = (
            serialize_table_for_chunking(table, 12)
        )
        segments_twelve = _table_page_segments(
            table, 100, 100 + len(canonical_twelve), number=12
        )
        self.assertEqual(
            segments_twelve[1][:2],
            (100 + row_spans_twelve[0][0], 100 + row_spans_twelve[0][1]),
        )

    def test_chunk_page_attribution_unions_page_spans_and_ocr_blocks(self):
        with sqlite3.connect(":memory:") as db:
            db.row_factory = sqlite3.Row
            db.execute(
                """
                CREATE TABLE source_blocks (
                    source_path TEXT NOT NULL,
                    block_index INTEGER NOT NULL,
                    block_type TEXT NOT NULL,
                    page_number INTEGER,
                    start_offset INTEGER NOT NULL,
                    end_offset INTEGER NOT NULL,
                    block_json TEXT NOT NULL
                )
                """
            )
            db.execute(
                """
                INSERT INTO source_blocks (
                    source_path, block_index, block_type, page_number,
                    start_offset, end_offset, block_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "source.pdf", 0, "text", 2, 10, 20,
                    json.dumps({"kind": "ocr", "text": "Scanned text"}),
                ),
            )
            pages = _chunk_pages(
                db,
                "source.pdf",
                0,
                20,
                [{"page_number": 1, "start_offset": 0, "end_offset": 12}],
            )
        self.assertEqual(pages, [1, 2])

    def test_page_span_text_is_supplemented_with_page_numbered_ocr_blocks(self):
        full_text = "Native page one"
        blocks = [{
            "block_type": "text",
            "page_number": 2,
            "block_json": {"kind": "ocr", "text": "Scanned page two"},
        }]
        pages = extract_page_text(full_text, [{
            "page_number": 1,
            "start_offset": 0,
            "end_offset": len(full_text),
        }], blocks)
        self.assertEqual(pages, {
            1: "Native page one",
            2: "Scanned page two",
        })

    def test_committed_v2_evaluator_fixtures_are_complete(self):
        fixture_dir = Path(__file__).parent / "fixtures" / "ocr-v2"
        ground_truth = parse_ground_truth(fixture_dir / "GROUND_TRUTH.txt")
        answer_key = json.loads(
            (fixture_dir / "ANSWER_KEY.json").read_text(encoding="utf-8")
        )
        self.assertEqual(sorted(ground_truth), list(range(1, 33)))
        self.assertEqual(answer_key["page_count"], 32)
        self.assertEqual(len(answer_key["pages"]), 32)
        self.assertEqual(len(answer_key["retrieval_tests"]), 32)


if __name__ == "__main__":
    unittest.main()
