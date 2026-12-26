"""Ollama provider adapter."""

from __future__ import annotations

from typing import Any, Mapping

from .openai_compatible import OpenAICompatibleAdapter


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
