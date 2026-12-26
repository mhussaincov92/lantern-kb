"""Independent reranking adapter registry."""

from __future__ import annotations

from adapter_contracts import (
    AdapterContract,
    available_adapters as _available_adapters,
    get_adapter as _get_adapter,
    initialise_registry,
    register_adapter as _register_adapter,
)

from .base import RerankingAdapter
from .reciprocal_rank_fusion import ReciprocalRankFusionAdapter


_CONTRACT = AdapterContract(
    pipeline="reranking",
    base_class=RerankingAdapter,
    required_methods=("rerank",),
)
_ADAPTERS: dict[str, RerankingAdapter] = initialise_registry(
    (ReciprocalRankFusionAdapter,),
    _CONTRACT,
)


def register_adapter(
    adapter: RerankingAdapter,
    *,
    replace: bool = False,
) -> None:
    """Register an extension reranker after validating its contract."""
    _register_adapter(_ADAPTERS, adapter, _CONTRACT, replace=replace)


def available_adapters() -> tuple[str, ...]:
    return _available_adapters(_ADAPTERS)


def get_adapter(adapter_id: str) -> RerankingAdapter:
    return _get_adapter(_ADAPTERS, adapter_id, "reranking")


__all__ = [
    "RerankingAdapter",
    "ReciprocalRankFusionAdapter",
    "available_adapters",
    "get_adapter",
    "register_adapter",
]
