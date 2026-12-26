"""Embedding adapter contract shared by embedding providers."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


class EmbeddingAdapter:
    """Translate one text-embedding request and response for a provider."""

    adapter_id = "base"
    display_name = "Base embedding adapter"
    embedding_path = ""

    @staticmethod
    def _endpoint_url(base_url: str, path: str) -> str:
        base = base_url.rstrip("/")
        if base.endswith("/v1"):
            if path.startswith("/v1/"):
                return base + path[3:]
            # Native Ollama paths live at the API root, not below /v1.
            base = base[:-3]
        return base + path

    def embedding_url(self, base_url: str) -> str:
        if not self.embedding_path:
            raise NotImplementedError("Embedding adapter has no endpoint path.")
        return self._endpoint_url(base_url, self.embedding_path)

    def build_payload(self, model: str, text: str) -> dict[str, Any]:
        raise NotImplementedError

    def extract_embedding(self, payload: Mapping[str, Any]) -> list[float]:
        raise NotImplementedError

    def build_auth_headers(self, api_key: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {api_key}"} if api_key else {}


__all__ = ["EmbeddingAdapter"]
