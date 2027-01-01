"""Offline tests for the read-only local Ollama acceptance probe."""

from __future__ import annotations

import importlib.util
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PROBE_PATH = Path(__file__).resolve().parent.parent / "tools" / "acer-acceptance" / "ollama_probe.py"
spec = importlib.util.spec_from_file_location("lanternkb_ollama_probe", PROBE_PATH)
if spec is None or spec.loader is None:
    raise RuntimeError(f"Could not load probe from {PROBE_PATH}")
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


class _Server(ThreadingHTTPServer):
    def __init__(self, address, handler):
        self.requests = []
        self.responses = {}
        super().__init__(address, handler)


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.requests.append((self.command, self.path))
        status, payload = self.server.responses.get(self.path, (404, {"error": "missing"}))
        raw = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *_args):
        pass


class OllamaProbeTests(unittest.TestCase):
    def setUp(self):
        self.server = _Server(("127.0.0.1", 0), _Handler)
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.server.responses = {
            "/api/version": (200, {"version": "0.40.25"}),
            "/api/tags": (200, {"models": [{"name": "bonsai-2:2b-q2_0"}, {"name": "nomic-embed-text:latest"}]}),
        }
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def test_reports_version_and_model_catalogue_using_only_get(self):
        report = probe.run_probe(self.base_url, timeout=3)
        self.assertTrue(report["probe_ok"])
        self.assertEqual(report["version"]["version"], "0.40.25")
        self.assertEqual(report["models"]["model_count"], 2)
        self.assertEqual(report["models"]["model_names"], ["bonsai-2:2b-q2_0", "nomic-embed-text:latest"])
        self.assertEqual(self.server.requests, [("GET", "/api/version"), ("GET", "/api/tags")])

    def test_missing_model_catalogue_is_reported_as_failure(self):
        self.server.responses["/api/tags"] = (200, {"unexpected": []})
        report = probe.run_probe(self.base_url, timeout=3)
        self.assertFalse(report["probe_ok"])
        self.assertFalse(report["models"]["ok"])
        self.assertIsNone(report["models"]["model_count"])

    def test_http_failure_is_reported_without_response_body(self):
        self.server.responses["/api/version"] = (500, {"error": "private server detail"})
        report = probe.run_probe(self.base_url, timeout=3)
        self.assertFalse(report["probe_ok"])
        self.assertEqual(report["version"]["status_code"], 500)
        self.assertNotIn("private server detail", json.dumps(report))

    def test_rejects_credentials_and_invalid_timeout(self):
        with self.assertRaises(ValueError):
            probe.run_probe("http://user:password@127.0.0.1:11434")
        with self.assertRaises(ValueError):
            probe.run_probe(self.base_url, timeout=0)


if __name__ == "__main__":
    unittest.main()
