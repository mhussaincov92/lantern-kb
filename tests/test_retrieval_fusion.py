"""Pure unit tests for reciprocal-rank fusion."""

import unittest

from retrieval_fusion import passage_key, reciprocal_rank_fusion


def candidate(document_id, chunk_number=1, start=0, end=10, **extra):
    return {
        "document_id": document_id,
        "chunk_number": chunk_number,
        "start_offset": start,
        "end_offset": end,
        **extra,
    }


class ReciprocalRankFusionTests(unittest.TestCase):
    def test_combines_one_based_ranks_without_comparing_raw_scores(self):
        semantic = [
            candidate(1, cosine_score=0.99),
            candidate(2, cosine_score=0.8),
            candidate(3, cosine_score=0.7),
        ]
        lexical = [
            candidate(2, bm25_score=-9.2),
            candidate(4, bm25_score=-8.0),
            candidate(1, bm25_score=-1.0),
        ]

        fused = reciprocal_rank_fusion(
            semantic,
            lexical,
            rrf_constant=60,
            limit=10,
        )
        by_key = {item["passage_key"]: item for item in fused}
        key_a = (1, 1, 0, 10)
        key_b = (2, 1, 0, 10)

        self.assertEqual([item["passage_key"] for item in fused[:2]], [key_b, key_a])
        self.assertAlmostEqual(by_key[key_a]["rrf_score"], 1 / 61 + 1 / 63)
        self.assertAlmostEqual(by_key[key_b]["rrf_score"], 1 / 62 + 1 / 61)
        self.assertEqual(by_key[key_a]["semantic_rank"], 1)
        self.assertEqual(by_key[key_a]["lexical_rank"], 3)
        self.assertEqual(by_key[key_b]["semantic_rank"], 2)
        self.assertEqual(by_key[key_b]["lexical_rank"], 1)
        self.assertEqual([item["fused_rank"] for item in fused], list(range(1, len(fused) + 1)))
        self.assertEqual(by_key[key_a]["bm25_score"], -1.0)
        self.assertEqual(by_key[key_a]["cosine_score"], 0.99)

    def test_keeps_candidates_returned_by_only_one_retriever(self):
        fused = reciprocal_rank_fusion(
            [candidate(1)],
            [candidate(2)],
            limit=5,
        )
        self.assertEqual(
            {item["passage_key"] for item in fused},
            {(1, 1, 0, 10), (2, 1, 0, 10)},
        )
        by_key = {item["passage_key"]: item for item in fused}
        self.assertIsNone(by_key[(1, 1, 0, 10)]["lexical_rank"])
        self.assertIsNone(by_key[(2, 1, 0, 10)]["semantic_rank"])

    def test_deduplicates_each_retriever_before_assigning_ranks(self):
        fused = reciprocal_rank_fusion(
            [candidate(1), candidate(1), candidate(2)],
            [],
            limit=5,
        )
        self.assertEqual(len(fused), 2)
        by_key = {item["passage_key"]: item for item in fused}
        self.assertEqual(by_key[(1, 1, 0, 10)]["semantic_rank"], 1)
        self.assertEqual(by_key[(2, 1, 0, 10)]["semantic_rank"], 2)

    def test_ties_have_deterministic_identity_order(self):
        semantic = [candidate(2), candidate(1)]
        lexical = [candidate(1), candidate(2)]
        first = reciprocal_rank_fusion(semantic, lexical, limit=5)
        second = reciprocal_rank_fusion(semantic, lexical, limit=5)
        self.assertEqual(
            [item["passage_key"] for item in first],
            [item["passage_key"] for item in second],
        )
        self.assertEqual(
            [item["passage_key"] for item in first],
            [(1, 1, 0, 10), (2, 1, 0, 10)],
        )

    def test_limit_is_applied_after_fusion(self):
        fused = reciprocal_rank_fusion(
            [candidate(1), candidate(2), candidate(3)],
            [candidate(4), candidate(5)],
            limit=2,
        )
        self.assertEqual(len(fused), 2)

    def test_invalid_identity_and_limits_are_rejected(self):
        with self.assertRaises(ValueError):
            passage_key(
                {
                    "document_id": 0,
                    "chunk_number": 1,
                    "start_offset": 0,
                    "end_offset": 1,
                }
            )
        with self.assertRaises(ValueError):
            reciprocal_rank_fusion([], [], rrf_constant=0)
        with self.assertRaises(ValueError):
            reciprocal_rank_fusion([], [], limit=0)
        with self.assertRaises(ValueError):
            reciprocal_rank_fusion([], [candidate(1), "not-a-mapping"])


if __name__ == "__main__":
    unittest.main()
