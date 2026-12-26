"""Model-catalogue adapter contract, independent from chat transport."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


class ModelDiscoveryAdapter:
    """Translate one provider's model-catalogue endpoint and response."""

    adapter_id = "base"
    display_name = "Base model-discovery adapter"
    catalogue_path = ""

    @staticmethod
    def _endpoint_url(base_url: str, path: str) -> str:
        """Join API roots without duplicating or retaining an incompatible /v1 prefix."""
        base = base_url.rstrip("/")
        if base.endswith("/v1"):
            if path.startswith("/v1/"):
                return base + path[3:]
            base = base[:-3]
        return base + path

    def model_catalogue_url(self, base_url: str) -> str:
        if not self.catalogue_path:
            raise NotImplementedError("Model-discovery adapter has no catalogue path.")
        return self._endpoint_url(base_url, self.catalogue_path)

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

    def extract_model_ids(self, payload: Mapping[str, Any]) -> list[str]:
        entries = payload.get("data")
        if not isinstance(entries, list):
            raise ValueError("Model catalogue must contain a 'data' array.")
        return self._clean_model_ids(entries, ("id",))

    def build_auth_headers(self, api_key: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {api_key}"} if api_key else {}


__all__ = ["ModelDiscoveryAdapter"]
