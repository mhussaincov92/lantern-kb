"""Regression tests for deterministic offline retrieval evaluation."""

import unittest

from tools.retrieval_eval import (
    QUERIES,
    evaluate_rankings,
    ndcg_at_k,
    recall_at_k,
    reciprocal_rank,
    run_hybrid_comparison,
    run_semantic_baseline,
)


class RetrievalEvaluationTests(unittest.TestCase):
    def test_metric_helpers_use_standard_rank_definitions(self):
        ranked = ["passage-a", "passage-b", "passage-c"]
        relevant = {"passage-b", "passage-c"}

        self.assertAlmostEqual(recall_at_k(ranked, relevant, 2), 0.5)
        self.assertAlmostEqual(reciprocal_rank(ranked, relevant), 0.5)
        self.assertAlmostEqual(ndcg_at_k(ranked, relevant, 2), 0.38685280723454163)
        self.assertEqual(recall_at_k(ranked, relevant, 0), 0.0)
        self.assertEqual(reciprocal_rank(ranked, set()), 0.0)
        self.assertEqual(ndcg_at_k(ranked, set(), 5), 0.0)

    def test_evaluation_aggregates_per_query_metrics(self):
        queries = (
            {"id": "one", "relevant": ("a",)},
            {"id": "two", "relevant": ("c",)},
        )
        rankings = {"one": ["a", "b"], "two": ["b", "c"]}
        metrics = evaluate_rankings(queries, rankings)

        self.assertAlmostEqual(metrics["recall_at_5"], 1.0)
        self.assertAlmostEqual(metrics["recall_at_10"], 1.0)
        self.assertAlmostEqual(metrics["mrr"], 0.75)
        self.assertAlmostEqual(metrics["ndcg_at_5"], 0.8154648767857288)


    def test_hybrid_comparison_measures_semantic_bm25_and_rrf_without_ollama(self):
        report = run_hybrid_comparison(repeats=2)

        self.assertEqual(report["retriever"], "semantic_bm25_rrf_comparison")
        self.assertEqual(report["corpus_kind"], "synthetic_disposable_sqlite")
        self.assertEqual(report["ollama_calls"], 0)
        self.assertFalse(report["live_database_access"])
        self.assertEqual(report["index_status"], "ready")
        self.assertEqual(report["corpus_passages"], 6)
        self.assertEqual(report["labelled_queries"], len(QUERIES))

        metrics = report["metrics"]
        self.assertAlmostEqual(metrics["semantic_only"]["recall_at_5"], 1.0 / 6.0)
        self.assertAlmostEqual(metrics["lexical_only"]["recall_at_5"], 1.0)
        self.assertAlmostEqual(metrics["hybrid_rrf"]["recall_at_5"], 1.0)

        exact = report["exact_identifier_recall_at_5"]
        self.assertEqual(exact["semantic_only"], 0.0)
        self.assertEqual(exact["lexical_only"], 1.0)
        self.assertEqual(exact["hybrid_rrf"], 1.0)

        for item in report["per_query"]:
            self.assertIn(item["relevant"][0], item["hybrid_ranking"][:5], item["query_id"])
            self.assertEqual(
                len(item["hybrid_ranking"]),
                len(set(item["hybrid_ranking"])),
                item["query_id"],
            )

        for key, value in report["latency_ms"].items():
            self.assertGreaterEqual(value, 0.0, key)

    def test_semantic_only_baseline_exposes_exact_identifier_recall_gap(self):
        report = run_semantic_baseline(repeats=2)

        self.assertEqual(report["retriever"], "semantic_only")
        self.assertEqual(report["corpus_kind"], "synthetic_disposable_sqlite")
        self.assertEqual(report["ollama_calls"], 0)
        self.assertFalse(report["live_database_access"])
        self.assertEqual(report["corpus_passages"], 6)
        self.assertEqual(report["labelled_queries"], len(QUERIES))
        self.assertAlmostEqual(report["metrics"]["recall_at_5"], 1.0 / 6.0)
        self.assertAlmostEqual(report["metrics"]["recall_at_10"], 1.0)
        self.assertAlmostEqual(report["metrics"]["mrr"], 11.0 / 36.0)
        self.assertAlmostEqual(report["metrics"]["ndcg_at_5"], 1.0 / 6.0)
        self.assertEqual(report["exact_identifier_recall_at_5"], 0.0)

        by_query = {item["query_id"]: item for item in report["per_query"]}
        conceptual = by_query["concept_sqlite_retention"]
        self.assertEqual(conceptual["first_relevant_rank"], 1)
        self.assertEqual(conceptual["ranking"][0], "sqlite-retention.txt#1")

        for case in QUERIES:
            if case["kind"] != "exact_identifier":
                continue
            item = by_query[case["id"]]
            self.assertEqual(item["first_relevant_rank"], 6, case["id"])
            self.assertNotIn(case["relevant"][0], item["ranking"][:5], case["id"])

        self.assertGreaterEqual(report["latency_ms"]["p50"], 0.0)
        self.assertGreaterEqual(report["latency_ms"]["p95"], 0.0)


if __name__ == "__main__":
    unittest.main()
