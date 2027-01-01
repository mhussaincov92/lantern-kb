"""Read-only local Ollama diagnostic for LanternKB host acceptance.

Uses only the Python standard library. Calls GET /api/version and GET
/api/tags; it never loads, pulls, deletes, or runs a model and never sends a
prompt. This verifies that the local Ollama service and model catalogue are
reachable, not that chat or embeddings work end-to-end.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Any

DEFAULT_BASE_URL = "http://127.0.0.1:11434"
DEFAULT_TIMEOUT_SECONDS = 10.0
MAX_RESPONSE_BYTES = 1024 * 1024


def _base_url(value: str) -> str:
    value = value.strip()
    try:
        parsed = urllib.parse.urlsplit(value)
        port = parsed.port
    except ValueError as exc:
        raise ValueError(f"Invalid Ollama URL: {exc}") from exc
    if (
        parsed.scheme.lower() not in {"http", "https"}
        or not parsed.hostname
        or not parsed.netloc
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or any(ch.isspace() for ch in parsed.netloc)
    ):
        raise ValueError("Ollama URL must be an absolute HTTP(S) URL without credentials, query, or fragment.")
    if port is not None and not 1 <= port <= 65535:
        raise ValueError("Ollama URL contains an invalid port.")
    return value.rstrip("/")


def _get_json(url: str, timeout: float) -> dict[str, Any]:
    started = time.perf_counter()
    request = urllib.request.Request(
        url,
        headers={"Accept": "application/json", "Accept-Encoding": "identity"},
        method="GET",
    )
    opener = urllib.request.build_opener(_NoRedirectHandler())
    try:
        with opener.open(request, timeout=timeout) as response:
            status = int(getattr(response, "status", response.getcode()))
            if 300 <= status < 400:
                return {"ok": False, "status_code": status, "elapsed_ms": round((time.perf_counter() - started) * 1000, 2), "error": "Redirect refused."}
            raw = response.read(MAX_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as exc:
        status = int(exc.code)
        exc.close()
        elapsed = round((time.perf_counter() - started) * 1000, 2)
        return {"ok": False, "status_code": status, "elapsed_ms": elapsed, "error": f"Endpoint returned HTTP {status}."}
    except urllib.error.URLError as exc:
        elapsed = round((time.perf_counter() - started) * 1000, 2)
        reason = "request timed out" if isinstance(getattr(exc, "reason", None), TimeoutError) else "service could not be reached"
        return {"ok": False, "status_code": None, "elapsed_ms": elapsed, "error": reason}
    except TimeoutError:
        return {"ok": False, "status_code": None, "elapsed_ms": round((time.perf_counter() - started) * 1000, 2), "error": "request timed out"}

    elapsed = round((time.perf_counter() - started) * 1000, 2)
    if len(raw) > MAX_RESPONSE_BYTES:
        return {"ok": False, "status_code": status, "elapsed_ms": elapsed, "error": "Response exceeded the 1 MiB safety limit."}
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return {"ok": False, "status_code": status, "elapsed_ms": elapsed, "error": "Response was not valid UTF-8 JSON."}
    if not isinstance(payload, dict):
        return {"ok": False, "status_code": status, "elapsed_ms": elapsed, "error": "Expected a JSON object response."}
    return {"ok": True, "status_code": status, "elapsed_ms": elapsed, "payload": payload}


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def run_probe(base_url: str = DEFAULT_BASE_URL, timeout: float = DEFAULT_TIMEOUT_SECONDS) -> dict[str, Any]:
    normalized = _base_url(base_url)
    if isinstance(timeout, bool) or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("Timeout must be a positive finite number of seconds.")
    version_result = _get_json(f"{normalized}/api/version", float(timeout))
    tags_result = _get_json(f"{normalized}/api/tags", float(timeout))

    if version_result["ok"]:
        version = version_result["payload"].get("version")
        version_ok = isinstance(version, str) and bool(version.strip())
        version_section = {key: value for key, value in version_result.items() if key != "payload"}
        version_section.update({"ok": version_ok, "version": version.strip() if version_ok else None})
        if not version_ok:
            version_section["error"] = "Version response did not contain a non-empty version string."
    else:
        version_section = version_result

    if tags_result["ok"]:
        models = tags_result["payload"].get("models")
        if isinstance(models, list):
            names = [item["name"] for item in models if isinstance(item, dict) and isinstance(item.get("name"), str) and item["name"].strip()]
            tags_section = {key: value for key, value in tags_result.items() if key != "payload"}
            tags_section.update({"ok": True, "model_count": len(names), "model_names": names})
        else:
            tags_section = {key: value for key, value in tags_result.items() if key != "payload"}
            tags_section.update({"ok": False, "model_count": None, "model_names": [], "error": "Model catalogue did not contain a models list."})
    else:
        tags_section = {**tags_result, "model_count": None, "model_names": []}

    return {
        "schema_version": "1.0",
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "target_base_url": normalized,
        "timeout_seconds": float(timeout),
        "probe_ok": bool(version_section["ok"] and tags_section["ok"]),
        "version": version_section,
        "models": tags_section,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only GET-only local Ollama version and model-catalogue probe.")
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_SECONDS)
    args = parser.parse_args(argv)
    try:
        report = run_probe(args.base_url, args.timeout)
    except ValueError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2))
    return 0 if report["probe_ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
