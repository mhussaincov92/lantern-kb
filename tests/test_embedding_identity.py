"""Tests for stable provider-aware persistent embedding identities."""

import unittest

import embedding_identity


class EmbeddingIdentityTests(unittest.TestCase):
    def test_identity_is_stable_for_equivalent_endpoint_spellings(self):
        first = embedding_identity.build_embedding_identity(
            "openai_compatible",
            "HTTPS://Embed.Example:443/v1/embeddings/",
            "text-embedding-model",
        )
        second = embedding_identity.build_embedding_identity(
            "OPENAI_COMPATIBLE",
            "https://embed.example/v1/embeddings",
            "text-embedding-model",
        )
        self.assertEqual(first, second)

    def test_identity_changes_for_adapter_endpoint_or_model(self):
        baseline = embedding_identity.build_embedding_identity(
            "ollama_native", "http://127.0.0.1:11434/api/embed", "same-model"
        )
        self.assertNotEqual(
            baseline,
            embedding_identity.build_embedding_identity(
                "openai_compatible",
                "http://127.0.0.1:11434/v1/embeddings",
                "same-model",
            ),
        )
        self.assertNotEqual(
            baseline,
            embedding_identity.build_embedding_identity(
                "ollama_native",
                "http://other-host:11434/api/embed",
                "same-model",
            ),
        )
        self.assertNotEqual(
            baseline,
            embedding_identity.build_embedding_identity(
                "ollama_native", "http://127.0.0.1:11434/api/embed", "other-model"
            ),
        )

    def test_identity_does_not_expose_endpoint_credentials_or_query_values(self):
        identity = embedding_identity.build_embedding_identity(
            "openai_compatible",
            "https://user:password@embed.example/v1/embeddings?api_key=secret#fragment",
            "remote-model",
        )
        self.assertTrue(identity.startswith("v1:openai_compatible:"))
        for secret in ("user", "password", "secret", "embed.example", "remote-model"):
            self.assertNotIn(secret, identity)

    def test_endpoint_canonicalisation_rejects_invalid_urls(self):
        for endpoint in ("", "/api/embed", "ftp://embed.example/api/embed"):
            with self.subTest(endpoint=endpoint):
                with self.assertRaises(ValueError):
                    embedding_identity.canonical_endpoint_url(endpoint)


if __name__ == "__main__":
    unittest.main()
