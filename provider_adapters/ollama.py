"""Ollama provider adapter."""

from __future__ import annotations

from .openai_compatible import OpenAICompatibleAdapter


class OllamaAdapter(OpenAICompatibleAdapter):
    """Ollama's OpenAI-compatible chat endpoint."""

    adapter_id = "ollama"
    display_name = "Ollama (OpenAI-compatible chat)"
