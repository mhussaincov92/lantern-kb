"""Provider adapter registry and public extension API."""

from __future__ import annotations

from adapter_contracts import (
    AdapterContract,
    available_adapters as _available_adapters,
    get_adapter as _get_adapter,
    initialise_registry,
    register_adapter as _register_adapter,
)

from .base import AdapterCapabilities, ProviderAdapter
from .ollama import OllamaAdapter
from .ollama_native import OllamaNativeAdapter
from .openai_compatible import OpenAICompatibleAdapter


def _validate_provider_contract(adapter: ProviderAdapter) -> None:
    protocol = getattr(adapter, "upstream_chat_protocol", None)
    if not isinstance(protocol, str) or not protocol.strip():
        raise ValueError("Provider adapters must declare upstream_chat_protocol.")

    stream_format = getattr(adapter, "stream_format", None)
    if stream_format not in {"sse", "ndjson"}:
        raise ValueError("Provider adapter stream_format must be 'sse' or 'ndjson'.")

    if stream_format == "ndjson":
        for method_name in (
            "prepare_chat_payload",
            "normalise_chat_response",
            "create_stream_state",
            "translate_stream_line",
        ):
            if getattr(type(adapter), method_name, None) is getattr(
                ProviderAdapter, method_name
            ):
                raise TypeError(
                    "NDJSON provider adapters must implement "
                    f"{method_name}()."
                )

    image_formats = getattr(adapter, "multimodal_image_formats", None)
    if (
        not isinstance(image_formats, tuple)
        or any(not isinstance(value, str) or not value.strip() for value in image_formats)
    ):
        raise ValueError(
            "Provider adapter multimodal_image_formats must be a tuple of non-empty strings."
        )
    if image_formats and (
        getattr(type(adapter), "make_image_part", None)
        is ProviderAdapter.make_image_part
        and getattr(type(adapter), "append_images_to_message", None)
        is ProviderAdapter.append_images_to_message
    ):
        raise TypeError(
            "Provider adapters advertising image formats must implement "
            "make_image_part() or append_images_to_message()."
        )


_CONTRACT = AdapterContract(
    pipeline="provider",
    base_class=ProviderAdapter,
    path_attributes=("chat_completions_path", "model_catalogue_path"),
    validator=_validate_provider_contract,
)
_ADAPTERS: dict[str, ProviderAdapter] = initialise_registry(
    (OllamaAdapter, OllamaNativeAdapter, OpenAICompatibleAdapter),
    _CONTRACT,
)

# The generic adapter is the safe fallback whenever an optional provider
# module is switched off.
GENERIC_ADAPTER = _ADAPTERS["openai_compatible"]


def register_adapter(adapter: ProviderAdapter, *, replace: bool = False) -> None:
    """Register an adapter implementation from an application extension module."""
    global GENERIC_ADAPTER
    adapter_id = _register_adapter(_ADAPTERS, adapter, _CONTRACT, replace=replace)
    if adapter_id == "openai_compatible":
        GENERIC_ADAPTER = adapter


def available_adapters() -> tuple[str, ...]:
    """Return stable adapter identifiers in deterministic order."""
    return _available_adapters(_ADAPTERS)


def get_adapter(adapter_id: str) -> ProviderAdapter:
    """Resolve a configured adapter or fail clearly during startup."""
    return _get_adapter(_ADAPTERS, adapter_id, "provider")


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
