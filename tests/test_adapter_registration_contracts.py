"""Shared adapter initialisation and registration contract regressions."""

import unittest

import adapter_contracts
import embedding_adapters
import model_discovery_adapters
import provider_adapters
import reranking_adapters


class SharedAdapterContractTests(unittest.TestCase):
    def test_all_builtin_registries_are_initialised_and_listed_deterministically(self):
        self.assertEqual(
            provider_adapters.available_adapters(),
            ("ollama", "ollama_native", "openai_compatible"),
        )
        self.assertEqual(
            model_discovery_adapters.available_adapters(),
            ("ollama", "ollama_native", "openai_compatible"),
        )
        self.assertEqual(
            embedding_adapters.available_adapters(),
            ("ollama_legacy", "ollama_native", "openai_compatible"),
        )
        self.assertEqual(
            reranking_adapters.available_adapters(),
            ("reciprocal_rank_fusion",),
        )
        for adapter_id in provider_adapters.available_adapters():
            self.assertIsInstance(
                provider_adapters.get_adapter(adapter_id),
                provider_adapters.ProviderAdapter,
            )
        for adapter_id in model_discovery_adapters.available_adapters():
            self.assertIsInstance(
                model_discovery_adapters.get_adapter(adapter_id),
                model_discovery_adapters.ModelDiscoveryAdapter,
            )
        for adapter_id in embedding_adapters.available_adapters():
            self.assertIsInstance(
                embedding_adapters.get_adapter(adapter_id),
                embedding_adapters.EmbeddingAdapter,
            )
        for adapter_id in reranking_adapters.available_adapters():
            self.assertIsInstance(
                reranking_adapters.get_adapter(adapter_id),
                reranking_adapters.RerankingAdapter,
            )

    def test_common_registry_uses_casefold_duplicate_and_explicit_replace_rules(self):
        class Base:
            adapter_id = "base"
            display_name = "Base test adapter"

        class First(Base):
            adapter_id = "Example"
            display_name = "First"

        class Replacement(Base):
            adapter_id = "EXAMPLE"
            display_name = "Replacement"

        contract = adapter_contracts.AdapterContract(
            pipeline="test", base_class=Base
        )
        registry = {}
        first = First()
        replacement = Replacement()
        adapter_contracts.register_adapter(registry, first, contract)
        self.assertIs(registry["example"], first)
        with self.assertRaisesRegex(ValueError, "already registered"):
            adapter_contracts.register_adapter(registry, replacement, contract)
        adapter_contracts.register_adapter(
            registry, replacement, contract, replace=True
        )
        self.assertIs(registry["example"], replacement)
        with self.assertRaisesRegex(TypeError, "replace must be a boolean"):
            adapter_contracts.register_adapter(
                registry, first, contract, replace="yes"
            )

    def test_initialisation_rejects_constructor_failures_and_wrong_classes(self):
        class Base:
            adapter_id = "base"
            display_name = "Base test adapter"

        class Broken(Base):
            adapter_id = "broken"

            def __init__(self):
                raise RuntimeError("private constructor details")

        contract = adapter_contracts.AdapterContract(
            pipeline="test", base_class=Base
        )
        with self.assertRaisesRegex(RuntimeError, "Could not initialise test adapter"):
            adapter_contracts.initialise_registry((Broken,), contract)
        with self.assertRaisesRegex(TypeError, "must be classes derived"):
            adapter_contracts.initialise_registry((str,), contract)

    def test_common_registration_rejects_bad_metadata_paths_and_missing_hooks(self):
        class Base:
            adapter_id = "base"
            display_name = "Base test adapter"
            endpoint_path = "/default"

            def execute(self):
                raise NotImplementedError

        class BadPath(Base):
            adapter_id = "bad_path"
            endpoint_path = "../unsafe"

        path_contract = adapter_contracts.AdapterContract(
            pipeline="test",
            base_class=Base,
            path_attributes=("endpoint_path",),
            required_methods=("execute",),
        )
        with self.assertRaisesRegex(ValueError, "absolute endpoint_path"):
            adapter_contracts.register_adapter({}, BadPath(), path_contract)

        class MissingHook(Base):
            adapter_id = "missing_hook"
            endpoint_path = "/execute"

        with self.assertRaisesRegex(TypeError, "must implement execute"):
            adapter_contracts.register_adapter({}, MissingHook(), path_contract)

        class MissingDisplay(Base):
            adapter_id = "missing_display"
            display_name = ""

        no_path_contract = adapter_contracts.AdapterContract(
            pipeline="test", base_class=Base
        )
        with self.assertRaisesRegex(ValueError, "non-empty display_name"):
            adapter_contracts.register_adapter(
                {}, MissingDisplay(), no_path_contract
            )

    def test_provider_contract_rejects_unsupported_streams_and_incomplete_ndjson(self):
        class BadStream(provider_adapters.ProviderAdapter):
            adapter_id = "bad_stream"
            stream_format = "websocket"

        with self.assertRaisesRegex(ValueError, "stream_format"):
            provider_adapters.register_adapter(BadStream())

        class IncompleteNDJSON(provider_adapters.ProviderAdapter):
            adapter_id = "incomplete_ndjson"
            stream_format = "ndjson"

        with self.assertRaisesRegex(TypeError, "NDJSON.*implement prepare_chat_payload"):
            provider_adapters.register_adapter(IncompleteNDJSON())

    def test_embedding_and_reranking_contracts_require_their_protocol_hooks(self):
        class IncompleteEmbedding(embedding_adapters.EmbeddingAdapter):
            adapter_id = "incomplete_embedding"
            embedding_path = "/embeddings"

            def build_payload(self, model, text):
                return {"model": model, "input": text}

        with self.assertRaisesRegex(TypeError, "must implement extract_embedding"):
            embedding_adapters.register_adapter(IncompleteEmbedding())

        class IncompleteReranker(reranking_adapters.RerankingAdapter):
            adapter_id = "incomplete_reranker"

        with self.assertRaisesRegex(TypeError, "must implement rerank"):
            reranking_adapters.register_adapter(IncompleteReranker())


if __name__ == "__main__":
    unittest.main()
