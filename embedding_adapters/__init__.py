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


def register_adapter(
    adapter: EmbeddingAdapter,
    *,
    replace: bool = False,
) -> None:
    """Register an embedding provider from an optional extension module."""
    if not isinstance(adapter, EmbeddingAdapter):
        raise TypeError("Registered embedding adapters must inherit EmbeddingAdapter.")
    adapter_id = str(getattr(adapter, "adapter_id", "")).strip().casefold()
    if not adapter_id or any(
        not (character.isalnum() or character in {"_", "-"})
        for character in adapter_id
    ):
        raise ValueError(
            "Embedding adapter IDs must use letters, digits, '_' or '-'."
        )
    if (
        not isinstance(getattr(adapter, "embedding_path", None), str)
        or not adapter.embedding_path.startswith("/")
    ):
        raise ValueError("Embedding adapters must declare an absolute embedding_path.")
    if type(adapter).build_payload is EmbeddingAdapter.build_payload:
        raise TypeError("Embedding adapters must implement build_payload().")
    if type(adapter).extract_embedding is EmbeddingAdapter.extract_embedding:
        raise TypeError("Embedding adapters must implement extract_embedding().")
    if adapter_id in _ADAPTERS and not replace:
        raise ValueError(f"Embedding adapter '{adapter_id}' is already registered.")
    _ADAPTERS[adapter_id] = adapter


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
    "register_adapter",
]
