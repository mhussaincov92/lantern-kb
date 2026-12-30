"""Embedding adapter contract shared by embedding providers."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


class EmbeddingAdapter:
    """Translate single-text and optional batched embedding requests.

    Existing adapters remain single-input by default. A provider opts into
    batching by implementing both batch methods below.
    """

    adapter_id = "base"
    display_name = "Base embedding adapter"
    embedding_path = ""

    @property
    def supports_batch(self) -> bool:
        """Whether this concrete adapter implements the complete batch contract."""
        return (
            type(self).build_batch_payload is not EmbeddingAdapter.build_batch_payload
            and type(self).extract_embeddings is not EmbeddingAdapter.extract_embeddings
        )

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

    def build_batch_payload(
        self, model: str, texts: list[str]
    ) -> dict[str, Any]:
        """Build one request for multiple inputs when the provider supports it."""
        raise NotImplementedError

    def extract_embeddings(
        self, payload: Mapping[str, Any], expected_count: int
    ) -> list[list[float]]:
        """Return one vector per input, in the same order as the request."""
        raise NotImplementedError

    def build_auth_headers(self, api_key: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {api_key}"} if api_key else {}


__all__ = ["EmbeddingAdapter"]
