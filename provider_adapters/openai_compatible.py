"""Generic OpenAI Chat Completions-compatible provider adapter."""

from __future__ import annotations

import base64
from typing import Any

from .base import ProviderAdapter


class OpenAICompatibleAdapter(ProviderAdapter):
    """Adapter for providers exposing the OpenAI Chat Completions contract."""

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
