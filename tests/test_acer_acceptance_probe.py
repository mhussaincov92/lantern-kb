"""Offline unit tests for tools/acer-acceptance/lantern_kb_probe.py."""

from __future__ import annotations

import importlib.util
import io
import json
import os
import threading
import time
import unittest
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

PROBE_PATH = (
    Path(__file__).resolve().parent.parent
    / "tools"
    / "acer-acceptance"
    / "lantern_kb_probe.py"
)


def _load_probe_module():
    spec = importlib.util.spec_from_file_location("lantern_kb_probe", PROBE_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load probe module from {PROBE_PATH}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


probe = _load_probe_module()


class _RecordingServer(ThreadingHTTPServer):
    def __init__(self, server_address, handler_class):
        self.requests: list[tuple[str, str, str | None]] = []
        self.config: dict = {}
        super().__init__(server_address, handler_class)


class _MockLanternHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _record(self) -> str | None:
        auth = self.headers.get("Authorization")
        self.server.requests.append((self.command, self.path, auth))
        return auth

    def _send_bytes(self, status: int, body: bytes, content_type: str = "application/json"):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
            self.wfile.flush()
        except OSError:
            pass

    def _handle_any(self):
        auth = self._record()
        cfg = self.server.config

        delay = cfg.get("delay_seconds", 0.0)
        if delay:
            time.sleep(delay)

        required_auth = cfg.get("required_auth")
        if required_auth is not None and auth != required_auth:
            self._send_bytes(
                401,
                json.dumps({"detail": "Invalid or missing Bearer API key."}).encode("utf-8"),
            )
            return

        if self.command != "GET":
            self._send_bytes(405, json.dumps({"detail": "GET only"}).encode("utf-8"))
            return

        redirect_target = cfg.get("redirect_to")
        if redirect_target:
            status = cfg.get("redirect_status", 302)
            body = json.dumps({"detail": "Redirect"}).encode("utf-8")
            self.send_response(status)
            self.send_header("Location", f"{redirect_target}{self.path}")
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
                self.wfile.flush()
            except OSError:
                pass
            return

        if self.path == "/health":
            if "health_raw" in cfg:
                self._send_bytes(cfg.get("health_status", 200), cfg["health_raw"])
                return
            payload = cfg.get("health_payload", {})
            self._send_bytes(
                cfg.get("health_status", 200),
                json.dumps(payload).encode("utf-8"),
            )
            return

        if self.path == "/v1/models":
            if "models_raw" in cfg:
                self._send_bytes(cfg.get("models_status", 200), cfg["models_raw"])
                return
            payload = cfg.get("models_payload", {"object": "list", "data": []})
            self._send_bytes(
                cfg.get("models_status", 200),
                json.dumps(payload).encode("utf-8"),
            )
            return

        if self.path == "/api/tags":
            if "ollama_tags_raw" in cfg:
                self._send_bytes(
                    cfg.get("ollama_tags_status", 200),
                    cfg["ollama_tags_raw"],
                )
                return
            payload = cfg.get("ollama_tags_payload", {"models": []})
            self._send_bytes(
                cfg.get("ollama_tags_status", 200),
                json.dumps(payload).encode("utf-8"),
            )
            return

        self._send_bytes(404, json.dumps({"detail": "Not found"}).encode("utf-8"))

    def do_GET(self):
        self._handle_any()

    def do_POST(self):
        self._handle_any()

    def log_message(self, _format, *_args):
        pass


class AcerAcceptanceProbeTests(unittest.TestCase):
    def setUp(self):
        self.server = _RecordingServer(("127.0.0.1", 0), _MockLanternHandler)
        self.port = int(self.server.server_address[1])
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def test_successful_probe_returns_allowlisted_health_models_and_timings(self):
        self.server.config = {
            "health_payload": {
                "status": "ok",
                "readiness": "ready",
                "documents": 42,
                "chunks": 1200,
                "database": r"C:\Users\private\lantern_knowledge.sqlite3",
                "cache_ready": True,
                "cache_generation": 3,
                "cache_model": "nomic-embed-text",
                "configured_embed_model": "nomic-embed-text",
                "cache_dimension": 768,
                "cached_rows": 1200,
                "cache_matrix_bytes": 3686400,
                "cache_estimated_bytes": 3993600,
                "cache_memory_limit_bytes": 536870912,
                "cache_build_min_free_ram_bytes": 268435456,
                "max_concurrent_chats": 2,
                "skipped_corrupt_rows": 0,
                "cache_dirty": False,
                "cache_built_at": "2026-12-25T12:00:00+00:00",
                "auto_scan_enabled": True,
                "auto_scan_interval_seconds": 300,
                "auto_scan_scan_on_startup": True,
                "configured_source_directories": 2,
                "available_source_directories": 1,
                "unavailable_source_directories": 1,
                "last_scan_status": "complete",
                "last_scan_trigger": "scheduled",
                "scan_in_progress": False,
                "process_memory_available": True,
                "process_memory_source": "windows-process-counters",
                "process_rss_bytes": 100000000,
                "process_peak_rss_bytes": 120000000,
                "process_private_bytes": 90000000,
                "process_private_bytes_kind": "private_commit",
                "system_memory_available": True,
                "system_memory_source": "windows-global-memory-status",
                "system_ram_total_bytes": 16000000000,
                "system_ram_available_bytes": 8000000000,
                "system_ram_used_percent": 50.0,
                "cache_error": r"raw secret path C:\secret\file.txt",
                "unexpected_secret_field": "must-not-appear",
            },
            "models_payload": {
                "object": "list",
                "data": [
                    {"id": "gemma-4:latest", "object": "model", "cached": True, "loaded": True},
                    {"id": "qwen3:8b", "object": "model", "cached": True, "loaded": True},
                ],
                "extra_secret": "must-not-appear",
            },
        }

        report = probe.run_probe(base_url=self.base_url, timeout=5.0)
        rendered = json.dumps(report)

        self.assertTrue(report["probe_ok"])
        self.assertTrue(report["service_ready"])
        self.assertEqual(report["schema_version"], "1.0")
        self.assertEqual(report["target_base_url"], self.base_url)
        self.assertFalse(report["auth_configured"])
        self.assertIn("timestamp_utc", report)

        health = report["health"]
        self.assertTrue(health["ok"])
        self.assertEqual(health["status_code"], 200)
        self.assertIsInstance(health["elapsed_ms"], (int, float))
        self.assertGreaterEqual(health["elapsed_ms"], 0.0)
        fields = health["fields"]
        self.assertEqual(fields["status"], "ok")
        self.assertEqual(fields["readiness"], "ready")
        self.assertEqual(fields["documents"], 42)
        self.assertEqual(fields["chunks"], 1200)
        self.assertEqual(fields["database"], "lantern_knowledge.sqlite3")
        self.assertEqual(fields["cache_dimension"], 768)
        self.assertEqual(fields["cached_rows"], 1200)
        self.assertEqual(fields["auto_scan_interval_seconds"], 300)
        self.assertEqual(fields["configured_source_directories"], 2)
        self.assertEqual(fields["unavailable_source_directories"], 1)
        self.assertFalse(fields["scan_in_progress"])
        self.assertEqual(fields["process_rss_bytes"], 100000000)
        self.assertEqual(fields["system_ram_used_percent"], 50.0)
        self.assertTrue(fields["cache_error_present"])

        self.assertNotIn("unexpected_secret_field", rendered)
        self.assertNotIn("must-not-appear", rendered)
        self.assertNotIn(r"C:\Users\private", rendered)
        self.assertNotIn(r"C:\secret\file.txt", rendered)

        models = report["models"]
        self.assertTrue(models["ok"])
        self.assertEqual(models["model_count"], 2)
        self.assertEqual(models["model_ids"], ["gemma-4:latest", "qwen3:8b"])
        self.assertTrue(models["consistent_model_ids"])
        self.assertEqual(len(models["calls"]), 2)
        for index, call in enumerate(models["calls"], start=1):
            self.assertEqual(call["call"], index)
            self.assertTrue(call["ok"])
            self.assertEqual(call["status_code"], 200)
            self.assertIsInstance(call["elapsed_ms"], (int, float))
            self.assertGreaterEqual(call["elapsed_ms"], 0.0)

        # Strictly GET-only and exact expected endpoints (never /reindex).
        methods = [method for method, _path, _auth in self.server.requests]
        paths = [path for _method, path, _auth in self.server.requests]
        self.assertEqual(methods, ["GET", "GET", "GET"])
        self.assertEqual(paths, ["/health", "/v1/models", "/v1/models"])

    def test_auth_header_is_sent_from_env_and_never_exposed_in_report(self):
        secret = "super-secret-probe-token-12345"
        self.server.config = {
            "required_auth": f"Bearer {secret}",
            "health_payload": {"status": "ok", "readiness": "ready"},
            "models_payload": {"object": "list", "data": [{"id": "model-a"}]},
        }

        buf = io.StringIO()
        with patch.dict(os.environ, {"TEST_PROBE_KEY": secret}, clear=False), redirect_stdout(buf):
            exit_code = probe.main(
                [
                    "--base-url",
                    self.base_url,
                    "--timeout",
                    "5",
                    "--api-key-env",
                    "TEST_PROBE_KEY",
                ]
            )

        self.assertEqual(exit_code, 0)
        output = buf.getvalue()
        self.assertNotIn(secret, output)
        parsed = json.loads(output)
        self.assertTrue(parsed["auth_configured"])
        self.assertTrue(parsed["probe_ok"])
        self.assertTrue(parsed["service_ready"])
        self.assertEqual(
            [auth for _m, _p, auth in self.server.requests],
            [f"Bearer {secret}"] * 3,
        )

    def test_missing_auth_token_reports_auth_error_without_leaking_values(self):
        self.server.config = {"required_auth": "Bearer expected-secret"}

        report = probe.run_probe(base_url=self.base_url, timeout=5.0, api_key="wrong-token")

        self.assertFalse(report["probe_ok"])
        self.assertIsNone(report["service_ready"])
        self.assertEqual(report["health"]["status_code"], 401)
        self.assertEqual(report["health"]["error_type"], "auth_error")
        self.assertNotIn("wrong-token", json.dumps(report))
        self.assertNotIn("expected-secret", json.dumps(report))
        self.assertEqual(report["models"]["calls"][0]["error_type"], "auth_error")
        self.assertEqual(report["models"]["calls"][1]["error_type"], "auth_error")

    def test_http_errors_and_invalid_json_are_reported_cleanly(self):
        self.server.config = {
            "health_status": 503,
            "health_raw": b"internal server error with sensitive details",
            "models_status": 200,
            "models_raw": b"{not valid json",
        }

        report = probe.run_probe(base_url=self.base_url, timeout=5.0)
        rendered = json.dumps(report)

        self.assertFalse(report["probe_ok"])
        self.assertIsNone(report["service_ready"])
        self.assertFalse(report["health"]["ok"])
        self.assertEqual(report["health"]["status_code"], 503)
        self.assertEqual(report["health"]["error_type"], "http_error")
        self.assertNotIn("sensitive details", rendered)

        self.assertFalse(report["models"]["ok"])
        self.assertIsNone(report["models"]["model_count"])
        for call in report["models"]["calls"]:
            self.assertEqual(call["status_code"], 200)
            self.assertEqual(call["error_type"], "invalid_json")

    def test_timeout_is_reported_cleanly(self):
        self.server.config = {"delay_seconds": 0.4}

        report = probe.run_probe(base_url=self.base_url, timeout=0.1)

        self.assertFalse(report["probe_ok"])
        self.assertIsNone(report["service_ready"])
        self.assertEqual(report["health"]["error_type"], "timeout")
        self.assertEqual(report["models"]["calls"][0]["error_type"], "timeout")
        self.assertEqual(report["models"]["calls"][1]["error_type"], "timeout")

    def test_redirect_is_blocked_and_never_forwards_bearer_token(self):
        secret = "redirect-secret-token-98765"
        target_server = _RecordingServer(("127.0.0.1", 0), _MockLanternHandler)
        target_port = int(target_server.server_address[1])
        target_url = f"http://127.0.0.1:{target_port}"
        target_thread = threading.Thread(target=target_server.serve_forever, daemon=True)
        target_thread.start()
        try:
            self.server.config = {
                "redirect_status": 307,
                "redirect_to": target_url,
            }
            report = probe.run_probe(
                base_url=self.base_url,
                timeout=5.0,
                api_key=secret,
            )
            rendered = json.dumps(report)

            self.assertFalse(report["probe_ok"])
            self.assertIsNone(report["service_ready"])
            self.assertFalse(report["health"]["ok"])
            self.assertEqual(report["health"]["status_code"], 307)
            self.assertEqual(report["health"]["error_type"], "redirect_blocked")
            for call in report["models"]["calls"]:
                self.assertFalse(call["ok"])
                self.assertEqual(call["status_code"], 307)
                self.assertEqual(call["error_type"], "redirect_blocked")

            # Redirect target must never be contacted or receive credentials.
            self.assertEqual(target_server.requests, [])
            self.assertNotIn(secret, rendered)
            self.assertNotIn(target_url, rendered)
            # Only GET requests were made to the first server.
            self.assertEqual(
                [method for method, _path, _auth in self.server.requests],
                ["GET", "GET", "GET"],
            )
        finally:
            target_server.shutdown()
            target_server.server_close()
            target_thread.join(timeout=5)

    def test_ollama_embedding_model_installed_accepts_latest_tag(self):
        self.server.config = {
            "health_payload": {
                "status": "ok",
                "readiness": "ready",
                "embedding_adapter": "ollama_legacy",
                "configured_embed_model": "nomic-embed-text",
            },
            "models_payload": {"object": "list", "data": [{"id": "qwen3.5:4b"}]},
            "ollama_tags_payload": {
                "models": [{"name": "nomic-embed-text:latest", "model": "nomic-embed-text:latest"}]
            },
        }

        report = probe.run_probe(
            base_url=self.base_url,
            ollama_url=self.base_url,
            timeout=5.0,
        )

        self.assertTrue(report["probe_ok"])
        self.assertTrue(report["service_ready"])
        self.assertEqual(report["embedding_model"]["status"], "installed")
        self.assertTrue(report["embedding_model"]["installed"])
        self.assertIsNone(report["embedding_model"]["install_command"])
        self.assertEqual(
            [path for _method, path, _auth in self.server.requests],
            ["/health", "/v1/models", "/v1/models", "/api/tags"],
        )
        self.assertIsNone(self.server.requests[-1][2])

    def test_missing_ollama_embedding_model_reports_user_install_command(self):
        self.server.config = {
            "health_payload": {
                "status": "ok",
                "readiness": "ready",
                "embedding_adapter": "ollama_legacy",
                "configured_embed_model": "nomic-embed-text",
            },
            "models_payload": {"object": "list", "data": [{"id": "qwen3.5:4b"}]},
            "ollama_tags_payload": {
                "models": [{"name": "qwen3.5:4b", "model": "qwen3.5:4b"}]
            },
        }

        report = probe.run_probe(
            base_url=self.base_url,
            ollama_url=self.base_url,
            timeout=5.0,
        )

        self.assertFalse(report["probe_ok"])
        self.assertFalse(report["service_ready"])
        self.assertEqual(report["embedding_model"]["status"], "missing")
        self.assertFalse(report["embedding_model"]["installed"])
        self.assertEqual(
            report["embedding_model"]["install_command"],
            "ollama pull nomic-embed-text",
        )
        self.assertEqual(
            report["embedding_model"]["ollama_list_command"],
            "ollama list",
        )

    def test_non_ollama_embedding_adapter_skips_local_model_check(self):
        self.server.config = {
            "health_payload": {
                "status": "ok",
                "readiness": "ready",
                "embedding_adapter": "openai_compatible",
                "configured_embed_model": "text-embedding-3-small",
            },
            "models_payload": {"object": "list", "data": [{"id": "chat-model"}]},
        }

        report = probe.run_probe(base_url=self.base_url, timeout=5.0)

        self.assertTrue(report["probe_ok"])
        self.assertTrue(report["service_ready"])
        self.assertEqual(report["embedding_model"]["status"], "not_applicable")
        self.assertFalse(report["embedding_model"]["checked"])
        self.assertEqual(
            [path for _method, path, _auth in self.server.requests],
            ["/health", "/v1/models", "/v1/models"],
        )


    def test_degraded_service_reports_probe_ok_and_not_ready(self):
        self.server.config = {
            "health_payload": {
                "status": "ok",
                "readiness": "degraded",
                "cache_ready": False,
                "cache_dirty": True,
                "documents": 10,
                "chunks": 100,
            },
            "models_payload": {"object": "list", "data": [{"id": "model-a"}]},
        }

        buf = io.StringIO()
        with redirect_stdout(buf):
            exit_code = probe.main(["--base-url", self.base_url, "--timeout", "5"])

        report = json.loads(buf.getvalue())
        self.assertEqual(exit_code, 0)
        self.assertTrue(report["probe_ok"])
        self.assertIs(report["service_ready"], False)
        self.assertEqual(report["health"]["fields"]["readiness"], "degraded")
        self.assertIs(report["health"]["fields"]["cache_ready"], False)
        self.assertIs(report["health"]["fields"]["cache_dirty"], True)

    def test_missing_or_invalid_readiness_reports_unknown(self):
        for payload in (
            {"status": "ok"},
            {"status": "ok", "readiness": "unexpected-state"},
        ):
            with self.subTest(payload=payload):
                self.server.config = {
                    "health_payload": payload,
                    "models_payload": {"object": "list", "data": [{"id": "model-a"}]},
                }
                report = probe.run_probe(base_url=self.base_url, timeout=5.0)
                self.assertTrue(report["probe_ok"])
                self.assertIsNone(report["service_ready"])

    def test_failed_http_request_returns_nonzero_exit_code(self):
        self.server.config = {"health_status": 500, "health_raw": b'{"detail":"error"}'}

        buf = io.StringIO()
        with redirect_stdout(buf):
            exit_code = probe.main(["--base-url", self.base_url, "--timeout", "5"])

        report = json.loads(buf.getvalue())
        self.assertEqual(exit_code, 1)
        self.assertFalse(report["probe_ok"])
        self.assertIsNone(report["service_ready"])

    def test_rejects_invalid_base_url_and_timeout(self):
        with self.assertRaises(ValueError):
            probe.run_probe(base_url="http://user:pass@127.0.0.1:8080")
        with self.assertRaises(ValueError):
            probe.run_probe(base_url="ftp://127.0.0.1:8080")
        with self.assertRaises(ValueError):
            probe.run_probe(base_url="http://127.0.0.1:8080?token=abc")
        with self.assertRaises(ValueError):
            probe.run_probe(base_url=self.base_url, timeout=0)


if __name__ == "__main__":
    unittest.main()
