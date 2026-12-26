"""OpenAI-compatible /v1/models catalogue adapter."""

from __future__ import annotations

from .base import ModelDiscoveryAdapter


class OpenAICompatibleModelDiscoveryAdapter(ModelDiscoveryAdapter):
    adapter_id = "openai_compatible"
    display_name = "OpenAI-compatible model catalogue"
    catalogue_path = "/v1/models"


__all__ = ["OpenAICompatibleModelDiscoveryAdapter"]
