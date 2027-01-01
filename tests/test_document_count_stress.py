from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
TOOLS_DIR = REPOSITORY_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import document_count_stress


class DocumentCountStressValidationTests(unittest.TestCase):
    def valid_arguments(self):
        return {
            "documents": 20_000,
            "text_kib_per_document": 8,
            "duplicate_sources": 1_000,
            "batch_size": 1_000,
            "max_source_mib": 384,
            "max_database_mib": 2_048,
            "minimum_free_gib": 4,
        }

    def test_default_count_and_format_matrix_are_explicit(self):
        args = self.valid_arguments()
        document_count_stress.validate_parameters(**args)
        self.assertEqual(document_count_stress.MAX_DOCUMENTS, 20_000)
        self.assertEqual(
            document_count_stress.FORMAT_EXTENSIONS,
            ("txt", "md", "html", "csv", "json", "docx", "pdf", "epub"),
        )

    def test_rejects_document_count_above_hard_limit(self):
        args = self.valid_arguments()
        args["documents"] = 20_001
        with self.assertRaises(ValueError):
            document_count_stress.validate_parameters(**args)

    def test_rejects_batch_sizes_that_are_too_large(self):
        args = self.valid_arguments()
        args["batch_size"] = 2_001
        with self.assertRaises(ValueError):
            document_count_stress.validate_parameters(**args)

    def test_rejects_resource_limits_outside_safe_bounds(self):
        args = self.valid_arguments()
        args["max_source_mib"] = 2_048
        with self.assertRaises(ValueError):
            document_count_stress.validate_parameters(**args)

    def test_rejects_text_sizes_above_the_per_document_limit(self):
        args = self.valid_arguments()
        args["text_kib_per_document"] = 65
        with self.assertRaises(ValueError):
            document_count_stress.validate_parameters(**args)

    def test_rejects_duplicate_counts_above_the_workload_size(self):
        args = self.valid_arguments()
        args["duplicate_sources"] = 20_001
        with self.assertRaises(ValueError):
            document_count_stress.validate_parameters(**args)


if __name__ == "__main__":
    unittest.main()
