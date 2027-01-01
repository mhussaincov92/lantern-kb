"""Ollama provider adapter."""

from __future__ import annotations

from .openai_compatible import OpenAICompatibleAdapter


class OllamaAdapter(OpenAICompatibleAdapter):
    """Ollama's OpenAI-compatible chat endpoint."""

    adapter_id = "ollama"
    display_name = "Ollama (OpenAI-compatible chat)"

    def prepare_chat_payload(self, payload):
        """Default Ollama thinking-capable models to answer without reasoning.

        Explicit request-level reasoning controls remain available to callers.
        """
        prepared = super().prepare_chat_payload(payload)
        if "reasoning_effort" not in payload and "reasoning" not in payload:
            prepared["reasoning_effort"] = "none"
        return prepared
