"""Native Ollama /api/tags catalogue adapter."""

from __future__ import annotations

from .ollama import OllamaModelDiscoveryAdapter


class OllamaNativeModelDiscoveryAdapter(OllamaModelDiscoveryAdapter):
    adapter_id = "ollama_native"
    display_name = "Ollama native model catalogue"


__all__ = ["OllamaNativeModelDiscoveryAdapter"]
