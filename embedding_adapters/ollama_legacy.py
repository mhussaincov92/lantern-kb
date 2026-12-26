"""Legacy Ollama /api/embeddings adapter retained for compatibility."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .base import EmbeddingAdapter


class OllamaLegacyEmbeddingAdapter(EmbeddingAdapter):
    adapter_id = "ollama_legacy"
    display_name = "Ollama legacy embeddings"
    embedding_path = "/api/embeddings"

    def build_payload(self, model: str, text: str) -> dict[str, Any]:
        return {"model": model, "prompt": text}

    def extract_embedding(self, payload: Mapping[str, Any]) -> list[float]:
        vector = payload.get("embedding")
        if not isinstance(vector, list):
            raise ValueError("Legacy Ollama returned an invalid embedding vector.")
        return vector


__all__ = ["OllamaLegacyEmbeddingAdapter"]
