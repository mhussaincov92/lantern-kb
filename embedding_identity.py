"""Stable, secret-free identities for persisted embedding spaces."""

from __future__ import annotations

import hashlib
import re
from urllib.parse import urlsplit


_ADAPTER_ID = re.compile(r"^[a-z0-9_-]+$")


def canonical_endpoint_url(endpoint_url: str) -> str:
    """Normalise an HTTP endpoint while excluding credentials and query secrets."""
    if not isinstance(endpoint_url, str) or not endpoint_url.strip():
        raise ValueError("embedding endpoint URL must be a non-empty string")

    try:
        parsed = urlsplit(endpoint_url.strip())
        scheme = parsed.scheme.casefold()
        hostname = parsed.hostname
        port = parsed.port
    except ValueError as exc:
        raise ValueError("embedding endpoint URL is invalid") from exc

    if scheme not in {"http", "https"} or not hostname:
        raise ValueError("embedding endpoint URL must be an absolute HTTP(S) URL")

    try:
        host = hostname.encode("idna").decode("ascii").casefold()
    except UnicodeError as exc:
        raise ValueError("embedding endpoint hostname is invalid") from exc

    if ":" in host:
        host = f"[{host}]"
    if port is not None and not (
        (scheme == "http" and port == 80)
        or (scheme == "https" and port == 443)
    ):
        host = f"{host}:{port}"

    path = parsed.path.rstrip("/")
    return f"{scheme}://{host}{path}"


def build_embedding_identity(adapter_id: str, endpoint_url: str, model: str) -> str:
    """Return a versioned key separating providers, endpoints, and models.

    Only the opaque digest is persisted. Credentials, URL query values, and
    fragments are intentionally excluded from the canonical endpoint.
    """
    if not isinstance(adapter_id, str):
        raise ValueError("embedding adapter ID must be a string")
    adapter = adapter_id.strip().casefold()
    if not adapter or not _ADAPTER_ID.fullmatch(adapter):
        raise ValueError("embedding adapter ID is invalid")
    if not isinstance(model, str) or not model.strip():
        raise ValueError("embedding model must be a non-empty string")

    endpoint = canonical_endpoint_url(endpoint_url)
    payload = "\0".join((adapter, endpoint, model.strip())).encode("utf-8")
    digest = hashlib.sha256(payload).hexdigest()
    return f"v1:{adapter}:{digest}"


__all__ = ["build_embedding_identity", "canonical_endpoint_url"]
