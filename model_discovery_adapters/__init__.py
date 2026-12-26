"""Independent model-discovery adapter registry."""

from __future__ import annotations

from .base import ModelDiscoveryAdapter
from .ollama import OllamaModelDiscoveryAdapter
from .ollama_native import OllamaNativeModelDiscoveryAdapter
from .openai_compatible import OpenAICompatibleModelDiscoveryAdapter


_ADAPTERS: dict[str, ModelDiscoveryAdapter] = {
    "ollama": OllamaModelDiscoveryAdapter(),
    "ollama_native": OllamaNativeModelDiscoveryAdapter(),
    "openai_compatible": OpenAICompatibleModelDiscoveryAdapter(),
}
GENERIC_ADAPTER = _ADAPTERS["openai_compatible"]


def register_adapter(
    adapter: ModelDiscoveryAdapter,
    *,
    replace: bool = False,
) -> None:
    """Register a model-catalogue adapter from an extension module."""
    if not isinstance(adapter, ModelDiscoveryAdapter):
        raise TypeError("Registered model-discovery adapters must inherit ModelDiscoveryAdapter.")
    adapter_id = str(getattr(adapter, "adapter_id", "")).strip().casefold()
    if not adapter_id or any(
        not (character.isalnum() or character in {"_", "-"})
        for character in adapter_id
    ):
        raise ValueError("Model-discovery adapter IDs must use letters, digits, '_' or '-'.")
    if not isinstance(getattr(adapter, "catalogue_path", None), str) or not adapter.catalogue_path.startswith("/"):
        raise ValueError("Model-discovery adapters must declare an absolute catalogue_path.")
    if adapter_id in _ADAPTERS and not replace:
        raise ValueError(f"Model-discovery adapter '{adapter_id}' is already registered.")
    _ADAPTERS[adapter_id] = adapter
    if adapter_id == "openai_compatible":
        global GENERIC_ADAPTER
        GENERIC_ADAPTER = adapter


def available_adapters() -> tuple[str, ...]:
    return tuple(sorted(_ADAPTERS))


def get_adapter(adapter_id: str) -> ModelDiscoveryAdapter:
    key = str(adapter_id).strip().casefold()
    adapter = _ADAPTERS.get(key)
    if adapter is None:
        raise ValueError(
            f"Unknown model-discovery adapter '{adapter_id}'. Available adapters: "
            + ", ".join(available_adapters())
            + "."
        )
    return adapter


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
