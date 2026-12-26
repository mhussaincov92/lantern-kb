"""Independent reranking adapter registry."""

from __future__ import annotations

from .base import RerankingAdapter
from .reciprocal_rank_fusion import ReciprocalRankFusionAdapter


_ADAPTERS: dict[str, RerankingAdapter] = {
    "reciprocal_rank_fusion": ReciprocalRankFusionAdapter(),
}


def register_adapter(
    adapter: RerankingAdapter,
    *,
    replace: bool = False,
) -> None:
    """Register an extension reranker after validating its contract."""
    if not isinstance(adapter, RerankingAdapter):
        raise TypeError("Registered reranking adapters must inherit RerankingAdapter.")
    adapter_id = str(getattr(adapter, "adapter_id", "")).strip().casefold()
    if not adapter_id or any(
        not (character.isalnum() or character in {"_", "-"})
        for character in adapter_id
    ):
        raise ValueError("Reranking adapter IDs must use letters, digits, '_' or '-'.")
    if type(adapter).rerank is RerankingAdapter.rerank:
        raise TypeError("Reranking adapters must implement rerank().")
    if adapter_id in _ADAPTERS and not replace:
        raise ValueError(f"Reranking adapter '{adapter_id}' is already registered.")
    _ADAPTERS[adapter_id] = adapter


def available_adapters() -> tuple[str, ...]:
    return tuple(sorted(_ADAPTERS))


def get_adapter(adapter_id: str) -> RerankingAdapter:
    key = str(adapter_id).strip().casefold()
    adapter = _ADAPTERS.get(key)
    if adapter is None:
        raise ValueError(
            f"Unknown reranking adapter '{adapter_id}'. Available adapters: "
            + ", ".join(available_adapters())
            + "."
        )
    return adapter


__all__ = [
    "RerankingAdapter",
    "ReciprocalRankFusionAdapter",
    "available_adapters",
    "get_adapter",
    "register_adapter",
]
