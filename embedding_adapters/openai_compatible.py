"""OpenAI-compatible /v1/embeddings adapter."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .base import EmbeddingAdapter


class OpenAICompatibleEmbeddingAdapter(EmbeddingAdapter):
    adapter_id = "openai_compatible"
    display_name = "OpenAI-compatible embeddings"
    embedding_path = "/v1/embeddings"

    def build_payload(self, model: str, text: str) -> dict[str, Any]:
        return {"model": model, "input": text}

    def extract_embedding(self, payload: Mapping[str, Any]) -> list[float]:
        entries = payload.get("data")
        if not isinstance(entries, list) or not entries:
            raise ValueError("OpenAI-compatible embedding response has no data array.")
        candidates = [
            entry for entry in entries if isinstance(entry, Mapping)
        ]
        if not candidates:
            raise ValueError("OpenAI-compatible embedding response contains no vectors.")
        candidates.sort(key=lambda entry: int(entry.get("index", 0) or 0))
        vector = candidates[0].get("embedding")
        if not isinstance(vector, list):
            raise ValueError("OpenAI-compatible provider returned an invalid vector.")
        return vector


__all__ = ["OpenAICompatibleEmbeddingAdapter"]
