"""Deterministic, offline retrieval benchmark for the current semantic-only path.

Run from the repository root with:
    uv run python tools/retrieval_eval.py

The benchmark creates a disposable SQLite database, inserts synthetic passages
and fixed vectors, and calls the current _search_cache() implementation
directly. It never reads the configured/live knowledge database and never
contacts Ollama. Later lexical-only and hybrid implementations should reuse
the same CORPUS, QUERIES and ranking metrics.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import statistics
import tempfile
import time
from pathlib import Path
from typing import Iterable, Mapping, Sequence

import numpy as np

import lantern_kb as kb
import retrieval_index as ri
from retrieval_fusion import reciprocal_rank_fusion


EVALUATION_MODEL = "lantern-retrieval-evaluation-fixture"
SOURCE_PATTERN = re.compile(
    r"^\[Source: ([^,]+), section ([0-9]+)\]$",
    flags=re.MULTILINE,
)

# One short passage per source file keeps the fixture identity transparent.
# The text and labels are invented test data, not copied from a user corpus.
CORPUS = (
    {
        "id": "sqlite-retention.txt#1",
        "filename": "sqlite-retention.txt",
        "text": (
            "SQLite is the authoritative knowledge store. Imported document "
            "text, chunk metadata, and embeddings remain available after an "
            "original source file or source folder is moved or deleted."
        ),
        "vector": (1.0, 0.0, 0.0, 0.0),
    },
    {
        "id": "wifi-device.txt#1",
        "filename": "wifi-device.txt",
        "text": (
            "The Qualcomm WCN785x Wi-Fi 7 adapter has the PCI device "
            "identifier 17cb:1107."
        ),
        "vector": (-1.0, 0.0, 0.0, 0.0),
    },
    {
        "id": "firmware-image.txt#1",
        "filename": "firmware-image.txt",
        "text": (
            "The diagnostic firmware image used by this synthetic test is "
            "named qcvss8380_pa.mbn."
        ),
        "vector": (0.0, 1.0, 0.0, 0.0),
    },
    {
        "id": "dsp-service.txt#1",
        "filename": "dsp-service.txt",
        "text": (
            "The Qualcomm DSP remote processor service is identified by "
            "qcom_q6v5_pas."
        ),
        "vector": (0.0, -1.0, 0.0, 0.0),
    },
    {
        "id": "processor-platform.txt#1",
        "filename": "processor-platform.txt",
        "text": (
            "The processor platform identifier in this synthetic hardware "
            "record is X1P42100."
        ),
        "vector": (0.0, 0.0, 1.0, 0.0),
    },
    {
        "id": "proxy-api.txt#1",
        "filename": "proxy-api.txt",
        "text": (
            "The compatible local proxy exposes POST /v1/chat/completions "
            "and GET /v1/models."
        ),
        "vector": (0.0, 0.0, 0.0, 1.0),
    },
)

# Each exact-identifier query deliberately points away from the passage that
# contains the answer. This makes the semantic-only failure reproducible and
# gives FTS5/RRF a measurable target. It is not intended to mimic Ollama's
# actual embeddings or to claim that every real query behaves this way.
QUERIES = (
    {
        "id": "concept_sqlite_retention",
        "query": "Does deleting an original document remove knowledge already imported?",
        "vector": (1.0, 0.0, 0.0, 0.0),
        "relevant": ("sqlite-retention.txt#1",),
        "kind": "conceptual",
    },
    {
        "id": "identifier_wifi_pci",
        "query": "Which WCN785x Wi-Fi PCI identifier is 17cb:1107?",
        "vector": (1.0, 0.0, 0.0, 0.0),
        "relevant": ("wifi-device.txt#1",),
        "kind": "exact_identifier",
    },
    {
        "id": "identifier_firmware",
        "query": "Find the firmware filename qcvss8380_pa.mbn.",
        "vector": (0.0, -1.0, 0.0, 0.0),
        "relevant": ("firmware-image.txt#1",),
        "kind": "exact_identifier",
    },
    {
        "id": "identifier_dsp_service",
        "query": "Where is the service qcom_q6v5_pas identified?",
        "vector": (0.0, 1.0, 0.0, 0.0),
        "relevant": ("dsp-service.txt#1",),
        "kind": "exact_identifier",
    },
    {
        "id": "identifier_processor",
        "query": "Look up platform ID X1P42100.",
        "vector": (0.0, 0.0, -1.0, 0.0),
        "relevant": ("processor-platform.txt#1",),
        "kind": "exact_identifier",
    },
    {
        "id": "identifier_api_endpoint",
        "query": "Find the POST endpoint /v1/chat/completions.",
        "vector": (0.0, 0.0, 0.0, -1.0),
        "relevant": ("proxy-api.txt#1",),
        "kind": "exact_identifier",
    },
)


def recall_at_k(ranked_ids: Sequence[str], relevant_ids: Iterable[str], k: int) -> float:
    """Fraction of labelled relevant passages present in the first k results."""
    relevant = set(relevant_ids)
    if not relevant or k <= 0:
        return 0.0
    return len(set(ranked_ids[:k]) & relevant) / len(relevant)


def reciprocal_rank(ranked_ids: Sequence[str], relevant_ids: Iterable[str]) -> float:
    """Reciprocal rank of the first relevant result, or zero for a miss."""
    relevant = set(relevant_ids)
    for position, passage_id in enumerate(ranked_ids, start=1):
        if passage_id in relevant:
            return 1.0 / position
    return 0.0


def ndcg_at_k(ranked_ids: Sequence[str], relevant_ids: Iterable[str], k: int) -> float:
    """Binary-relevance nDCG@K."""
    relevant = set(relevant_ids)
    if not relevant or k <= 0:
        return 0.0
    dcg = sum(
        1.0 / math.log2(position + 1)
        for position, passage_id in enumerate(ranked_ids[:k], start=1)
        if passage_id in relevant
    )
    ideal_count = min(len(relevant), k)
    ideal_dcg = sum(
        1.0 / math.log2(position + 1)
        for position in range(1, ideal_count + 1)
    )
    return dcg / ideal_dcg if ideal_dcg else 0.0


def evaluate_rankings(
    queries: Sequence[Mapping[str, object]],
    rankings: Mapping[str, Sequence[str]],
) -> dict[str, float]:
    """Aggregate standard metrics over a fixed labelled query set."""
    if not queries:
        raise ValueError("At least one labelled query is required.")

    recall_5 = []
    recall_10 = []
    reciprocal_ranks = []
    ndcg_5 = []
    for case in queries:
        query_id = str(case["id"])
        relevant = tuple(str(value) for value in case["relevant"])
        ranked = tuple(rankings.get(query_id, ()))
        recall_5.append(recall_at_k(ranked, relevant, 5))
        recall_10.append(recall_at_k(ranked, relevant, 10))
        reciprocal_ranks.append(reciprocal_rank(ranked, relevant))
        ndcg_5.append(ndcg_at_k(ranked, relevant, 5))

    count = float(len(queries))
    return {
        "recall_at_5": sum(recall_5) / count,
        "recall_at_10": sum(recall_10) / count,
        "mrr": sum(reciprocal_ranks) / count,
        "ndcg_at_5": sum(ndcg_5) / count,
    }


def _nearest_rank_percentile(values: Sequence[float], percentile: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, math.ceil(percentile * len(ordered)) - 1))
    return ordered[index]


def _passage_ids_from_context(context: str) -> list[str]:
    return [
        f"{filename}#{chunk_number}"
        for filename, chunk_number in SOURCE_PATTERN.findall(context)
    ]


def run_semantic_baseline(repeats: int = 5) -> dict[str, object]:
    """Run the real semantic ranking function against a temporary fixture DB."""
    if isinstance(repeats, bool) or not isinstance(repeats, int) or repeats < 1:
        raise ValueError("repeats must be a positive integer.")

    previous_database = kb.DATABASE_FILE
    previous_model = kb.EMBED_MODEL
    previous_cache_state = kb._cache_state
    shutdown_was_set = kb._shutdown_event.is_set()

    rankings: dict[str, list[str]] = {}
    per_query: list[dict[str, object]] = []
    timings_ms: list[float] = []

    try:
        with tempfile.TemporaryDirectory(prefix="lantern-retrieval-eval-") as root:
            kb.DATABASE_FILE = Path(root) / "synthetic-knowledge.sqlite3"
            kb.EMBED_MODEL = EVALUATION_MODEL
            kb._cache_state = kb.CacheRuntimeState()
            kb._shutdown_event.clear()
            kb.initialise_database()

            with kb.database() as db:
                for passage in CORPUS:
                    cursor = db.execute(
                        """
                        INSERT INTO documents (content_hash, filename, extracted_text)
                        VALUES (?, ?, ?)
                        """,
                        (
                            f"synthetic-{passage['filename']}",
                            passage["filename"],
                            passage["text"],
                        ),
                    )
                    document_id = int(cursor.lastrowid)
                    pieces = kb.split_into_chunks(str(passage["text"]))
                    if len(pieces) != 1:
                        raise RuntimeError(
                            f"Evaluation passage {passage['filename']} must remain one chunk."
                        )
                    start_offset, end_offset, _chunk_text = pieces[0]
                    vector_blob = np.asarray(passage["vector"], dtype="<f4").tobytes()
                    db.execute(
                        """
                        INSERT INTO chunks
                            (document_id, chunk_number, start_offset, end_offset,
                             embedding, embedding_model)
                        VALUES (?, 1, ?, ?, ?, ?)
                        """,
                        (
                            document_id,
                            start_offset,
                            end_offset,
                            vector_blob,
                            EVALUATION_MODEL,
                        ),
                    )

            generation = kb.rebuild_and_publish_cache(EVALUATION_MODEL)
            expected_passage_ids = {str(passage["id"]) for passage in CORPUS}
            if generation.row_count != len(expected_passage_ids):
                raise RuntimeError(
                    "The evaluation cache does not contain the expected number of passages."
                )

            for case in QUERIES:
                query_timings = []
                stable_ranking = None
                for _iteration in range(repeats):
                    started = time.perf_counter()
                    context, used_generation = kb._search_cache(
                        str(case["query"]),
                        np.asarray(case["vector"], dtype=np.float32),
                        generation,
                        top_k=10,
                        min_score=-1.01,
                    )
                    elapsed_ms = (time.perf_counter() - started) * 1000.0
                    query_timings.append(elapsed_ms)
                    timings_ms.append(elapsed_ms)
                    if used_generation != generation.generation:
                        raise RuntimeError("Semantic benchmark used an unexpected cache generation.")
                    ranked = _passage_ids_from_context(context)
                    if stable_ranking is None:
                        stable_ranking = ranked
                    elif ranked != stable_ranking:
                        raise RuntimeError(
                            f"Semantic result order is not repeatable for query {case['id']}."
                        )

                ranking = list(stable_ranking or ())
                rankings[str(case["id"])] = ranking
                relevant = tuple(str(value) for value in case["relevant"])
                relevant_set = set(relevant)
                per_query.append(
                    {
                        "query_id": str(case["id"]),
                        "kind": str(case["kind"]),
                        "ranking": ranking,
                        "relevant": list(relevant),
                        "first_relevant_rank": next(
                            (
                                index
                                for index, value in enumerate(ranking, start=1)
                                if value in relevant_set
                            ),
                            None,
                        ),
                        "latency_ms_median": statistics.median(query_timings),
                    }
                )

            metrics = evaluate_rankings(QUERIES, rankings)
            exact_cases = [case for case in QUERIES if case["kind"] == "exact_identifier"]
            exact_recall_5 = sum(
                recall_at_k(rankings[str(case["id"])], case["relevant"], 5)
                for case in exact_cases
            ) / float(len(exact_cases))

            return {
                "benchmark_version": 1,
                "retriever": "semantic_only",
                "corpus_kind": "synthetic_disposable_sqlite",
                "ollama_calls": 0,
                "live_database_access": False,
                "corpus_passages": len(CORPUS),
                "labelled_queries": len(QUERIES),
                "repeats_per_query": repeats,
                "metrics": metrics,
                "exact_identifier_recall_at_5": exact_recall_5,
                "latency_ms": {
                    "p50": statistics.median(timings_ms) if timings_ms else 0.0,
                    "p95": _nearest_rank_percentile(timings_ms, 0.95),
                },
                "per_query": per_query,
            }
    finally:
        kb.DATABASE_FILE = previous_database
        kb.EMBED_MODEL = previous_model
        kb._cache_state = previous_cache_state
        if shutdown_was_set:
            kb._shutdown_event.set()
        else:
            kb._shutdown_event.clear()



def run_hybrid_comparison(repeats: int = 5) -> dict[str, object]:
    """Compare semantic-only, BM25-only and RRF on the same disposable corpus."""
    if isinstance(repeats, bool) or not isinstance(repeats, int) or repeats < 1:
        raise ValueError("repeats must be a positive integer.")

    previous_database = kb.DATABASE_FILE
    previous_model = kb.EMBED_MODEL
    previous_cache_state = kb._cache_state
    shutdown_was_set = kb._shutdown_event.is_set()

    semantic_rankings: dict[str, list[str]] = {}
    lexical_rankings: dict[str, list[str]] = {}
    hybrid_rankings: dict[str, list[str]] = {}
    per_query: list[dict[str, object]] = []
    semantic_timings: list[float] = []
    lexical_timings: list[float] = []
    fusion_timings: list[float] = []

    try:
        with tempfile.TemporaryDirectory(prefix="lantern-hybrid-eval-") as root:
            kb.DATABASE_FILE = Path(root) / "synthetic-hybrid-knowledge.sqlite3"
            kb.EMBED_MODEL = EVALUATION_MODEL
            kb._cache_state = kb.CacheRuntimeState()
            kb._shutdown_event.clear()
            kb.initialise_database()

            with kb.database() as db:
                for passage in CORPUS:
                    cursor = db.execute(
                        """
                        INSERT INTO documents (content_hash, filename, extracted_text)
                        VALUES (?, ?, ?)
                        """,
                        (
                            f"synthetic-{passage['filename']}",
                            passage["filename"],
                            passage["text"],
                        ),
                    )
                    document_id = int(cursor.lastrowid)
                    pieces = kb.split_into_chunks(str(passage["text"]))
                    if len(pieces) != 1:
                        raise RuntimeError(
                            f"Evaluation passage {passage['filename']} must remain one chunk."
                        )
                    start_offset, end_offset, _chunk_text = pieces[0]
                    vector_blob = np.asarray(passage["vector"], dtype="<f4").tobytes()
                    db.execute(
                        """
                        INSERT INTO chunks
                            (document_id, chunk_number, start_offset, end_offset,
                             embedding, embedding_model)
                        VALUES (?, 1, ?, ?, ?, ?)
                        """,
                        (
                            document_id,
                            start_offset,
                            end_offset,
                            vector_blob,
                            EVALUATION_MODEL,
                        ),
                    )

            generation = kb.rebuild_and_publish_cache(EVALUATION_MODEL)
            if generation.row_count != len(CORPUS):
                raise RuntimeError("Hybrid evaluation cache has an unexpected row count.")

            index_result = ri.ensure_index(kb.database, EVALUATION_MODEL, batch_size=2)
            if index_result.get("status") != "ready":
                raise RuntimeError(
                    f"Hybrid evaluation FTS index failed: {index_result.get('error_category')}"
                )

            by_name: dict[str, dict[str, object]] = {}
            by_passage_key: dict[tuple[int, int, int, int], dict[str, object]] = {}
            with kb.database() as db:
                rows = db.execute(
                    """
                    SELECT c.id AS chunk_id, c.document_id, c.chunk_number,
                           c.start_offset, c.end_offset, d.filename
                    FROM chunks AS c
                    JOIN documents AS d ON d.id = c.document_id
                    WHERE c.embedding_model = ?
                    ORDER BY c.id
                    """,
                    (EVALUATION_MODEL,),
                ).fetchall()

            for row in rows:
                chunk_id = int(row["chunk_id"])
                document_id = int(row["document_id"])
                chunk_number = int(row["chunk_number"])
                start_offset = int(row["start_offset"])
                end_offset = int(row["end_offset"])
                passage = {
                    "chunk_id": chunk_id,
                    "document_id": document_id,
                    "chunk_number": chunk_number,
                    "start_offset": start_offset,
                    "end_offset": end_offset,
                    "passage_key": (
                        document_id,
                        chunk_number,
                        start_offset,
                        end_offset,
                    ),
                }
                passage_id = f"{row['filename']}#{chunk_number}"
                by_name[passage_id] = passage
                by_passage_key[passage["passage_key"]] = {
                    **passage,
                    "passage_id": passage_id,
                }

            for case in QUERIES:
                query_id = str(case["id"])
                query_timings = {"semantic": [], "lexical": [], "fusion": []}
                stable: dict[str, list[str]] | None = None
                stable_counts: dict[str, int] = {}

                for _iteration in range(repeats):
                    started = time.perf_counter()
                    semantic_context, used_generation = kb._search_cache(
                        str(case["query"]),
                        np.asarray(case["vector"], dtype=np.float32),
                        generation,
                        top_k=10,
                        min_score=-1.01,
                    )
                    query_timings["semantic"].append(
                        (time.perf_counter() - started) * 1000.0
                    )
                    if used_generation != generation.generation:
                        raise RuntimeError("Hybrid benchmark used an unexpected cache generation.")

                    semantic_ids = _passage_ids_from_context(semantic_context)
                    semantic_candidates = []
                    for passage_id in semantic_ids:
                        passage = by_name.get(passage_id)
                        if passage is None:
                            raise RuntimeError(f"Semantic result is outside fixture: {passage_id}")
                        semantic_candidates.append(dict(passage))

                    started = time.perf_counter()
                    lexical_result = ri.search_lexical_candidates(
                        kb.database,
                        EVALUATION_MODEL,
                        str(case["query"]),
                        limit=10,
                    )
                    query_timings["lexical"].append(
                        (time.perf_counter() - started) * 1000.0
                    )
                    if lexical_result.get("status") != "ready":
                        raise RuntimeError(
                            "Lexical evaluation returned a non-ready result: "
                            f"{lexical_result.get('error_category') or lexical_result.get('status')}"
                        )

                    lexical_candidates = [
                        dict(item) for item in lexical_result["candidates"]
                    ]
                    lexical_ids = []
                    for item in lexical_candidates:
                        key = (
                            int(item["document_id"]),
                            int(item["chunk_number"]),
                            int(item["start_offset"]),
                            int(item["end_offset"]),
                        )
                        passage = by_passage_key.get(key)
                        if passage is None:
                            raise RuntimeError("Lexical candidate did not map to a fixture passage.")
                        lexical_ids.append(str(passage["passage_id"]))

                    started = time.perf_counter()
                    fused = reciprocal_rank_fusion(
                        semantic_candidates,
                        lexical_candidates,
                        rrf_constant=60,
                        limit=20,
                    )[:5]
                    query_timings["fusion"].append(
                        (time.perf_counter() - started) * 1000.0
                    )
                    hybrid_ids = []
                    for item in fused:
                        key = tuple(int(value) for value in item["passage_key"])
                        passage = by_passage_key.get(key)
                        if passage is None:
                            raise RuntimeError("Fused candidate did not map to a fixture passage.")
                        hybrid_ids.append(str(passage["passage_id"]))

                    current = {
                        "semantic": semantic_ids,
                        "lexical": lexical_ids,
                        "hybrid": hybrid_ids,
                    }
                    if stable is None:
                        stable = current
                    elif current != stable:
                        raise RuntimeError(
                            f"Hybrid rankings changed across repeated evaluation for {query_id}."
                        )
                    stable_counts = {
                        "semantic_candidates": len(semantic_candidates),
                        "lexical_candidates": len(lexical_candidates),
                        "fused_candidates": len(fused),
                    }

                stable = stable or {"semantic": [], "lexical": [], "hybrid": []}
                semantic_rankings[query_id] = stable["semantic"]
                lexical_rankings[query_id] = stable["lexical"]
                hybrid_rankings[query_id] = stable["hybrid"]
                relevant = tuple(str(value) for value in case["relevant"])

                def first_rank(ranking: Sequence[str]) -> int | None:
                    return next(
                        (
                            rank
                            for rank, passage_id in enumerate(ranking, start=1)
                            if passage_id in set(relevant)
                        ),
                        None,
                    )

                per_query.append(
                    {
                        "query_id": query_id,
                        "kind": str(case["kind"]),
                        "semantic_ranking": stable["semantic"],
                        "lexical_ranking": stable["lexical"],
                        "hybrid_ranking": stable["hybrid"],
                        "relevant": list(relevant),
                        "semantic_first_relevant_rank": first_rank(stable["semantic"]),
                        "lexical_first_relevant_rank": first_rank(stable["lexical"]),
                        "hybrid_first_relevant_rank": first_rank(stable["hybrid"]),
                        **stable_counts,
                    }
                )
                semantic_timings.extend(query_timings["semantic"])
                lexical_timings.extend(query_timings["lexical"])
                fusion_timings.extend(query_timings["fusion"])

            exact_cases = [
                case for case in QUERIES if case["kind"] == "exact_identifier"
            ]

            def exact_recall(rankings: Mapping[str, Sequence[str]]) -> float:
                return sum(
                    recall_at_k(
                        rankings[str(case["id"])],
                        case["relevant"],
                        5,
                    )
                    for case in exact_cases
                ) / float(len(exact_cases))

            return {
                "benchmark_version": 2,
                "retriever": "semantic_bm25_rrf_comparison",
                "corpus_kind": "synthetic_disposable_sqlite",
                "ollama_calls": 0,
                "live_database_access": False,
                "index_status": index_result["status"],
                "corpus_passages": len(CORPUS),
                "labelled_queries": len(QUERIES),
                "repeats_per_query": repeats,
                "settings": {
                    "semantic_candidate_k": 10,
                    "lexical_candidate_k": 10,
                    "rrf_constant": 60,
                    "fused_candidate_k": 20,
                    "final_top_k": 5,
                },
                "metrics": {
                    "semantic_only": evaluate_rankings(QUERIES, semantic_rankings),
                    "lexical_only": evaluate_rankings(QUERIES, lexical_rankings),
                    "hybrid_rrf": evaluate_rankings(QUERIES, hybrid_rankings),
                },
                "exact_identifier_recall_at_5": {
                    "semantic_only": exact_recall(semantic_rankings),
                    "lexical_only": exact_recall(lexical_rankings),
                    "hybrid_rrf": exact_recall(hybrid_rankings),
                },
                "latency_ms": {
                    "semantic_p50": statistics.median(semantic_timings) if semantic_timings else 0.0,
                    "semantic_p95": _nearest_rank_percentile(semantic_timings, 0.95),
                    "lexical_p50": statistics.median(lexical_timings) if lexical_timings else 0.0,
                    "lexical_p95": _nearest_rank_percentile(lexical_timings, 0.95),
                    "fusion_p50": statistics.median(fusion_timings) if fusion_timings else 0.0,
                    "fusion_p95": _nearest_rank_percentile(fusion_timings, 0.95),
                },
                "per_query": per_query,
            }
    finally:
        kb.DATABASE_FILE = previous_database
        kb.EMBED_MODEL = previous_model
        kb._cache_state = previous_cache_state
        if shutdown_was_set:
            kb._shutdown_event.set()
        else:
            kb._shutdown_event.clear()



def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--repeats",
        type=int,
        default=5,
        help="number of repeated local ranking calls per query (default: 5)",
    )
    parser.add_argument(
        "--mode",
        choices=("semantic", "hybrid", "all"),
        default="all",
        help="which offline comparison to run (default: all)",
    )
    args = parser.parse_args()
    if args.mode == "semantic":
        report = run_semantic_baseline(args.repeats)
    elif args.mode == "hybrid":
        report = run_hybrid_comparison(args.repeats)
    else:
        report = {
            "semantic_baseline": run_semantic_baseline(args.repeats),
            "hybrid_comparison": run_hybrid_comparison(args.repeats),
        }
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
