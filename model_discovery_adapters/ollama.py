"""Ollama /api/tags model-catalogue adapter."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .base import ModelDiscoveryAdapter


class OllamaModelDiscoveryAdapter(ModelDiscoveryAdapter):
    adapter_id = "ollama"
    display_name = "Ollama model catalogue"
    catalogue_path = "/api/tags"

    def extract_model_ids(self, payload: Mapping[str, Any]) -> list[str]:
        entries = payload.get("models")
        if isinstance(entries, list):
            return self._clean_model_ids(entries, ("name", "model"))
        # Retain compatibility with a reverse-proxied OpenAI model endpoint.
        return super().extract_model_ids(payload)


__all__ = ["OllamaModelDiscoveryAdapter"]
