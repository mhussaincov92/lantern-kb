"""Provider adapter contract and shared multimodal message utilities."""

from __future__ import annotations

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
    """Base contract for an upstream service exposed through OpenAI Chat Completions.

    Adapters own the provider-facing details: endpoint defaults, authentication,
    request preparation, model discovery, response normalization, streaming
    event translation, and multimodal content encoding. A different wire
    protocol must translate the complete chat request and its responses;
    changing only the image JSON is not sufficient.
    """

    adapter_id = "base"
    display_name = "Base adapter"
    upstream_chat_protocol = "openai-chat-completions"
    chat_completions_path = "/v1/chat/completions"
    model_catalogue_path = "/v1/models"
    multimodal_image_formats: tuple[str, ...] = ()
    # Built-in chat adapters normally consume SSE. Native protocol adapters may
    # set "ndjson" and translate one raw line at a time.
    stream_format = "sse"

    @property
    def capabilities(self) -> AdapterCapabilities:
        return AdapterCapabilities(
            adapter_id=self.adapter_id,
            display_name=self.display_name,
            chat_protocol=self.upstream_chat_protocol,
            model_catalogue=True,
            multimodal_image_formats=self.multimodal_image_formats,
        )

    @staticmethod
    def _endpoint_url(base_url: str, path: str) -> str:
        """Join provider paths without duplicating an OpenAI '/v1' base prefix."""
        base = base_url.rstrip("/")
        if base.endswith("/v1"):
            if path.startswith("/v1/"):
                return base + path[3:]
            # Native Ollama paths live at the API root, not below /v1.
            base = base[:-3]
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

    def create_stream_state(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """Create per-request state for adapters translating non-SSE streams."""
        return {}

    def translate_stream_line(
        self, line: str, state: dict[str, Any]
    ) -> list[str]:
        """Translate one line from a non-SSE upstream stream."""
        return [line] if line else [""]

    def finish_stream(self, state: dict[str, Any]) -> list[str]:
        """Emit any provider-specific final stream markers."""
        return []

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
