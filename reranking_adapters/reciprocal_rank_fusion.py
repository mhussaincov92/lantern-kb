"""Local deterministic reciprocal-rank-fusion reranker."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import retrieval_fusion

from .base import RerankingAdapter


class ReciprocalRankFusionAdapter(RerankingAdapter):
    adapter_id = "reciprocal_rank_fusion"
    display_name = "Local reciprocal rank fusion"

    def rerank(
        self,
        query: str,
        candidate_sets: Mapping[str, Sequence[Mapping[str, Any]]],
        *,
        limit: int,
        rrf_constant: int,
    ) -> list[dict[str, Any]]:
        """Fuse semantic and lexical ranks without comparing raw scores."""
        if not isinstance(query, str):
            raise ValueError("Reranking query must be a string.")
        semantic = candidate_sets.get("semantic", ())
        lexical = candidate_sets.get("lexical", ())
        return retrieval_fusion.reciprocal_rank_fusion(
            semantic,
            lexical,
            rrf_constant=rrf_constant,
            limit=limit,
        )


__all__ = ["ReciprocalRankFusionAdapter"]
