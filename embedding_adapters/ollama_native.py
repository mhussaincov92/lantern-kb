"""Native Ollama /api/embed adapter."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .base import EmbeddingAdapter


class OllamaNativeEmbeddingAdapter(EmbeddingAdapter):
    """Use Ollama's current /api/embed endpoint."""

    adapter_id = "ollama_native"
    display_name = "Ollama native embeddings"
    embedding_path = "/api/embed"

    def build_payload(self, model: str, text: str) -> dict[str, Any]:
        return {"model": model, "input": text}

    def extract_embedding(self, payload: Mapping[str, Any]) -> list[float]:
        embeddings = payload.get("embeddings")
        if not isinstance(embeddings, list) or len(embeddings) != 1:
            raise ValueError(
                "Native Ollama embedding response must contain exactly one vector."
            )
        vector = embeddings[0]
        if not isinstance(vector, list):
            raise ValueError("Native Ollama returned an invalid embedding vector.")
        return vector


__all__ = ["OllamaNativeEmbeddingAdapter"]
