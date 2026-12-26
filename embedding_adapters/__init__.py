"""Embedding pipeline adapter registry."""

from __future__ import annotations

from .base import EmbeddingAdapter
from .ollama_legacy import OllamaLegacyEmbeddingAdapter
from .ollama_native import OllamaNativeEmbeddingAdapter
from .openai_compatible import OpenAICompatibleEmbeddingAdapter


_ADAPTERS: dict[str, EmbeddingAdapter] = {
    "ollama_native": OllamaNativeEmbeddingAdapter(),
    "ollama_legacy": OllamaLegacyEmbeddingAdapter(),
    "openai_compatible": OpenAICompatibleEmbeddingAdapter(),
}


def available_adapters() -> tuple[str, ...]:
    return tuple(sorted(_ADAPTERS))


def get_adapter(adapter_id: str) -> EmbeddingAdapter:
    key = str(adapter_id).strip().casefold()
    adapter = _ADAPTERS.get(key)
    if adapter is None:
        raise ValueError(
            f"Unknown embedding adapter '{adapter_id}'. Available adapters: "
            + ", ".join(available_adapters())
            + "."
        )
    return adapter


__all__ = [
    "EmbeddingAdapter",
    "OllamaNativeEmbeddingAdapter",
    "OllamaLegacyEmbeddingAdapter",
    "OpenAICompatibleEmbeddingAdapter",
    "available_adapters",
    "get_adapter",
]
