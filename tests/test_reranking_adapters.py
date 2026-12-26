"""Tests for the independent reranking adapter contract and safeguards."""

import unittest
from unittest.mock import patch

import lantern_kb as kb
import reranking_adapters
import retrieval_fusion


def candidate(document_id, *, score=None, **extra):
    item = {
        "document_id": document_id,
        "chunk_number": 1,
        "start_offset": 0,
        "end_offset": 12,
    }
    if score is not None:
        item["cosine_score"] = score
    item.update(extra)
    return item


class RerankingAdapterTests(unittest.TestCase):
    def test_registry_exposes_local_reciprocal_rank_fusion(self):
        self.assertEqual(
            reranking_adapters.available_adapters(),
            ("reciprocal_rank_fusion",),
        )
        self.assertEqual(
            reranking_adapters.get_adapter("RECIPROCAL_RANK_FUSION").adapter_id,
            "reciprocal_rank_fusion",
        )

    def test_local_reranker_preserves_existing_rrf_order_and_scores(self):
        adapter = reranking_adapters.get_adapter("reciprocal_rank_fusion")
        semantic = [candidate(1, score=0.99), candidate(2, score=0.8)]
        lexical = [
            candidate(2, bm25_score=-4.2),
            candidate(3, bm25_score=-2.1),
        ]
        actual = adapter.rerank(
            "test query",
            {"semantic": semantic, "lexical": lexical},
            limit=10,
            rrf_constant=60,
        )
        expected = retrieval_fusion.reciprocal_rank_fusion(
            semantic,
            lexical,
            limit=10,
            rrf_constant=60,
        )
        self.assertEqual(actual, expected)

    def test_registration_rejects_duplicate_invalid_and_incomplete_adapters(self):
        class ExampleReranker(reranking_adapters.RerankingAdapter):
            adapter_id = "example"

            def rerank(self, query, candidate_sets, *, limit, rrf_constant):
                return []

        original = reranking_adapters._ADAPTERS.copy()
        try:
            adapter = ExampleReranker()
            reranking_adapters.register_adapter(adapter)
            self.assertIs(reranking_adapters.get_adapter("example"), adapter)
            with self.assertRaisesRegex(ValueError, "already registered"):
                reranking_adapters.register_adapter(adapter)

            class InvalidId(ExampleReranker):
                adapter_id = "not valid"

            with self.assertRaisesRegex(ValueError, "letters, digits"):
                reranking_adapters.register_adapter(InvalidId())

            class MissingMethod(reranking_adapters.RerankingAdapter):
                adapter_id = "missing"

            with self.assertRaisesRegex(TypeError, "implement rerank"):
                reranking_adapters.register_adapter(MissingMethod())
        finally:
            reranking_adapters._ADAPTERS.clear()
            reranking_adapters._ADAPTERS.update(original)

    def test_pipeline_calls_selected_adapter_with_query_and_ranked_sources(self):
        class CaptureReranker:
            adapter_id = "capture"

            def __init__(self):
                self.call = None

            def rerank(self, query, candidate_sets, *, limit, rrf_constant):
                self.call = (query, candidate_sets, limit, rrf_constant)
                return [candidate_sets["lexical"][0]]

        adapter = CaptureReranker()
        semantic = [candidate(1, score=0.9)]
        lexical = [candidate(2, bm25_score=-3.0)]
        with (
            patch.object(kb, "RERANKING_ENABLED", True),
            patch.object(kb, "ACTIVE_RERANKING_ADAPTER", adapter),
            patch.object(kb, "HYBRID_FUSED_CANDIDATE_K", 7),
            patch.object(kb, "HYBRID_RRF_CONSTANT", 41),
        ):
            ranked, name = kb._rerank_candidate_sets(
                "query text", semantic, lexical
            )

        self.assertEqual(name, "Hybrid capture")
        self.assertEqual([item["document_id"] for item in ranked], [2])
        self.assertEqual(adapter.call[0], "query text")
        self.assertIs(adapter.call[1]["semantic"], semantic)
        self.assertIs(adapter.call[1]["lexical"], lexical)
        self.assertEqual(adapter.call[2:], (7, 41))

    def test_builtin_rrf_preserves_stable_hybrid_log_label(self):
        adapter = reranking_adapters.get_adapter("reciprocal_rank_fusion")
        with (
            patch.object(kb, "RERANKING_ENABLED", True),
            patch.object(kb, "ACTIVE_RERANKING_ADAPTER", adapter),
            patch.object(kb, "HYBRID_FUSED_CANDIDATE_K", 10),
        ):
            ranked, name = kb._rerank_candidate_sets(
                "query text",
                [candidate(1, score=0.95)],
                [candidate(2, bm25_score=-2.5)],
            )

        self.assertTrue(ranked)
        self.assertEqual(name, "Hybrid RRF")

    def test_disabled_reranking_skips_adapter_and_keeps_semantic_order(self):
        class MustNotRun:
            adapter_id = "must_not_run"

            def rerank(self, *args, **kwargs):
                raise AssertionError("disabled reranking must not call the adapter")

        semantic = [candidate(2), candidate(1)]
        with (
            patch.object(kb, "RERANKING_ENABLED", False),
            patch.object(kb, "ACTIVE_RERANKING_ADAPTER", MustNotRun()),
            patch.object(kb, "HYBRID_FUSED_CANDIDATE_K", 1),
        ):
            ranked, name = kb._rerank_candidate_sets(
                "query", semantic, [candidate(3)]
            )

        self.assertEqual(name, "Semantic-only (reranking disabled)")
        self.assertEqual([item["document_id"] for item in ranked], [2])

    def test_disabled_reranking_uses_lexical_candidates_when_semantic_is_empty(self):
        with (
            patch.object(kb, "RERANKING_ENABLED", False),
            patch.object(kb, "HYBRID_FUSED_CANDIDATE_K", 5),
        ):
            ranked, _name = kb._rerank_candidate_sets(
                "query", [], [candidate(4)]
            )

        self.assertEqual([item["document_id"] for item in ranked], [4])

    def test_adapter_failure_falls_back_to_semantic_candidates(self):
        class BrokenReranker:
            adapter_id = "broken"

            def rerank(self, *args, **kwargs):
                raise RuntimeError("provider details must not escape")

        semantic = [candidate(1), candidate(2)]
        with (
            patch.object(kb, "RERANKING_ENABLED", True),
            patch.object(kb, "ACTIVE_RERANKING_ADAPTER", BrokenReranker()),
            patch.object(kb, "HYBRID_FUSED_CANDIDATE_K", 10),
        ):
            ranked, name = kb._rerank_candidate_sets(
                "query", semantic, [candidate(3)]
            )

        self.assertEqual(name, "Semantic-only (reranking fallback)")
        self.assertEqual([item["document_id"] for item in ranked], [1, 2])

    def test_adapter_cannot_invent_or_duplicate_candidate_identities(self):
        semantic = [candidate(1)]
        lexical = [candidate(2)]

        class InvalidReranker:
            adapter_id = "invalid"

            def __init__(self, result):
                self.result = result

            def rerank(self, *args, **kwargs):
                return self.result

        invalid_results = (
            [candidate(99)],
            [lexical[0], lexical[0]],
            "not-a-candidate-list",
        )
        for invalid_result in invalid_results:
            with self.subTest(invalid_result=invalid_result):
                with (
                    patch.object(kb, "RERANKING_ENABLED", True),
                    patch.object(
                        kb,
                        "ACTIVE_RERANKING_ADAPTER",
                        InvalidReranker(invalid_result),
                    ),
                    patch.object(kb, "HYBRID_FUSED_CANDIDATE_K", 10),
                ):
                    ranked, name = kb._rerank_candidate_sets(
                        "query", semantic, lexical
                    )

                self.assertEqual(name, "Semantic-only (reranking fallback)")
                self.assertEqual(
                    [item["document_id"] for item in ranked],
                    [1],
                )

    def test_capabilities_report_reranking_contract(self):
        with (
            patch.object(kb, "RERANKING_ENABLED", True),
            patch.object(kb, "RERANKING_ADAPTER_ID", "reciprocal_rank_fusion"),
            patch.object(
                kb,
                "ACTIVE_RERANKING_ADAPTER",
                reranking_adapters.get_adapter("reciprocal_rank_fusion"),
            ),
        ):
            payload = kb.service_capabilities()

        self.assertEqual(
            payload["pipelines"]["reranking"],
            {
                "enabled": True,
                "configured_adapter": "reciprocal_rank_fusion",
                "adapter": "reciprocal_rank_fusion",
                "available_adapters": ["reciprocal_rank_fusion"],
            },
        )


if __name__ == "__main__":
    unittest.main()
