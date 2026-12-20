"""Tests for LanternKB's editable runtime configuration."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import lantern_kb as kb


class RuntimeConfigurationTests(unittest.TestCase):
    def test_relative_document_path_resolves_from_application_directory(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            with patch.dict(
                kb.CONFIG,
                {"paths": {"documents_directory": "My Documents"}},
                clear=True,
            ), patch.dict(os.environ, {}, clear=True):
                result = kb._configured_path(
                    "documents_directory", "DOCS_DIR", "docs", base
                )
            self.assertEqual(result, base / "My Documents")

    def test_environment_document_path_overrides_json(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            override = base / "external-documents"
            with patch.dict(
                kb.CONFIG,
                {"paths": {"documents_directory": "configured-documents"}},
                clear=True,
            ), patch.dict(os.environ, {"DOCS_DIR": str(override)}, clear=True):
                result = kb._configured_path(
                    "documents_directory", "DOCS_DIR", "docs", base
                )
            self.assertEqual(result, override)

    def test_empty_document_path_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            with patch.dict(
                kb.CONFIG,
                {"paths": {"documents_directory": "  "}},
                clear=True,
            ), patch.dict(os.environ, {}, clear=True):
                with self.assertRaisesRegex(RuntimeError, "non-empty filesystem path"):
                    kb._configured_path(
                        "documents_directory", "DOCS_DIR", "docs", Path(temporary)
                    )

    def test_first_run_creates_default_config(self):
        with tempfile.TemporaryDirectory() as temporary:
            config_path = Path(temporary) / "lantern_kb.json"
            with patch.object(kb, "CONFIG_FILE", config_path):
                kb.ensure_config_file()
            self.assertTrue(config_path.is_file())
            created = json.loads(config_path.read_text(encoding="utf-8"))
            self.assertEqual(
                created["paths"]["documents_directory"],
                "docs",
            )
            self.assertEqual(created["server"]["port"], 8080)

    def test_existing_config_is_never_overwritten(self):
        with tempfile.TemporaryDirectory() as temporary:
            config_path = Path(temporary) / "lantern_kb.json"
            original = '{"paths": {"documents_directory": "C:/Docs"}}'
            config_path.write_text(original, encoding="utf-8")
            with patch.object(kb, "CONFIG_FILE", config_path):
                kb.ensure_config_file()
            self.assertEqual(config_path.read_text(encoding="utf-8"), original)


if __name__ == "__main__":
    unittest.main()
