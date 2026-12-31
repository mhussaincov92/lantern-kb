"""Tests for LanternKB's editable runtime configuration."""

import json
import multiprocessing
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import lantern_kb as kb


def _hold_database_lock_in_child(database_path, acquired, release):
    lock = kb.DatabaseProcessLock(Path(database_path))
    try:
        lock.acquire()
        acquired.set()
        release.wait(timeout=15)
    finally:
        lock.release()


class RuntimeConfigurationTests(unittest.TestCase):
    def test_loopback_host_detection_is_conservative(self):
        for host in ("127.0.0.1", "::1", "localhost", "[::1]"):
            with self.subTest(host=host):
                self.assertTrue(kb._is_loopback_host(host))
        for host in ("0.0.0.0", "::", "192.168.1.20", "lantern-pc"):
            with self.subTest(host=host):
                self.assertFalse(kb._is_loopback_host(host))

    def test_fresh_install_uses_lan_host_default_but_local_override_is_preserved(self):
        self.assertEqual(kb.DEFAULT_CONFIG["server"]["host"], "0.0.0.0")
        merged = kb._merge_config_defaults({"server": {"host": "127.0.0.1"}})
        self.assertEqual(merged["server"]["host"], "127.0.0.1")

    def test_disable_thinking_defaults_on_and_accepts_json_and_environment_overrides(self):
        merged = kb._merge_config_defaults({"upstream": {}})
        self.assertIs(merged["upstream"]["disable_thinking"], True)

        with patch.dict(
            kb.CONFIG, {"upstream": {"disable_thinking": False}}, clear=True
        ), patch.dict(os.environ, {}, clear=True):
            self.assertIs(
                kb._boolean_setting(
                    "upstream", "disable_thinking", "LANTERN_KB_DISABLE_THINKING", True
                ),
                False,
            )

        with patch.dict(
            kb.CONFIG, {"upstream": {"disable_thinking": True}}, clear=True
        ), patch.dict(
            os.environ, {"LANTERN_KB_DISABLE_THINKING": "false"}, clear=True
        ):
            self.assertIs(
                kb._boolean_setting(
                    "upstream", "disable_thinking", "LANTERN_KB_DISABLE_THINKING", True
                ),
                False,
            )

    def test_open_network_and_opted_in_ocr_emit_startup_warnings(self):
        with patch.object(kb, "SERVER_HOST", "0.0.0.0"), patch.object(
            kb, "PROXY_API_KEY", ""
        ), patch.object(kb, "PDF_OCR_ENABLED", True), patch.object(
            kb, "IMAGE_OCR_ENABLED", False
        ):
            with self.assertLogs("lantern-kb", level="WARNING") as captured:
                kb._log_startup_safety_warnings()

        messages = " ".join(captured.output)
        self.assertIn("SECURITY WARNING", messages)
        self.assertIn("without client authentication", messages)
        self.assertIn("EXPERIMENTAL OCR IS ENABLED for PDF", messages)
        self.assertIn("Verify extracted details", messages)

    def test_standalone_image_ocr_opt_in_emits_experimental_startup_warning(self):
        with patch.object(kb, "SERVER_HOST", "127.0.0.1"), patch.object(
            kb, "PROXY_API_KEY", ""
        ), patch.object(kb, "PDF_OCR_ENABLED", False), patch.object(
            kb, "IMAGE_OCR_ENABLED", True
        ):
            with self.assertLogs("lantern-kb", level="WARNING") as captured:
                kb._log_startup_safety_warnings()

        messages = " ".join(captured.output)
        self.assertIn("EXPERIMENTAL OCR IS ENABLED for standalone-image", messages)
        self.assertIn("Verify extracted details", messages)
        self.assertNotIn("EXPERIMENTAL OCR IS ENABLED for PDF", messages)

    def test_authenticated_non_loopback_listener_warns_that_http_is_unencrypted(self):
        with patch.object(kb, "SERVER_HOST", "192.168.1.20"), patch.object(
            kb, "PROXY_API_KEY", "configured-test-key"
        ), patch.object(kb, "PDF_OCR_ENABLED", False), patch.object(
            kb, "IMAGE_OCR_ENABLED", False
        ):
            with self.assertLogs("lantern-kb", level="WARNING") as captured:
                kb._log_startup_safety_warnings()

        messages = " ".join(captured.output)
        self.assertIn("Client authentication is enabled", messages)
        self.assertIn("does not encrypt Bearer tokens", messages)
        self.assertNotIn("without client authentication", messages)

    def test_chat_request_requires_a_model_if_no_default_is_configured(self):
        with patch.object(kb, "DEFAULT_MODEL", ""):
            self.assertEqual(kb._resolve_chat_model("  gemma:4  "), "gemma:4")
            with self.assertRaises(kb.HTTPException) as caught:
                kb._resolve_chat_model(None)

        self.assertEqual(caught.exception.status_code, 400)
        self.assertIn("upstream.default_model", caught.exception.detail)

    def test_chat_request_uses_optional_configured_default_model(self):
        with patch.object(kb, "DEFAULT_MODEL", "gemma:4"):
            self.assertEqual(kb._resolve_chat_model(None), "gemma:4")
            self.assertEqual(kb._resolve_chat_model("other:latest"), "other:latest")

    def test_image_ocr_is_disabled_by_default_and_migrates_without_other_settings(self):
        with patch.dict(kb.CONFIG, {"ingestion": {}}, clear=True), patch.dict(
            os.environ, {}, clear=True
        ):
            settings = kb._image_ocr_settings()

        self.assertFalse(settings["enabled"])
        self.assertEqual(settings["adapter_id"], "rapidocr")
        self.assertEqual(settings["language"], "en")
        self.assertEqual(settings["max_image_pixels"], 12_000_000)
        self.assertEqual(settings["max_frames"], 10)

        merged = kb._merge_config_defaults({"ingestion": {}})
        self.assertFalse(merged["ingestion"]["image_ocr"]["enabled"])

    def test_image_ocr_configuration_accepts_explicit_offline_opt_in(self):
        with patch.dict(kb.CONFIG, {"ingestion": {"image_ocr": {
            "enabled": True,
            "adapter": "rapidocr",
            "language": "en",
            "max_image_pixels": 8_000_000,
            "max_frames": 4,
        }}}, clear=True), patch.dict(os.environ, {}, clear=True):
            settings = kb._image_ocr_settings()

        self.assertTrue(settings["enabled"])
        self.assertEqual(settings["max_image_pixels"], 8_000_000)
        self.assertEqual(settings["max_frames"], 4)

    def test_image_ocr_environment_overrides_are_validated(self):
        environment = {
            "LANTERN_KB_IMAGE_OCR_ENABLED": "true",
            "LANTERN_KB_IMAGE_OCR_ADAPTER": "rapidocr",
            "LANTERN_KB_IMAGE_OCR_LANGUAGE": "en",
            "LANTERN_KB_IMAGE_OCR_MAX_IMAGE_PIXELS": "9000000",
            "LANTERN_KB_IMAGE_OCR_MAX_FRAMES": "3",
        }
        with patch.dict(kb.CONFIG, {"ingestion": {}}, clear=True), patch.dict(
            os.environ, environment, clear=True
        ):
            settings = kb._image_ocr_settings()

        self.assertTrue(settings["enabled"])
        self.assertEqual(settings["max_image_pixels"], 9_000_000)
        self.assertEqual(settings["max_frames"], 3)

    def test_invalid_image_ocr_adapter_and_limits_fail_closed(self):
        invalid_settings = (
            {"enabled": True, "adapter": "cloud"},
            {"enabled": True, "adapter": "rapidocr", "max_image_pixels": 999_999},
            {"enabled": True, "adapter": "rapidocr", "max_frames": 21},
            {"enabled": True, "adapter": "rapidocr", "language": ""},
        )
        for invalid in invalid_settings:
            with self.subTest(invalid=invalid):
                with patch.dict(kb.CONFIG, {"ingestion": {"image_ocr": invalid}}, clear=True), patch.dict(
                    os.environ, {}, clear=True
                ):
                    with self.assertRaises(RuntimeError):
                        kb._image_ocr_settings()

    def test_csv_header_mode_defaults_to_no_guess_and_supports_explicit_opt_in(self):
        merged = kb._merge_config_defaults({"ingestion": {}})
        self.assertEqual(merged["ingestion"]["csv_header_mode"], "none")

        configured = kb._merge_config_defaults(
            {"ingestion": {"csv_header_mode": "first_row"}}
        )
        self.assertEqual(configured["ingestion"]["csv_header_mode"], "first_row")

        with patch.dict(os.environ, {"LANTERN_KB_CSV_HEADER_MODE": "first_row"}):
            raw = kb._setting(
                "ingestion", "csv_header_mode", "LANTERN_KB_CSV_HEADER_MODE", "none", str
            )
        self.assertEqual(kb._validated_csv_header_mode(raw), "first_row")

    def test_invalid_csv_header_mode_is_rejected_without_guessing(self):
        for invalid in ("guess", "auto", "", None):
            with self.subTest(invalid=invalid):
                with self.assertRaisesRegex(RuntimeError, "csv_header_mode"):
                    kb._validated_csv_header_mode(invalid)

    def test_config_filename_variant_is_selected_only_when_one_valid_candidate_exists(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            variant = root / "lantern-kb.json"
            variant.write_text(
                json.dumps({"paths": {"document_directories": ["docs"]}}),
                encoding="utf-8",
            )
            self.assertEqual(
                kb._find_config_filename_variant(root / "lantern_kb.json"),
                variant,
            )
            self.assertIsNone(
                kb._find_config_filename_variant(
                    root / "lantern_kb.json", explicit_override=True
                )
            )

    def test_multiple_config_filename_variants_are_never_selected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            first = root / "lantern-kb.json"
            second = root / "lanternkb.json"
            first.write_text("{}", encoding="utf-8")
            second.write_text("{}", encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "Several possible"):
                kb._find_config_filename_variant(root / "lantern_kb.json")
            self.assertFalse((root / "lantern_kb.json").exists())
            self.assertTrue(first.is_file())
            self.assertTrue(second.is_file())

    def test_invalid_config_filename_variant_is_not_accepted_or_replaced(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            variant = root / "lantern-kb.json"
            original = b'{"paths": [not valid json'
            variant.write_bytes(original)
            with self.assertRaisesRegex(RuntimeError, "is invalid"):
                kb._find_config_filename_variant(root / "lantern_kb.json")
            self.assertEqual(variant.read_bytes(), original)
            self.assertFalse((root / "lantern_kb.json").exists())

    def test_ensure_config_migrates_unique_filename_variant_without_deleting_it(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            canonical = root / "lantern_kb.json"
            variant = root / "lantern-kb.json"
            original = b'{"paths":{"document_directories":["docs",],},}\n'
            variant.write_bytes(original)
            prior_source = kb._CONFIG_SOURCE_FILE
            prior_variant = kb._CONFIG_SOURCE_VARIANT
            try:
                with patch.object(kb, "CONFIG_FILE", canonical), patch.object(
                    kb, "_CONFIG_SOURCE_FILE", variant
                ), patch.object(kb, "_CONFIG_SOURCE_VARIANT", variant):
                    kb.ensure_config_file()
                self.assertTrue(canonical.is_file())
                self.assertTrue(variant.is_file())
                self.assertEqual(variant.read_bytes(), original)
                backups = list(root.glob("lantern-kb.json.pre-migration-*.bak"))
                self.assertEqual(len(backups), 1)
                self.assertEqual(backups[0].read_bytes(), original)
                migrated = json.loads(canonical.read_text(encoding="utf-8"))
                self.assertEqual(migrated["paths"]["document_directories"], ["docs"])
            finally:
                kb._CONFIG_SOURCE_FILE = prior_source
                kb._CONFIG_SOURCE_VARIANT = prior_variant

    def test_both_document_directory_settings_warn_and_new_list_wins(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            settings = {
                "paths": {
                    "document_directories": ["new-sources"],
                    "documents_directory": "legacy-source",
                }
            }
            with patch.dict(os.environ, {}, clear=True), patch.object(
                kb, "_LEGACY_DIRECTORY_CONFLICT_WARNING_EMITTED", False
            ), self.assertLogs("lantern_kb", level="WARNING") as captured:
                roots = kb._configured_document_directories(base, settings)
            self.assertEqual(roots, ((base / "new-sources").resolve(),))
            self.assertTrue(any("document_directories is authoritative" in line for line in captured.output))

    def test_partial_nested_auto_scan_preserves_legacy_values(self):
        existing = {
            "ingestion": {
                "auto_scan": {"scan_on_startup": False},
                "auto_scan_enabled": False,
                "scan_interval_seconds": 7200,
            }
        }
        merged = kb._merge_config_defaults(existing)
        self.assertEqual(
            merged["ingestion"]["auto_scan"],
            {"enabled": False, "interval_seconds": 7200, "scan_on_startup": False},
        )

    def test_config_migration_report_categorises_keys_without_values(self):
        existing = {
            "paths": {"documents_directory": "C:/PrivateResearch"},
            "ingestion": {
                "auto_scan_enabled": False,
                "scan_interval_seconds": 7200,
            },
            "upstream": {"embedding_model": "private-model-name"},
            "custom_extension": {"private_value": "not-for-health"},
        }
        merged = kb._merge_config_defaults(existing)
        report = kb._build_config_migration_report(existing, merged)
        self.assertIn("upstream.embedding_model", report["retained"])
        self.assertIn("paths.document_directories", report["migrated"])
        self.assertIn("ingestion.auto_scan.enabled", report["migrated"])
        self.assertIn("ingestion.auto_scan.interval_seconds", report["migrated"])
        self.assertIn("ingestion.auto_scan.scan_on_startup", report["defaulted"])
        self.assertIn("server.port", report["defaulted"])
        self.assertEqual(report["unknown_extension_keys_preserved"], 1)
        self.assertEqual(report["unresolved"], [])
        report_text = repr(report)
        self.assertNotIn("C:/PrivateResearch", report_text)
        self.assertNotIn("private-model-name", report_text)
        self.assertNotIn("not-for-health", report_text)

    def test_config_migration_report_marks_unresolved_conflicts(self):
        existing = {
            "paths": {
                "document_directories": ["docs"],
                "documents_directory": "legacy-docs",
                "document_directoriez": ["typo"],
            },
            "ingestion": {
                "auto_scan": {"enabled": True},
                "auto_scan_enabled": False,
            },
        }
        merged = kb._merge_config_defaults(existing)
        report = kb._build_config_migration_report(existing, merged)
        self.assertIn("paths.documents_directory", report["unresolved"])
        self.assertIn("ingestion.auto_scan_enabled", report["unresolved"])
        self.assertIn("configuration.key_warnings", report["unresolved"])

    def test_scan_interval_accepts_wide_seconds_range_and_rejects_invalid_values(self):
        for value in (1, 300, 86_400, 2_147_483_647):
            with self.subTest(value=value):
                self.assertEqual(kb._validated_scan_interval_seconds(value), value)
        for value in (True, 0, -1, 1.5, 2_147_483_648):
            with self.subTest(value=value):
                with self.assertRaisesRegex(RuntimeError, "ingestion.auto_scan.interval_seconds"):
                    kb._validated_scan_interval_seconds(value)

    def test_nested_auto_scan_configuration_and_legacy_fallback(self):
        nested = {
            "ingestion": {
                "auto_scan": {
                    "enabled": False,
                    "interval_seconds": 60,
                    "scan_on_startup": False,
                }
            }
        }
        self.assertEqual(kb._auto_scan_settings(nested), (False, 60, False))

        legacy = {
            "ingestion": {
                "auto_scan_enabled": False,
                "scan_interval_seconds": 3600,
            }
        }
        self.assertEqual(kb._auto_scan_settings(legacy), (False, 3600, True))

    def test_config_upgrade_migrates_legacy_scan_values_before_nested_defaults(self):
        old_config = {
            "ingestion": {
                "auto_scan_enabled": False,
                "scan_interval_seconds": 7200,
            },
            "paths": {"documents_directory": "D:/Research"},
        }
        migrated = kb._merge_config_defaults(old_config)
        self.assertEqual(
            migrated["ingestion"]["auto_scan"],
            {"enabled": False, "interval_seconds": 7200, "scan_on_startup": True},
        )
        self.assertEqual(migrated["paths"]["document_directories"], ["D:/Research"])

    def test_nested_auto_scan_rejects_fractional_intervals_and_non_boolean_flags(self):
        invalid_configs = (
            {"ingestion": {"auto_scan": {"interval_seconds": 1.5}}},
            {"ingestion": {"auto_scan": {"interval_seconds": True}}},
            {"ingestion": {"auto_scan": {"enabled": "perhaps"}}},
            {"ingestion": {"auto_scan": {"scan_on_startup": 1}}},
        )
        for config in invalid_configs:
            with self.subTest(config=config):
                with self.assertRaises(RuntimeError):
                    kb._auto_scan_settings(config)

    def test_file_stability_window_is_bounded(self):
        self.assertEqual(kb._validated_stability_check_seconds(0), 0.0)
        self.assertEqual(kb._validated_stability_check_seconds(0.5), 0.5)
        self.assertEqual(kb._validated_stability_check_seconds(30), 30.0)
        for value in (True, -0.1, 30.1, float("inf")):
            with self.subTest(value=value):
                with self.assertRaisesRegex(RuntimeError, "ingestion.file_stability_check_seconds"):
                    kb._validated_stability_check_seconds(value)

    def test_maintenance_thresholds_are_bounded(self):
        self.assertEqual(kb._validated_compaction_thresholds(128, 0.2), (128, 0.2))
        for values in ((True, 0.2), (15, 0.2), (1_048_577, 0.2), (128, 0.01), (128, 1.0)):
            with self.subTest(values=values):
                with self.assertRaises(RuntimeError):
                    kb._validated_compaction_thresholds(*values)

    def test_config_parser_repairs_paired_smart_quotes_and_preserves_curly_text(self):
        supplied = """{
            “paths”: {
                “document_directories”: [“docs”]
            },
            “logging”: {
                “level”: “info”
            },
            “upstream”: {
                “default_model”: “gemma:4”,
                “ollama_url”: “http://localhost:11434”
            },
            "custom_title": "Preserve curly punctuation: “hello”"
        }"""
        parsed, corrections = kb._parse_config_bytes(supplied.encode("utf-8"))
        self.assertEqual(parsed["paths"]["document_directories"], ["docs"])
        self.assertEqual(parsed["logging"]["level"], "INFO")
        self.assertEqual(parsed["upstream"]["default_model"], "gemma:4")
        self.assertEqual(
            parsed["custom_title"],
            "Preserve curly punctuation: “hello”",
        )
        self.assertTrue(any("smart-quote delimiter" in item for item in corrections))
        self.assertTrue(any("logging.level" in item for item in corrections))

    def test_unmatched_smart_quote_is_not_repaired(self):
        supplied = '{"paths": {“document_directories": ["docs"]}}'
        with self.assertRaisesRegex(RuntimeError, "unmatched opening smart quote"):
            kb._parse_config_bytes(supplied.encode("utf-8"))

    def test_explicit_config_aliases_normalize_and_conflicts_are_rejected(self):
        supplied = {
            "paths": {"document_dirctories": ["docs", "D:/Research"]},
            "ingestion": {
                "auto_scan": {
                    "intervel_seconds": 60,
                    "startup_scan": False,
                }
            },
        }
        normalized, corrections = kb._normalise_known_config_keys(supplied)
        self.assertEqual(
            normalized["paths"]["document_directories"],
            ["docs", "D:/Research"],
        )
        self.assertEqual(
            normalized["ingestion"]["auto_scan"],
            {"interval_seconds": 60, "scan_on_startup": False},
        )
        self.assertEqual(len(corrections), 3)

        collision = {
            "paths": {
                "document_directories": ["docs"],
                "document_folders": ["other"],
            }
        }
        with self.assertRaisesRegex(RuntimeError, "both map to 'document_directories'"):
            kb._normalise_known_config_keys(collision)

    def test_config_parser_repairs_comments_and_trailing_commas_only_outside_strings(self):
        supplied = """{
            // configuration comment
            "paths": {
                "document_directories": ["docs",],
            },
            "upstream": {
                "ollama_url": "http://example.test/path//kept",
            },
            /* block comment */
        }"""
        parsed, actions = kb._parse_config_bytes(supplied.encode("utf-8"))
        self.assertEqual(parsed["paths"]["document_directories"], ["docs"])
        self.assertEqual(parsed["upstream"]["ollama_url"], "http://example.test/path//kept")
        self.assertTrue(any("// comment" in action for action in actions))
        self.assertTrue(any("trailing comma" in action for action in actions))

    def test_config_parser_normalizes_case_only_known_keys_and_preserves_unknown_values(self):
        supplied = {
            "Paths": {"Document_Directories": ["docs"], "CustomOption": {"Keep": "exact"}},
            "Ingestion": {
                "Auto_Scan": {
                    "Enabled": True,
                    "Interval_Seconds": 60,
                    "Scan_On_Startup": False,
                }
            },
        }
        normalized, actions = kb._normalise_known_config_keys(supplied)
        self.assertEqual(normalized["paths"]["document_directories"], ["docs"])
        self.assertEqual(
            normalized["ingestion"]["auto_scan"],
            {"enabled": True, "interval_seconds": 60, "scan_on_startup": False},
        )
        self.assertEqual(normalized["paths"]["CustomOption"], {"Keep": "exact"})
        self.assertGreaterEqual(len(actions), 5)

    def test_config_key_normalization_rejects_ambiguous_case_collisions(self):
        supplied = {"server": {"port": 8080, "Port": 9090}}
        with self.assertRaisesRegex(RuntimeError, "both map to 'port'"):
            kb._normalise_known_config_keys(supplied)

    def test_config_syntax_recovery_backs_up_exact_original_before_atomic_rewrite(self):
        with tempfile.TemporaryDirectory() as temporary:
            config_path = Path(temporary) / "lantern_kb.json"
            original = (
                b'{\n // retained only in the backup\n'
                b' "Paths": {"Document_Directories": ["docs",],},\n'
                b' "Ingestion": {"Auto_Scan": {"Interval_Seconds": 60,},},\n'
                b'}\n'
            )
            config_path.write_bytes(original)
            with patch.object(kb, "CONFIG_FILE", config_path):
                kb.ensure_config_file()
            backups = list(Path(temporary).glob("lantern_kb.json.pre-migration-*.bak"))
            self.assertEqual(len(backups), 1)
            self.assertEqual(backups[0].read_bytes(), original)
            repaired = json.loads(config_path.read_text(encoding="utf-8"))
            self.assertEqual(repaired["paths"]["document_directories"], ["docs"])
            self.assertEqual(repaired["ingestion"]["auto_scan"]["interval_seconds"], 60)
            self.assertEqual(
                repaired["ingestion"]["auto_scan"]["enabled"],
                True,
            )

    def test_ambiguous_or_unrecognised_json_syntax_is_left_untouched(self):
        with tempfile.TemporaryDirectory() as temporary:
            config_path = Path(temporary) / "lantern_kb.json"
            original = b'{"paths": [ this is not safely repairable'
            config_path.write_bytes(original)
            with patch.object(kb, "CONFIG_FILE", config_path):
                with self.assertRaises(RuntimeError):
                    kb.ensure_config_file()
            self.assertEqual(config_path.read_bytes(), original)
            self.assertEqual(
                list(Path(temporary).glob("lantern_kb.json.pre-migration-*.bak")),
                [],
            )

    def test_boolean_environment_values_are_parsed_explicitly(self):
        with patch.dict(os.environ, {"TEST_AUTO": "false"}, clear=True):
            self.assertFalse(kb._boolean_setting("ingestion", "auto_scan_enabled", "TEST_AUTO", True))
        with patch.dict(os.environ, {"TEST_AUTO": "yes"}, clear=True):
            self.assertTrue(kb._boolean_setting("ingestion", "auto_scan_enabled", "TEST_AUTO", False))
        with patch.dict(os.environ, {"TEST_AUTO": "maybe"}, clear=True):
            with self.assertRaisesRegex(RuntimeError, "must be a boolean"):
                kb._boolean_setting("ingestion", "auto_scan_enabled", "TEST_AUTO", True)

    def test_configuration_key_diagnostics_suggest_typos_and_case_without_mutating(self):
        supplied = {
            "ingestion": {"scann_interval_seconds": 60, "Auto_Scan_Enabled": False},
            "paths": {"documents_directory": "docs", "customer_extension": "keep"},
        }
        original = json.loads(json.dumps(supplied))
        warnings = kb._configuration_key_warnings(supplied)
        self.assertTrue(any("scann_interval_seconds" in item and "scan_interval_seconds" in item for item in warnings))
        self.assertTrue(any("Auto_Scan_Enabled" in item and "auto_scan_enabled" in item for item in warnings))
        nested_warnings = kb._configuration_key_warnings({
            "ingestion": {"auto_scan": {"intervel_seconds": 60}}
        })
        self.assertTrue(any("intervel_seconds" in item and "interval_seconds" in item for item in nested_warnings))
        self.assertEqual(supplied, original)

    def test_numeric_settings_reject_boolean_json_values(self):
        with patch.dict(kb.CONFIG, {"server": {"port": True}}, clear=True), patch.dict(
            os.environ, {}, clear=True
        ):
            with self.assertRaisesRegex(RuntimeError, "server.port"):
                kb._setting("server", "port", "TEST_PORT", 8080, int)

    def test_cache_memory_limit_accepts_only_the_supported_integer_range(self):
        for value in (64, 512, 4096):
            with self.subTest(value=value):
                self.assertEqual(kb._validated_cache_memory_limit_mb(value), value)

        for value in (True, 1.5, 63, 4097):
            with self.subTest(value=value):
                with self.assertRaisesRegex(RuntimeError, "retrieval.max_cache_mb"):
                    kb._validated_cache_memory_limit_mb(value)

    def test_chunk_settings_are_bounded_and_step_cannot_skip_text(self):
        self.assertEqual(kb._validated_chunk_settings(850, 700), (850, 700))
        invalid_settings = ((0, 700), (8193, 700), (850, 0), (850, 851))
        for chunk_size, chunk_step in invalid_settings:
            with self.subTest(chunk_size=chunk_size, chunk_step=chunk_step):
                with self.assertRaisesRegex(RuntimeError, "retrieval.chunk_"):
                    kb._validated_chunk_settings(chunk_size, chunk_step)

    def test_extracted_text_limit_accepts_only_the_supported_integer_range(self):
        for value in (1024 * 1024, 64 * 1024 * 1024, 256 * 1024 * 1024):
            with self.subTest(value=value):
                self.assertEqual(kb._validated_extracted_text_size(value), value)

        for value in (True, 1.5, 1024 * 1024 - 1, 256 * 1024 * 1024 + 1):
            with self.subTest(value=value):
                with self.assertRaisesRegex(RuntimeError, "ingestion.max_extracted_text_bytes"):
                    kb._validated_extracted_text_size(value)

    def test_document_file_limit_accepts_only_the_supported_integer_range(self):
        for value in (1024 * 1024, 64 * 1024 * 1024, 256 * 1024 * 1024):
            with self.subTest(value=value):
                self.assertEqual(kb._validated_document_size(value), value)

        for value in (True, 1.5, 1024 * 1024 - 1, 256 * 1024 * 1024 + 1):
            with self.subTest(value=value):
                with self.assertRaisesRegex(RuntimeError, "ingestion.max_file_bytes"):
                    kb._validated_document_size(value)

    def test_chat_concurrency_accepts_only_the_supported_integer_range(self):
        for value in (1, 2, 16):
            with self.subTest(value=value):
                self.assertEqual(kb._validated_chat_concurrency(value), value)

        for value in (True, 0, 1.5, 17):
            with self.subTest(value=value):
                with self.assertRaisesRegex(RuntimeError, "server.max_concurrent_chats"):
                    kb._validated_chat_concurrency(value)

    def test_chat_request_limit_accepts_only_the_supported_integer_range(self):
        for value in (1024 * 1024, 32 * 1024 * 1024, 256 * 1024 * 1024):
            with self.subTest(value=value):
                self.assertEqual(kb._validated_chat_request_limit(value), value)

        for value in (True, 1.5, 1024 * 1024 - 1, 256 * 1024 * 1024 + 1):
            with self.subTest(value=value):
                with self.assertRaisesRegex(RuntimeError, "server.max_chat_request_bytes"):
                    kb._validated_chat_request_limit(value)

    def test_float_settings_reject_non_finite_values(self):
        for value in ("nan", "inf", "-inf"):
            with self.subTest(value=value):
                with patch.dict(
                    kb.CONFIG, {"timeouts": {"connect_seconds": value}}, clear=True
                ), patch.dict(os.environ, {}, clear=True):
                    with self.assertRaisesRegex(RuntimeError, "timeouts.connect_seconds"):
                        kb._setting(
                            "timeouts", "connect_seconds", "TEST_TIMEOUT", 10, float
                        )

    def test_string_settings_reject_non_string_json_values(self):
        with patch.dict(kb.CONFIG, {"upstream": {"embedding_model": None}}, clear=True), patch.dict(
            os.environ, {}, clear=True
        ):
            with self.assertRaisesRegex(RuntimeError, "upstream.embedding_model"):
                kb._setting("upstream", "embedding_model", "TEST_MODEL", "nomic-embed-text", str)

    def test_validated_http_url_accepts_http_and_https(self):
        self.assertEqual(
            kb._validated_http_url(" http://127.0.0.1:11434/ ", "test.url"),
            "http://127.0.0.1:11434",
        )
        self.assertEqual(
            kb._validated_http_url(
                "https://models.example.test/v1/models", "test.url"
            ),
            "https://models.example.test/v1/models",
        )

    def test_optional_upstream_url_accepts_empty_value(self):
        self.assertEqual(
            kb._validated_http_url("  ", "test.optional_url", allow_empty=True),
            "",
        )

    def test_invalid_upstream_urls_are_rejected(self):
        invalid_urls = (
            "ftp://models.example.test/v1/models",
            "http:///missing-host",
            "http://user:password@models.example.test/v1/models",
            "http://models.example.test/v1/models#fragment",
            "http://models.example.test:99999/v1/models",
        )
        for value in invalid_urls:
            with self.subTest(value=value):
                with self.assertRaisesRegex(RuntimeError, "test.url"):
                    kb._validated_http_url(value, "test.url")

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

    def test_multiple_document_directories_resolve_and_deduplicate(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary) / "application"
            external = Path(temporary) / "external-documents"
            with patch.dict(
                kb.CONFIG,
                {
                    "paths": {
                        "document_directories": [
                            "local-documents",
                            str(external),
                            "local-documents",
                        ]
                    }
                },
                clear=True,
            ), patch.dict(os.environ, {}, clear=True):
                result = kb._configured_document_directories(base)

            self.assertEqual(
                result,
                ((base / "local-documents").resolve(), external.resolve()),
            )

    def test_runtime_scan_config_reload_picks_up_folder_and_interval_changes(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            first = root / "first-source"
            second = root / "second-source"
            config_path = root / "lantern_kb.json"
            config_path.write_text(
                json.dumps({
                    "paths": {"document_directories": [str(first), str(second)]},
                    "ingestion": {
                        "auto_scan": {
                            "enabled": False,
                            "interval_seconds": 60,
                            "scan_on_startup": False,
                        }
                    },
                }),
                encoding="utf-8",
            )

            original = {
                "config": kb.CONFIG,
                "roots": kb.DOCS_DIRS,
                "docs_dir": kb.DOCS_DIR,
                "default_docs": kb._DEFAULT_DOCS_DIR,
                "enabled": kb.AUTO_SCAN_ENABLED,
                "interval": kb.AUTO_SCAN_INTERVAL_SECONDS,
                "startup": kb.AUTO_SCAN_ON_STARTUP,
                "signature": kb._SCAN_CONFIG_SIGNATURE,
            }
            try:
                with patch.object(kb, "CONFIG_FILE", config_path), patch.object(
                    kb, "_CONFIG_SOURCE_FILE", config_path
                ), patch.dict(
                    os.environ, {}, clear=True
                ), patch.object(kb, "_SCAN_CONFIG_SIGNATURE", None):
                    changed, schedule_reset = kb._reload_runtime_scan_config()
                    self.assertTrue(changed)
                    self.assertTrue(schedule_reset)
                    self.assertEqual(kb.DOCS_DIRS, (first.resolve(), second.resolve()))
                    self.assertFalse(kb.AUTO_SCAN_ENABLED)
                    self.assertEqual(kb.AUTO_SCAN_INTERVAL_SECONDS, 60)
                    self.assertFalse(kb.AUTO_SCAN_ON_STARTUP)
            finally:
                kb.CONFIG = original["config"]
                kb.DOCS_DIRS = original["roots"]
                kb.DOCS_DIR = original["docs_dir"]
                kb._DEFAULT_DOCS_DIR = original["default_docs"]
                kb.AUTO_SCAN_ENABLED = original["enabled"]
                kb.AUTO_SCAN_INTERVAL_SECONDS = original["interval"]
                kb.AUTO_SCAN_ON_STARTUP = original["startup"]
                kb._SCAN_CONFIG_SIGNATURE = original["signature"]

    def test_invalid_runtime_scan_config_keeps_last_known_good_settings(self):
        with tempfile.TemporaryDirectory() as temporary:
            config_path = Path(temporary) / "lantern_kb.json"
            config_path.write_text("{not valid json", encoding="utf-8")
            original = {
                "config": kb.CONFIG,
                "roots": kb.DOCS_DIRS,
                "docs_dir": kb.DOCS_DIR,
                "default_docs": kb._DEFAULT_DOCS_DIR,
                "enabled": kb.AUTO_SCAN_ENABLED,
                "interval": kb.AUTO_SCAN_INTERVAL_SECONDS,
                "startup": kb.AUTO_SCAN_ON_STARTUP,
                "signature": kb._SCAN_CONFIG_SIGNATURE,
            }
            try:
                with patch.object(kb, "CONFIG_FILE", config_path), patch.object(
                    kb, "_CONFIG_SOURCE_FILE", config_path
                ), patch.object(kb, "_SCAN_CONFIG_SIGNATURE", None):
                    changed, schedule_reset = kb._reload_runtime_scan_config()
                    self.assertFalse(changed)
                    self.assertFalse(schedule_reset)
                    self.assertEqual(kb.DOCS_DIRS, original["roots"])
                    self.assertEqual(kb.AUTO_SCAN_INTERVAL_SECONDS, original["interval"])
            finally:
                kb.CONFIG = original["config"]
                kb.DOCS_DIRS = original["roots"]
                kb.DOCS_DIR = original["docs_dir"]
                kb._DEFAULT_DOCS_DIR = original["default_docs"]
                kb.AUTO_SCAN_ENABLED = original["enabled"]
                kb.AUTO_SCAN_INTERVAL_SECONDS = original["interval"]
                kb.AUTO_SCAN_ON_STARTUP = original["startup"]
                kb._SCAN_CONFIG_SIGNATURE = original["signature"]

    def test_legacy_documents_directory_remains_supported(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            with patch.dict(
                kb.CONFIG,
                {"paths": {"documents_directory": "legacy-documents"}},
                clear=True,
            ), patch.dict(os.environ, {}, clear=True):
                result = kb._configured_document_directories(base)
            self.assertEqual(result, ((base / "legacy-documents").resolve(),))

    def test_empty_or_invalid_document_directory_lists_are_rejected(self):
        invalid_values = ([], ["docs", ""], ["docs", None], 123)
        for invalid in invalid_values:
            with self.subTest(invalid=invalid):
                with patch.dict(
                    kb.CONFIG,
                    {"paths": {"document_directories": invalid}},
                    clear=True,
                ), patch.dict(os.environ, {}, clear=True):
                    with self.assertRaisesRegex(RuntimeError, "document_directories"):
                        kb._configured_document_directories(Path("/tmp"))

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

    def test_repository_sample_config_uses_public_safe_defaults(self):
        sample_path = Path(kb.APP_DIR) / "lantern_kb.json"
        sample = json.loads(sample_path.read_text(encoding="utf-8"))

        self.assertEqual(sample["server"]["host"], "127.0.0.1")
        self.assertFalse(sample["server"]["asset_api_enabled"])
        self.assertEqual(sample["upstream"]["default_model"], "")
        self.assertFalse(sample["ingestion"]["pdf_ocr"]["enabled"])
        self.assertFalse(sample["ingestion"]["image_ocr"]["enabled"])

    def test_first_run_creates_default_config(self):
        with tempfile.TemporaryDirectory() as temporary:
            config_path = Path(temporary) / "lantern_kb.json"
            with patch.object(kb, "CONFIG_FILE", config_path):
                kb.ensure_config_file()
            self.assertTrue(config_path.is_file())
            created = json.loads(config_path.read_text(encoding="utf-8"))
            self.assertEqual(created["paths"]["document_directories"], ["docs"])
            self.assertEqual(created["server"]["host"], "127.0.0.1")
            self.assertEqual(created["server"]["port"], 8080)
            self.assertEqual(created["upstream"]["default_model"], "")
            self.assertFalse(created["ingestion"]["pdf_ocr"]["enabled"])
            self.assertFalse(created["ingestion"]["image_ocr"]["enabled"])
            self.assertEqual(created["server"]["max_chat_request_bytes"], 32 * 1024 * 1024)
            self.assertEqual(created["server"]["max_concurrent_chats"], 2)
            self.assertEqual(created["ingestion"]["max_file_bytes"], 64 * 1024 * 1024)
            self.assertEqual(created["ingestion"]["max_extracted_text_bytes"], 64 * 1024 * 1024)
            self.assertEqual(created["retrieval"]["max_cache_mb"], 512)
            self.assertEqual(
                created["ingestion"]["auto_scan"],
                {"enabled": True, "interval_seconds": 300, "scan_on_startup": True},
            )
            self.assertEqual(created["ingestion"]["file_stability_check_seconds"], 0.5)
            self.assertTrue(created["maintenance"]["enabled"])
            self.assertEqual(created["maintenance"]["interval_seconds"], 86400)
            self.assertEqual(created["maintenance"]["compact_min_free_mb"], 128)


    def test_concurrent_first_run_creates_one_complete_config_without_overwrite(self):
        with tempfile.TemporaryDirectory() as temporary:
            config_path = Path(temporary) / "lantern_kb.json"
            barrier = threading.Barrier(8)
            errors = []

            def create_config():
                try:
                    barrier.wait(timeout=5)
                    kb.ensure_config_file()
                except Exception as exc:
                    errors.append(exc)

            with patch.object(kb, "CONFIG_FILE", config_path):
                workers = [
                    threading.Thread(target=create_config, daemon=True)
                    for _ in range(8)
                ]
                for worker in workers:
                    worker.start()
                for worker in workers:
                    worker.join(timeout=10)

            self.assertFalse(
                any(worker.is_alive() for worker in workers),
                "concurrent config creators did not finish",
            )
            self.assertEqual(errors, [])
            created = json.loads(config_path.read_text(encoding="utf-8"))
            self.assertEqual(created["server"]["port"], 8080)
            self.assertEqual(
                list(Path(temporary).glob("lantern_kb.json.*.tmp")),
                [],
                "temporary config files should be cleaned up",
            )

    def test_database_process_lock_rejects_second_process_and_releases_after_exit(self):
        with tempfile.TemporaryDirectory() as temporary:
            database_path = Path(temporary) / "knowledge.sqlite3"
            context = multiprocessing.get_context("spawn")
            acquired = context.Event()
            release = context.Event()
            process = context.Process(
                target=_hold_database_lock_in_child,
                args=(str(database_path), acquired, release),
            )
            process.start()
            try:
                self.assertTrue(
                    acquired.wait(timeout=10),
                    f"child process did not acquire lock (exit code {process.exitcode})",
                )
                second_lock = kb.DatabaseProcessLock(database_path)
                try:
                    with self.assertRaisesRegex(RuntimeError, "already in use"):
                        second_lock.acquire()
                finally:
                    second_lock.release()
            finally:
                release.set()
                process.join(timeout=10)
                if process.is_alive():
                    process.terminate()
                    process.join(timeout=5)

            self.assertEqual(process.exitcode, 0)
            # The marker file remains, but the operating system releases the
            # actual lock when its owning process exits.
            after_exit = kb.DatabaseProcessLock(database_path)
            after_exit.acquire()
            after_exit.release()

    def test_existing_config_is_migrated_without_overwriting_user_settings(self):
        with tempfile.TemporaryDirectory() as temporary:
            config_path = Path(temporary) / "lantern_kb.json"
            original = '{"paths": {"documents_directory": "C:/Docs", "database_file": "custom.sqlite3"}, "server": {"port": 9090}}'
            config_path.write_text(original, encoding="utf-8")
            with patch.object(kb, "CONFIG_FILE", config_path):
                kb.ensure_config_file()
                migrated = json.loads(config_path.read_text(encoding="utf-8"))
                backups = list(Path(temporary).glob("lantern_kb.json.pre-migration-*.bak"))
                kb.ensure_config_file()

            self.assertEqual(migrated["paths"]["documents_directory"], "C:/Docs")
            self.assertEqual(migrated["paths"]["document_directories"], ["C:/Docs"])
            self.assertEqual(migrated["paths"]["database_file"], "custom.sqlite3")
            self.assertEqual(migrated["server"]["port"], 9090)
            self.assertEqual(
                migrated["ingestion"]["auto_scan"],
                {"enabled": True, "interval_seconds": 300, "scan_on_startup": True},
            )
            self.assertTrue(migrated["maintenance"]["enabled"])
            self.assertEqual(len(backups), 1)
            self.assertEqual(backups[0].read_text(encoding="utf-8"), original)
            # A second startup sees a complete config and makes no extra backup.
            self.assertEqual(len(list(Path(temporary).glob("lantern_kb.json.pre-migration-*.bak"))), 1)

    def test_config_migration_preserves_custom_multi_folder_list_and_unknown_values(self):
        with tempfile.TemporaryDirectory() as temporary:
            config_path = Path(temporary) / "lantern_kb.json"
            original = {
                "paths": {"document_directories": ["docs", "D:/Research"]},
                "custom_extension": {"keep": "exactly"},
            }
            config_path.write_text(json.dumps(original), encoding="utf-8")
            with patch.object(kb, "CONFIG_FILE", config_path):
                kb.ensure_config_file()
            migrated = json.loads(config_path.read_text(encoding="utf-8"))
            self.assertEqual(migrated["paths"]["document_directories"], ["docs", "D:/Research"])
            self.assertEqual(migrated["custom_extension"], {"keep": "exactly"})

    def test_absolute_document_path_is_not_rebased(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary) / "application"
            absolute = Path(temporary) / "external-documents"
            with patch.dict(
                kb.CONFIG,
                {"paths": {"documents_directory": str(absolute)}},
                clear=True,
            ), patch.dict(os.environ, {}, clear=True):
                result = kb._configured_path(
                    "documents_directory", "DOCS_DIR", "docs", base
                )
            self.assertEqual(result, absolute)

    def test_environment_variables_are_expanded_in_document_path(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary) / "application"
            root = Path(temporary) / "user-documents"
            with patch.dict(
                kb.CONFIG,
                {"paths": {"documents_directory": "$LANTERN_TEST_DOCS"}},
                clear=True,
            ), patch.dict(
                os.environ, {"LANTERN_TEST_DOCS": str(root)}, clear=True
            ):
                result = kb._configured_path(
                    "documents_directory", "DOCS_DIR", "docs", base
                )
            self.assertEqual(result, root)

    def test_document_and_database_paths_are_independent(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary) / "application"
            documents = Path(temporary) / "source-documents"
            database = Path(temporary) / "persistent-data" / "lantern.sqlite3"
            with patch.dict(
                kb.CONFIG,
                {
                    "paths": {
                        "documents_directory": str(documents),
                        "database_file": str(database),
                    }
                },
                clear=True,
            ), patch.dict(os.environ, {}, clear=True):
                documents_result = kb._configured_path(
                    "documents_directory", "DOCS_DIR", "docs", base
                )
                database_result = kb._configured_path(
                    "database_file", "KB_DATABASE", "lantern_knowledge.sqlite3", base
                )
            self.assertEqual(documents_result, documents)
            self.assertEqual(database_result, database)
            self.assertNotEqual(documents_result, database_result)


    def test_relative_database_path_resolves_from_application_directory(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary) / "application"
            with patch.dict(
                kb.CONFIG,
                {"paths": {"database_file": "persistent-data/lantern.sqlite3"}},
                clear=True,
            ), patch.dict(os.environ, {}, clear=True):
                result = kb._configured_path(
                    "database_file", "KB_DATABASE", "lantern_knowledge.sqlite3", base
                )
            self.assertEqual(
                result, base / "persistent-data" / "lantern.sqlite3"
            )

    def test_environment_database_path_overrides_json(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary) / "application"
            override = Path(temporary) / "external-data" / "knowledge.sqlite3"
            with patch.dict(
                kb.CONFIG,
                {"paths": {"database_file": "configured.sqlite3"}},
                clear=True,
            ), patch.dict(
                os.environ, {"KB_DATABASE": str(override)}, clear=True
            ):
                result = kb._configured_path(
                    "database_file", "KB_DATABASE", "lantern_knowledge.sqlite3", base
                )
            self.assertEqual(result, override)

    def test_empty_database_path_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            with patch.dict(
                kb.CONFIG,
                {"paths": {"database_file": "  "}},
                clear=True,
            ), patch.dict(os.environ, {}, clear=True):
                with self.assertRaisesRegex(RuntimeError, "non-empty filesystem path"):
                    kb._configured_path(
                        "database_file",
                        "KB_DATABASE",
                        "lantern_knowledge.sqlite3",
                        Path(temporary),
                    )

    def test_environment_variables_are_expanded_in_database_path(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary) / "application"
            root = Path(temporary) / "persistent-data"
            with patch.dict(
                kb.CONFIG,
                {"paths": {"database_file": "$LANTERN_TEST_DATABASE/knowledge.sqlite3"}},
                clear=True,
            ), patch.dict(
                os.environ, {"LANTERN_TEST_DATABASE": str(root)}, clear=True
            ):
                result = kb._configured_path(
                    "database_file",
                    "KB_DATABASE",
                    "lantern_knowledge.sqlite3",
                    base,
                )
            self.assertEqual(result, root / "knowledge.sqlite3")



if __name__ == "__main__":
    unittest.main()
