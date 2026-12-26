"""Independent model-discovery adapter registry."""

from __future__ import annotations

from adapter_contracts import (
    AdapterContract,
    available_adapters as _available_adapters,
    get_adapter as _get_adapter,
    initialise_registry,
    register_adapter as _register_adapter,
)

from .base import ModelDiscoveryAdapter
from .ollama import OllamaModelDiscoveryAdapter
from .ollama_native import OllamaNativeModelDiscoveryAdapter
from .openai_compatible import OpenAICompatibleModelDiscoveryAdapter


_CONTRACT = AdapterContract(
    pipeline="model-discovery",
    base_class=ModelDiscoveryAdapter,
    path_attributes=("catalogue_path",),
)
_ADAPTERS: dict[str, ModelDiscoveryAdapter] = initialise_registry(
    (
        OllamaModelDiscoveryAdapter,
        OllamaNativeModelDiscoveryAdapter,
        OpenAICompatibleModelDiscoveryAdapter,
    ),
    _CONTRACT,
)
GENERIC_ADAPTER = _ADAPTERS["openai_compatible"]


def register_adapter(
    adapter: ModelDiscoveryAdapter,
    *,
    replace: bool = False,
) -> None:
    """Register a model-catalogue adapter from an extension module."""
    global GENERIC_ADAPTER
    adapter_id = _register_adapter(_ADAPTERS, adapter, _CONTRACT, replace=replace)
    if adapter_id == "openai_compatible":
        GENERIC_ADAPTER = adapter


def available_adapters() -> tuple[str, ...]:
    return _available_adapters(_ADAPTERS)


def get_adapter(adapter_id: str) -> ModelDiscoveryAdapter:
    return _get_adapter(_ADAPTERS, adapter_id, "model-discovery")


__all__ = [
    "ModelDiscoveryAdapter",
    "OllamaModelDiscoveryAdapter",
    "OllamaNativeModelDiscoveryAdapter",
    "OpenAICompatibleModelDiscoveryAdapter",
    "GENERIC_ADAPTER",
    "available_adapters",
    "get_adapter",
    "register_adapter",
]
