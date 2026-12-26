"""Reranking adapter contract for ranked retrieval candidate sets."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any


class RerankingAdapter:
    """Reorder existing retrieval candidates for one query.

    Candidate sets map retriever names (for example, semantic and lexical)
    to ranked sequences. Implementations must return a list of candidate
    mappings and preserve the logical passage identity fields:
    document_id, chunk_number, start_offset, and end_offset.
    """

    adapter_id = "base"
    display_name = "Base reranking adapter"

    def rerank(
        self,
        query: str,
        candidate_sets: Mapping[str, Sequence[Mapping[str, Any]]],
        *,
        limit: int,
        rrf_constant: int,
    ) -> list[dict[str, Any]]:
        raise NotImplementedError("Reranking adapters must implement rerank().")


__all__ = ["RerankingAdapter"]
