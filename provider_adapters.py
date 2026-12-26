"""Small provider adapters for upstream Chat Completions-compatible services.

Adapters own provider-specific URL defaults, model-catalogue decoding, request
preparation, and multimodal message encoding. They do not know about Lantern,
SQLite, document retrieval, or any downstream application.
"""

from __future__ import annotations

import base64
import copy
from dataclasses import dataclass
from typing import Any, Mapping


@dataclass(frozen=True)
class AdapterCapabilities:
    """Machine-readable feature summary exposed through service discovery."""

    adapter_id: str
    display_name: str
    chat_protocol: str
    model_catalogue: bool
    multimodal_image_formats: tuple[str, ...]


class ProviderAdapter:
    """Base contract for a provider that accepts OpenAI Chat Completions requests.

    A future provider with a different chat protocol must override request,
    response, and streaming translation as a complete protocol implementation;
    merely changing image JSON is not sufficient.
    """

    adapter_id = "base"
    display_name = "Base adapter"
    chat_completions_path = "/v1/chat/completions"
    model_catalogue_path = "/v1/models"
    multimodal_image_formats: tuple[str, ...] = ()

    @property
    def capabilities(self) -> AdapterCapabilities:
        return AdapterCapabilities(
            adapter_id=self.adapter_id,
            display_name=self.display_name,
            chat_protocol="openai-chat-completions",
            model_catalogue=True,
            multimodal_image_formats=self.multimodal_image_formats,
        )

    @staticmethod
    def _endpoint_url(base_url: str, path: str) -> str:
        """Join provider paths without duplicating an OpenAI '/v1' base prefix."""
        base = base_url.rstrip("/")
        if path.startswith("/v1/") and base.endswith("/v1"):
            return base + path[3:]
        return base + path

    def model_catalogue_url(self, base_url: str) -> str:
        return self._endpoint_url(base_url, self.model_catalogue_path)

    def chat_completions_url(self, base_url: str) -> str:
        return self._endpoint_url(base_url, self.chat_completions_path)

    def extract_model_ids(self, payload: Mapping[str, Any]) -> list[str]:
        """Decode the standard OpenAI model-list response."""
        entries = payload.get("data")
        if not isinstance(entries, list):
            raise ValueError("Provider model catalogue must contain a 'data' array.")
        return self._clean_model_ids(entries, ("id",))

    @staticmethod
    def _clean_model_ids(entries: list[Any], fields: tuple[str, ...]) -> list[str]:
        models: list[str] = []
        seen: set[str] = set()
        for item in entries:
            if not isinstance(item, Mapping):
                continue
            name = next(
                (
                    str(item.get(field)).strip()
                    for field in fields
                    if item.get(field) is not None and str(item.get(field)).strip()
                ),
                "",
            )
            if name and "embed" not in name.casefold() and name not in seen:
                models.append(name)
                seen.add(name)
        return models

    def build_auth_headers(self, api_key: str) -> dict[str, str]:
        """Build provider-specific upstream authentication headers."""
        return {"Authorization": f"Bearer {api_key}"} if api_key else {}

    def prepare_chat_payload(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """Translate the public chat request into this provider's request body."""
        return dict(payload)

    def normalise_chat_response(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """Translate a provider's non-stream response to OpenAI Chat Completions."""
        return dict(payload)

    def translate_stream_event(self, event_lines: list[str]) -> list[str]:
        """Translate one complete SSE event into downstream OpenAI-compatible lines."""
        return list(event_lines)

    def make_image_part(self, media_type: str, data: bytes) -> dict[str, Any]:
        """Encode a binary image as a provider-specific chat content part."""
        raise NotImplementedError(
            f"Adapter '{self.adapter_id}' does not support multimodal images."
        )

    def append_images_to_message(
        self,
        messages: list[Any],
        message_index: int,
        image_assets: list[tuple[str, bytes]],
    ) -> tuple[list[Any], int]:
        """Return a copied message list with provider-formatted images appended."""
        if not 0 <= message_index < len(messages):
            return messages, 0
        source_message = messages[message_index]
        if not isinstance(source_message, Mapping) or source_message.get("role") != "user":
            return messages, 0

        original_content = source_message.get("content", "")
        if isinstance(original_content, str):
            content_parts: list[Any] = (
                [{"type": "text", "text": original_content}]
                if original_content else []
            )
        elif isinstance(original_content, list):
            content_parts = copy.deepcopy(original_content)
        else:
            return messages, 0

        image_parts = [
            self.make_image_part(media_type, data)
            for media_type, data in image_assets
            if media_type in self.multimodal_image_formats
        ]
        if not image_parts:
            return messages, 0

        updated_messages = list(messages)
        updated_message = copy.deepcopy(dict(source_message))
        updated_message["content"] = content_parts + image_parts
        updated_messages[message_index] = updated_message
        return updated_messages, len(image_parts)


class OpenAICompatibleAdapter(ProviderAdapter):
    """Generic OpenAI Chat Completions-compatible upstream."""

    adapter_id = "openai_compatible"
    display_name = "OpenAI-compatible Chat Completions"
    model_catalogue_path = "/v1/models"
    multimodal_image_formats = ("image/png", "image/jpeg", "image/webp")

    def make_image_part(self, media_type: str, data: bytes) -> dict[str, Any]:
        if media_type not in self.multimodal_image_formats:
            raise ValueError(f"Unsupported image media type for this adapter: {media_type}")
        encoded = base64.b64encode(data).decode("ascii")
        return {
            "type": "image_url",
            "image_url": {
                "url": f"data:{media_type};base64,{encoded}"
            },
        }


class OllamaAdapter(OpenAICompatibleAdapter):
    """Ollama's OpenAI-compatible chat endpoint with its native model catalogue."""

    adapter_id = "ollama"
    display_name = "Ollama (OpenAI-compatible chat)"
    model_catalogue_path = "/api/tags"

    def extract_model_ids(self, payload: Mapping[str, Any]) -> list[str]:
        entries = payload.get("models")
        if isinstance(entries, list):
            return self._clean_model_ids(entries, ("name", "model"))
        # Ollama can also be placed behind a compatible model-list endpoint.
        return super().extract_model_ids(payload)


_ADAPTERS: dict[str, ProviderAdapter] = {
    "ollama": OllamaAdapter(),
    "openai_compatible": OpenAICompatibleAdapter(),
}

# The generic adapter is the safe fallback whenever an optional provider
# module is switched off.
GENERIC_ADAPTER = _ADAPTERS["openai_compatible"]


def register_adapter(adapter: ProviderAdapter, *, replace: bool = False) -> None:
    """Register an adapter implementation from an application extension module."""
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
