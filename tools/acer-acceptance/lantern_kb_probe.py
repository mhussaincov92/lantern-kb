"""Read-only diagnostic probe for an already-running Lantern-KB proxy.

Uses Python's standard library only. Performs GET requests against /health
(once), /v1/models (twice), and (for Ollama embedding adapters) the local
Ollama /api/tags endpoint once. It prints a structured JSON report and never
opens SQLite, calls POST endpoints, calls /reindex, or exposes secrets or
absolute database paths.
"""

from __future__ import annotations

import argparse
import json
import math
import ntpath
import os
import posixpath
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "1.0"
DEFAULT_BASE_URL = "http://127.0.0.1:8080"
DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"
DEFAULT_TIMEOUT_SECONDS = 10.0
DEFAULT_API_KEY_ENV = "LANTERN_KB_API_KEY"
MAX_RESPONSE_BYTES = 4 * 1024 * 1024

HEALTH_ALLOWED_FIELDS: tuple[str, ...] = (
    "status",
    "readiness",
    "documents",
    "chunks",
    "database",
    "cache_ready",
    "cache_generation",
    "cache_model",
    "configured_embed_model",
    "embedding_adapter",
    "cache_dimension",
    "cached_rows",
    "cache_matrix_bytes",
    "cache_estimated_bytes",
    "cache_memory_limit_bytes",
    "cache_build_min_free_ram_bytes",
    "max_concurrent_chats",
    "skipped_corrupt_rows",
    "cache_dirty",
    "cache_built_at",
    "auto_scan_enabled",
    "auto_scan_interval_seconds",
    "auto_scan_scan_on_startup",
    "configured_source_directories",
    "available_source_directories",
    "unavailable_source_directories",
    "configured_document_directories",
    "available_document_directories",
    "unavailable_document_directories",
    "configuration_recovery_occurred",
    "configuration_recovery_correction_count",
    "configuration_migration_retained_count",
    "configuration_migration_migrated_count",
    "configuration_migration_defaulted_count",
    "configuration_migration_unresolved_count",
    "configuration_unknown_extension_keys_preserved_count",
    "last_scan_started_at",
    "last_scan_completed_at",
    "next_scan_at",
    "last_scan_status",
    "last_scan_trigger",
    "last_scan_new_documents",
    "last_scan_unchanged_sources",
    "last_scan_skipped_sources",
    "last_scan_unstable_sources",
    "last_scan_failed_sources",
    "last_scan_filename_warning_files",
    "last_scan_filename_warnings_truncated",
    "scan_in_progress",
    "total_scans",
    "consecutive_scan_failures",
    "process_memory_available",
    "process_memory_source",
    "process_rss_bytes",
    "process_peak_rss_bytes",
    "process_private_bytes",
    "process_private_bytes_kind",
    "system_memory_available",
    "system_memory_source",
    "system_ram_total_bytes",
    "system_ram_available_bytes",
    "system_ram_used_percent",
)


def _validate_base_url(raw_url: str) -> str:
    """Validate and normalize an HTTP(S) base URL without credentials or query."""
    value = raw_url.strip()
    try:
        parsed = urllib.parse.urlsplit(value)
        port = parsed.port
    except ValueError as exc:
        raise ValueError(f"Invalid base URL: {exc}") from exc

    if (
        parsed.scheme.lower() not in {"http", "https"}
        or not parsed.netloc
        or not parsed.hostname
        or any(ch.isspace() for ch in parsed.netloc)
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError(
            "Base URL must be an absolute HTTP(S) URL with a hostname and no "
            "embedded credentials, query string, or fragment."
        )
    if port is not None and not 1 <= port <= 65535:
        raise ValueError("Base URL contains an invalid port.")
    return value.rstrip("/")


def _validate_timeout(value: float) -> float:
    if isinstance(value, bool) or not math.isfinite(value) or value <= 0:
        raise ValueError("Timeout must be a positive finite number of seconds.")
    return float(value)


def _safe_database_name(value: Any) -> str | None:
    """Return only a basename so absolute database paths never enter reports."""
    if not isinstance(value, str) or not value.strip():
        return None
    name = ntpath.basename(posixpath.basename(value.strip()))
    return name or None


def _sanitize_error_text(text: str, token: str | None) -> str:
    if token and token in text:
        text = text.replace(token, "[REDACTED]")
    return text


def _is_timeout_exception(exc: BaseException) -> bool:
    if isinstance(exc, TimeoutError):
        return True
    reason = getattr(exc, "reason", None)
    return isinstance(reason, TimeoutError)


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse all HTTP redirects so Bearer credentials are never forwarded."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_NO_REDIRECT_OPENER = urllib.request.build_opener(_NoRedirectHandler())


def _http_get_json(
    url: str,
    timeout: float,
    token: str | None,
) -> dict[str, Any]:
    """Perform a single bounded HTTP GET request and parse JSON."""
    headers = {"Accept": "application/json", "Accept-Encoding": "identity"}
    if token:
        headers["Authorization"] = f"Bearer {token}"

    request = urllib.request.Request(url, headers=headers, method="GET")
    started = time.perf_counter()
    try:
        with _NO_REDIRECT_OPENER.open(request, timeout=timeout) as response:
            status_code = int(getattr(response, "status", response.getcode()))
            if 300 <= status_code < 400:
                elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
                return {
                    "ok": False,
                    "status_code": status_code,
                    "elapsed_ms": elapsed_ms,
                    "error_type": "redirect_blocked",
                    "error": f"HTTP redirect ({status_code}) was not followed.",
                }
            raw = response.read(MAX_RESPONSE_BYTES + 1)
            elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
    except urllib.error.HTTPError as exc:
        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
        status_code = int(exc.code)
        try:
            exc.close()
        except Exception:
            pass
        if 300 <= status_code < 400:
            return {
                "ok": False,
                "status_code": status_code,
                "elapsed_ms": elapsed_ms,
                "error_type": "redirect_blocked",
                "error": f"HTTP redirect ({status_code}) was not followed.",
            }
        if status_code in (401, 403):
            return {
                "ok": False,
                "status_code": status_code,
                "elapsed_ms": elapsed_ms,
                "error_type": "auth_error",
                "error": f"Authentication failed with HTTP {status_code}.",
            }
        return {
            "ok": False,
            "status_code": status_code,
            "elapsed_ms": elapsed_ms,
            "error_type": "http_error",
            "error": f"Endpoint returned HTTP {status_code}.",
        }
    except urllib.error.URLError as exc:
        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
        if _is_timeout_exception(exc):
            return {
                "ok": False,
                "status_code": None,
                "elapsed_ms": elapsed_ms,
                "error_type": "timeout",
                "error": f"Request timed out after {timeout}s.",
            }
        reason = _sanitize_error_text(str(exc.reason), token)
        return {
            "ok": False,
            "status_code": None,
            "elapsed_ms": elapsed_ms,
            "error_type": "connection_error",
            "error": f"Could not reach endpoint: {reason}",
        }
    except TimeoutError:
        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
        return {
            "ok": False,
            "status_code": None,
            "elapsed_ms": elapsed_ms,
            "error_type": "timeout",
            "error": f"Request timed out after {timeout}s.",
        }
    except OSError as exc:
        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
        detail = _sanitize_error_text(str(exc), token)
        return {
            "ok": False,
            "status_code": None,
            "elapsed_ms": elapsed_ms,
            "error_type": "connection_error",
            "error": f"Network error: {detail}",
        }

    if len(raw) > MAX_RESPONSE_BYTES:
        return {
            "ok": False,
            "status_code": status_code,
            "elapsed_ms": elapsed_ms,
            "error_type": "response_too_large",
            "error": f"Response exceeded {MAX_RESPONSE_BYTES} bytes.",
        }

    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        return {
            "ok": False,
            "status_code": status_code,
            "elapsed_ms": elapsed_ms,
            "error_type": "invalid_json",
            "error": f"Response was not valid UTF-8 JSON: {type(exc).__name__}.",
        }

    if not isinstance(payload, dict):
        return {
            "ok": False,
            "status_code": status_code,
            "elapsed_ms": elapsed_ms,
            "error_type": "invalid_payload",
            "error": "Expected a JSON object response.",
        }

    return {
        "ok": True,
        "status_code": status_code,
        "elapsed_ms": elapsed_ms,
        "payload": payload,
    }


def _filter_health_fields(payload: dict[str, Any]) -> dict[str, Any]:
    """Keep only allowlisted health fields and never expose raw paths/errors."""
    fields: dict[str, Any] = {}
    for key in HEALTH_ALLOWED_FIELDS:
        if key not in payload:
            continue
        value = payload[key]
        if key == "database":
            fields[key] = _safe_database_name(value)
        elif isinstance(value, (bool, int, float, str)) or value is None:
            fields[key] = value
    fields["cache_error_present"] = bool(payload.get("cache_error"))
    return fields


def _extract_models(payload: dict[str, Any]) -> tuple[list[str], str | None]:
    entries = payload.get("data")
    if not isinstance(entries, list):
        return [], "Model catalogue response did not contain a 'data' list."
    model_ids: list[str] = []
    for entry in entries:
        if isinstance(entry, dict):
            model_id = entry.get("id")
            if isinstance(model_id, str) and model_id.strip():
                model_ids.append(model_id.strip())
    return model_ids, None


def _ollama_model_matches(configured_model: str, available_model: str) -> bool:
    """Match an installed Ollama model, accepting its explicit :latest tag."""
    expected = configured_model.strip().casefold()
    actual = available_model.strip().casefold()
    return bool(expected and actual and (
        actual == expected
        or (":" not in expected and actual == f"{expected}:latest")
    ))


def _check_ollama_embedding_model(
    health_section: dict[str, Any],
    ollama_url: str,
    timeout: float,
) -> dict[str, Any]:
    """Check the configured Ollama embedding model without downloading it."""
    fields = health_section.get("fields")
    if not health_section.get("ok") or not isinstance(fields, dict):
        return {
            "checked": False,
            "ok": True,
            "status": "not_checked",
            "reason": "The service health response did not identify an embedding adapter.",
        }

    adapter = fields.get("embedding_adapter")
    if adapter not in {"ollama_legacy", "ollama_native"}:
        return {
            "checked": False,
            "ok": True,
            "status": "not_applicable",
            "adapter": adapter,
            "reason": "The configured embedding adapter is not a built-in Ollama adapter.",
        }

    model = fields.get("configured_embed_model")
    model = model.strip() if isinstance(model, str) and model.strip() else "nomic-embed-text"
    # Keep the suggested PowerShell command safe to copy: accept ordinary
    # Ollama model identifiers only, never whitespace or shell metacharacters.
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}", model):
        return {
            "checked": True,
            "ok": False,
            "status": "invalid_model_name",
            "adapter": adapter,
            "model": model,
            "error": "The configured embedding model name is not a safe Ollama model identifier.",
        }

    result = _http_get_json(
        f"{_validate_base_url(ollama_url)}/api/tags",
        timeout=timeout,
        token=None,
    )
    if not result["ok"]:
        return {
            "checked": True,
            "ok": False,
            "status": "unreachable",
            "adapter": adapter,
            "model": model,
            "error_type": result["error_type"],
            "error": result["error"],
        }

    entries = result["payload"].get("models")
    if not isinstance(entries, list):
        return {
            "checked": True,
            "ok": False,
            "status": "invalid_response",
            "adapter": adapter,
            "model": model,
            "error": "Ollama /api/tags response did not contain a models list.",
        }

    installed_names: list[str] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        for key in ("name", "model"):
            name = entry.get(key)
            if isinstance(name, str) and name.strip():
                installed_names.append(name.strip())

    installed = any(_ollama_model_matches(model, name) for name in installed_names)
    return {
        "checked": True,
        "ok": installed,
        "status": "installed" if installed else "missing",
        "adapter": adapter,
        "model": model,
        "installed": installed,
        "install_command": None if installed else f"ollama pull {model}",
        "ollama_list_command": None if installed else "ollama list",
        "available_model_count": len(set(installed_names)),
    }



def _derive_service_ready(health_section: dict[str, Any]) -> bool | None:
    """Derive readiness solely from /health's 'readiness' field.

    Returns True for "ready", False for "degraded", and None (unknown) when
    /health failed or the field is missing or unrecognised.
    """
    if not health_section.get("ok"):
        return None
    fields = health_section.get("fields")
    if not isinstance(fields, dict):
        return None
    readiness = fields.get("readiness")
    if readiness == "ready":
        return True
    if readiness == "degraded":
        return False
    return None


def run_probe(
    base_url: str = DEFAULT_BASE_URL,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    api_key: str | None = None,
    ollama_url: str = DEFAULT_OLLAMA_URL,
) -> dict[str, Any]:
    """Execute the proxy checks and, where applicable, verify its Ollama embed model."""
    normalized_url = _validate_base_url(base_url)
    validated_timeout = _validate_timeout(timeout)
    token = api_key.strip() if isinstance(api_key, str) and api_key.strip() else None

    health_result = _http_get_json(
        f"{normalized_url}/health",
        timeout=validated_timeout,
        token=token,
    )
    if health_result["ok"]:
        health_section: dict[str, Any] = {
            "ok": True,
            "status_code": health_result["status_code"],
            "elapsed_ms": health_result["elapsed_ms"],
            "fields": _filter_health_fields(health_result["payload"]),
        }
    else:
        health_section = {
            "ok": False,
            "status_code": health_result["status_code"],
            "elapsed_ms": health_result["elapsed_ms"],
            "error_type": health_result["error_type"],
            "error": health_result["error"],
        }

    model_calls: list[dict[str, Any]] = []
    collected_id_lists: list[list[str]] = []
    for call_number in (1, 2):
        result = _http_get_json(
            f"{normalized_url}/v1/models",
            timeout=validated_timeout,
            token=token,
        )
        if result["ok"]:
            model_ids, extract_error = _extract_models(result["payload"])
            if extract_error is not None:
                model_calls.append(
                    {
                        "call": call_number,
                        "ok": False,
                        "status_code": result["status_code"],
                        "elapsed_ms": result["elapsed_ms"],
                        "error_type": "invalid_payload",
                        "error": extract_error,
                    }
                )
            else:
                collected_id_lists.append(model_ids)
                model_calls.append(
                    {
                        "call": call_number,
                        "ok": True,
                        "status_code": result["status_code"],
                        "elapsed_ms": result["elapsed_ms"],
                        "model_count": len(model_ids),
                        "model_ids": model_ids,
                    }
                )
        else:
            model_calls.append(
                {
                    "call": call_number,
                    "ok": False,
                    "status_code": result["status_code"],
                    "elapsed_ms": result["elapsed_ms"],
                    "error_type": result["error_type"],
                    "error": result["error"],
                }
            )

    all_models_ok = len(model_calls) == 2 and all(call["ok"] for call in model_calls)
    if collected_id_lists:
        latest_ids = collected_id_lists[-1]
        consistent = (
            all_models_ok
            and len(collected_id_lists) == 2
            and collected_id_lists[0] == collected_id_lists[1]
        )
    else:
        latest_ids = []
        consistent = False

    models_section: dict[str, Any] = {
        "ok": all_models_ok,
        "model_count": len(latest_ids) if collected_id_lists else None,
        "model_ids": latest_ids,
        "consistent_model_ids": consistent,
        "calls": model_calls,
    }

    embedding_model_section = _check_ollama_embedding_model(
        health_section,
        ollama_url=ollama_url,
        timeout=validated_timeout,
    )
    probe_ok = bool(
        health_section["ok"]
        and models_section["ok"]
        and embedding_model_section["ok"]
    )
    service_ready = _derive_service_ready(health_section)
    if (
        service_ready is True
        and embedding_model_section.get("checked")
        and not embedding_model_section.get("ok")
    ):
        service_ready = False
    return {
        "schema_version": SCHEMA_VERSION,
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "target_base_url": normalized_url,
        "timeout_seconds": validated_timeout,
        "auth_configured": token is not None,
        "probe_ok": probe_ok,
        "service_ready": service_ready,
        "health": health_section,
        "models": models_section,
        "embedding_model": embedding_model_section,
    }


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Read-only diagnostic probe for an already-running Lantern-KB proxy. "
            "Checks /health, /v1/models twice, and Ollama /api/tags for Ollama embeddings."
        )
    )
    parser.add_argument(
        "--base-url",
        default=DEFAULT_BASE_URL,
        help=f"Base URL of the running proxy (default: {DEFAULT_BASE_URL}).",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT_SECONDS,
        help=f"Per-request timeout in seconds (default: {DEFAULT_TIMEOUT_SECONDS}).",
    )
    parser.add_argument(
        "--ollama-url",
        default=DEFAULT_OLLAMA_URL,
        help=(
            "Ollama API base URL used to check the configured Ollama embedding model "
            f"(default: {DEFAULT_OLLAMA_URL})."
        ),
    )
    parser.add_argument(
        "--api-key-env",
        default=DEFAULT_API_KEY_ENV,
        help=(
            "Name of the environment variable holding an optional Bearer token "
            f"(default: {DEFAULT_API_KEY_ENV})."
        ),
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Optional path to save the JSON report (still prints to stdout).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    token = os.getenv(args.api_key_env, "").strip() or None
    try:
        report = run_probe(
            base_url=args.base_url,
            timeout=args.timeout,
            api_key=token,
            ollama_url=args.ollama_url,
        )
    except ValueError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    rendered = json.dumps(report, indent=2) + "\n"
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding="utf-8")

    sys.stdout.write(rendered)
    return 0 if report["probe_ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
