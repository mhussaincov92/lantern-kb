"""Deterministic Reciprocal Rank Fusion for LanternKB retrieval.

The fusion layer consumes ranked candidate lists, not raw cosine/BM25 scores.
It merges candidates by stable logical passage identity so model-specific
chunk row IDs cannot duplicate a passage.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

MAX_FUSED_CANDIDATES = 256


def passage_key(candidate: Mapping[str, Any]) -> tuple[int, int, int, int]:
    """Return model-independent identity for one chunk span."""
    try:
        values = (
            candidate["document_id"],
            candidate["chunk_number"],
            candidate["start_offset"],
            candidate["end_offset"],
        )
    except KeyError as exc:
        raise ValueError(
            f"candidate is missing passage identity field {exc.args[0]!r}"
        ) from exc

    if any(isinstance(value, bool) or not isinstance(value, int) for value in values):
        raise ValueError("passage identity fields must be integers")
    document_id, chunk_number, start_offset, end_offset = values
    if document_id < 1 or chunk_number < 1 or start_offset < 0 or end_offset <= start_offset:
        raise ValueError("passage identity fields are outside valid ranges")
    return document_id, chunk_number, start_offset, end_offset


def _unique_ranked(
    candidates: Sequence[Mapping[str, Any]],
) -> list[tuple[tuple[int, int, int, int], Mapping[str, Any]]]:
    if isinstance(candidates, (str, bytes)):
        raise ValueError("candidate lists must contain candidate mappings")
    unique: list[tuple[tuple[int, int, int, int], Mapping[str, Any]]] = []
    seen: set[tuple[int, int, int, int]] = set()
    for candidate in candidates:
        if not isinstance(candidate, Mapping):
            raise ValueError("every candidate must be a mapping")
        key = passage_key(candidate)
        if key in seen:
            continue
        seen.add(key)
        unique.append((key, candidate))
    return unique


def reciprocal_rank_fusion(
    semantic_candidates: Sequence[Mapping[str, Any]],
    lexical_candidates: Sequence[Mapping[str, Any]],
    *,
    rrf_constant: int = 60,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """Fuse semantic and lexical ranks with standard, one-based RRF.

    RRF(d) = sum(1 / (rrf_constant + one_based_rank)).

    Each retriever contributes at most once per logical passage. Candidate
    scores from different retrievers are never compared or added directly.
    Ties are stable by document/chunk/offset identity.
    """
    if (
        isinstance(rrf_constant, bool)
        or not isinstance(rrf_constant, int)
        or rrf_constant < 1
    ):
        raise ValueError("rrf_constant must be a positive integer")
    if (
        isinstance(limit, bool)
        or not isinstance(limit, int)
        or not 1 <= limit <= MAX_FUSED_CANDIDATES
    ):
        raise ValueError(
            f"limit must be an integer between 1 and {MAX_FUSED_CANDIDATES}"
        )

    semantic = _unique_ranked(semantic_candidates)
    lexical = _unique_ranked(lexical_candidates)
    fused: dict[tuple[int, int, int, int], dict[str, Any]] = {}

    for retriever_name, ranked in (
        ("semantic", semantic),
        ("lexical", lexical),
    ):
        for rank, (key, candidate) in enumerate(ranked, start=1):
            record = fused.get(key)
            if record is None:
                record = {
                    **dict(candidate),
                    "passage_key": key,
                    "semantic_rank": None,
                    "lexical_rank": None,
                    "rrf_score": 0.0,
                }
                fused[key] = record
            elif retriever_name == "semantic":
                # Prefer cache-derived identity metadata, while retaining
                # lexical BM25 diagnostics from the other ranking list.
                for field in (
                    "chunk_id",
                    "document_id",
                    "chunk_number",
                    "start_offset",
                    "end_offset",
                    "cosine_score",
                ):
                    if field in candidate:
                        record[field] = candidate[field]
            elif "bm25_score" in candidate:
                record["bm25_score"] = candidate["bm25_score"]

            record[f"{retriever_name}_rank"] = rank
            record["rrf_score"] += 1.0 / (rrf_constant + rank)

    ordered = sorted(
        fused.values(),
        key=lambda item: (
            -float(item["rrf_score"]),
            *item["passage_key"],
        ),
    )
    selected = ordered[:limit]
    for rank, candidate in enumerate(selected, start=1):
        candidate["fused_rank"] = rank
    return selected
