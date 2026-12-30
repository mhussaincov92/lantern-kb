"""Native Ollama /api/embed adapter."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .base import EmbeddingAdapter


class OllamaNativeEmbeddingAdapter(EmbeddingAdapter):
    """Use Ollama's current /api/embed endpoint, including list-input mode."""

    adapter_id = "ollama_native"
    display_name = "Ollama native embeddings"
    embedding_path = "/api/embed"
    max_batch_inputs = 8

    def build_payload(self, model: str, text: str) -> dict[str, Any]:
        return {"model": model, "input": text}

    def build_batch_payload(
        self, model: str, texts: list[str]
    ) -> dict[str, Any]:
        if not isinstance(texts, (list, tuple)) or not texts:
            raise ValueError("Native Ollama embedding batches must contain at least one text.")
        if len(texts) > self.max_batch_inputs:
            raise ValueError(
                f"Native Ollama embedding batches cannot exceed {self.max_batch_inputs} inputs."
            )
        if any(not isinstance(text, str) for text in texts):
            raise ValueError("Every native Ollama batch input must be a string.")
        return {"model": model, "input": list(texts)}

    def extract_embeddings(
        self, payload: Mapping[str, Any], expected_count: int
    ) -> list[list[float]]:
        if (
            isinstance(expected_count, bool)
            or not isinstance(expected_count, int)
            or expected_count < 1
        ):
            raise ValueError("Expected embedding count must be a positive integer.")
        embeddings = payload.get("embeddings")
        if not isinstance(embeddings, list) or len(embeddings) != expected_count:
            actual = len(embeddings) if isinstance(embeddings, list) else "invalid"
            raise ValueError(
                "Native Ollama embedding response returned "
                f"{actual} vectors; expected {expected_count}."
            )
        if any(not isinstance(vector, list) for vector in embeddings):
            raise ValueError("Native Ollama returned an invalid embedding vector.")
        return embeddings

    def extract_embedding(self, payload: Mapping[str, Any]) -> list[float]:
        return self.extract_embeddings(payload, 1)[0]


__all__ = ["OllamaNativeEmbeddingAdapter"]
