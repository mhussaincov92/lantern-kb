"""Provider adapter registry and public extension API."""

from __future__ import annotations

from .base import AdapterCapabilities, ProviderAdapter
from .ollama import OllamaAdapter
from .ollama_native import OllamaNativeAdapter
from .openai_compatible import OpenAICompatibleAdapter


_ADAPTERS: dict[str, ProviderAdapter] = {
    "ollama": OllamaAdapter(),
    "ollama_native": OllamaNativeAdapter(),
    "openai_compatible": OpenAICompatibleAdapter(),
}

# The generic adapter is the safe fallback whenever an optional provider
# module is switched off.
GENERIC_ADAPTER = _ADAPTERS["openai_compatible"]


def register_adapter(adapter: ProviderAdapter, *, replace: bool = False) -> None:
    """Register an adapter implementation from an application extension module."""
    global GENERIC_ADAPTER
    if not isinstance(adapter, ProviderAdapter):
        raise TypeError("Registered adapters must inherit ProviderAdapter.")
    adapter_id = str(getattr(adapter, "adapter_id", "")).strip().casefold()
    if not adapter_id or any(
        not (character.isalnum() or character in {"_", "-"})
        for character in adapter_id
    ):
        raise ValueError("Provider adapter IDs must use letters, digits, '_' or '-'.")
    if adapter_id in _ADAPTERS and not replace:
        raise ValueError(f"Provider adapter '{adapter_id}' is already registered.")
    _ADAPTERS[adapter_id] = adapter
    if adapter_id == "openai_compatible":
        GENERIC_ADAPTER = adapter


def available_adapters() -> tuple[str, ...]:
    """Return stable adapter identifiers in deterministic order."""
    return tuple(sorted(_ADAPTERS))


def get_adapter(adapter_id: str) -> ProviderAdapter:
    """Resolve a configured adapter or fail clearly during startup."""
    key = str(adapter_id).strip().casefold()
    adapter = _ADAPTERS.get(key)
    if adapter is None:
        supported = ", ".join(available_adapters())
        raise ValueError(
            f"Unknown provider adapter '{adapter_id}'. Available adapters: {supported}."
        )
    return adapter


__all__ = [
    "AdapterCapabilities",
    "ProviderAdapter",
    "OpenAICompatibleAdapter",
    "OllamaAdapter",
    "OllamaNativeAdapter",
    "GENERIC_ADAPTER",
    "available_adapters",
    "get_adapter",
    "register_adapter",
]
