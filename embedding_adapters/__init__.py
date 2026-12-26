"""Embedding pipeline adapter registry."""

from __future__ import annotations

from adapter_contracts import (
    AdapterContract,
    available_adapters as _available_adapters,
    get_adapter as _get_adapter,
    initialise_registry,
    register_adapter as _register_adapter,
)

from .base import EmbeddingAdapter
from .ollama_legacy import OllamaLegacyEmbeddingAdapter
from .ollama_native import OllamaNativeEmbeddingAdapter
from .openai_compatible import OpenAICompatibleEmbeddingAdapter


_CONTRACT = AdapterContract(
    pipeline="embedding",
    base_class=EmbeddingAdapter,
    path_attributes=("embedding_path",),
    required_methods=("build_payload", "extract_embedding"),
)
_ADAPTERS: dict[str, EmbeddingAdapter] = initialise_registry(
    (
        OllamaNativeEmbeddingAdapter,
        OllamaLegacyEmbeddingAdapter,
        OpenAICompatibleEmbeddingAdapter,
    ),
    _CONTRACT,
)


def register_adapter(
    adapter: EmbeddingAdapter,
    *,
    replace: bool = False,
) -> None:
    """Register an embedding provider from an optional extension module."""
    _register_adapter(_ADAPTERS, adapter, _CONTRACT, replace=replace)


def available_adapters() -> tuple[str, ...]:
    return _available_adapters(_ADAPTERS)


def get_adapter(adapter_id: str) -> EmbeddingAdapter:
    return _get_adapter(_ADAPTERS, adapter_id, "embedding")


__all__ = [
    "EmbeddingAdapter",
    "OllamaNativeEmbeddingAdapter",
    "OllamaLegacyEmbeddingAdapter",
    "OpenAICompatibleEmbeddingAdapter",
    "available_adapters",
    "get_adapter",
    "register_adapter",
]
