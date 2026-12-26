"""Regression coverage for generic capabilities and optional image extensions."""

import asyncio
import base64
import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

import lantern_kb as kb


PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+nmN8AAAAASUVORK5CYII="
)


class GenericClientExtensionTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.original_database = kb.DATABASE_FILE
        self.original_cache_state = kb._cache_state
        kb.DATABASE_FILE = self.root / "knowledge.sqlite3"
        kb._cache_state = kb.CacheRuntimeState()
        kb.initialise_database()

        self.asset_hash = hashlib.sha256(PNG_BYTES).hexdigest()
        with kb.database() as db:
            db.execute(
                """
                INSERT INTO image_assets(content_hash, media_type, byte_size, data)
                VALUES (?, ?, ?, ?)
                """,
                (self.asset_hash, "image/png", len(PNG_BYTES), PNG_BYTES),
            )
            document_cursor = db.execute(
                """
                INSERT INTO documents(content_hash, filename, extracted_text)
                VALUES (?, ?, ?)
                """,
                (hashlib.sha256(b"anatomy document").hexdigest(),
                 "anatomy.docx", "[IMAGE 1] Heart diagram."),
            )
            document_id = int(document_cursor.lastrowid)
            asset_id = int(db.execute(
                "SELECT id FROM image_assets WHERE content_hash = ?",
                (self.asset_hash,),
            ).fetchone()["id"])
            db.execute(
                """
                INSERT INTO image_occurrences(
                    document_id, asset_id, source_path, source_member,
                    block_index, text_start_offset, text_end_offset,
                    location, section, alt_text, caption, context_text,
                    association_method
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    document_id, asset_id, "C:/private/anatomy.docx", "",
                    0, 0, 24, "paragraph 2", "Heart", "Heart diagram",
                    "Four chambers", "Anatomy overview", "docx-inline",
                ),
            )

    def tearDown(self):
        kb.DATABASE_FILE = self.original_database
        kb._cache_state = self.original_cache_state
        self.temporary.cleanup()

    def request(self, method, path, **kwargs):
        async def perform():
            transport = httpx.ASGITransport(app=kb.app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://lantern-kb.test"
            ) as client:
                return await client.request(method, path, **kwargs)

        with patch.object(kb, "PROXY_API_KEY", ""):
            return asyncio.run(perform())

    def test_capabilities_keep_core_generic_and_report_optional_extensions(self):
        with (
            patch.object(kb, "ASSET_API_ENABLED", False),
            patch.object(kb, "IMAGE_RETRIEVAL_ENABLED", False),
            patch.object(kb, "VISION_CAPABLE_MODELS", ()),
        ):
            response = self.request("GET", "/v1/capabilities")

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["object"], "service.capabilities")
        self.assertTrue(payload["core"]["chat_completions"]["available"])
        self.assertTrue(payload["core"]["models"]["available"])
        self.assertTrue(payload["core"]["knowledge_retrieval"]["available"])
        self.assertFalse(payload["extensions"]["assets"]["available"])
        self.assertFalse(payload["extensions"]["multimodal_retrieval"]["available"])
        self.assertIn("ollama", payload["provider_adapters"]["available_adapters"])
        self.assertIn(
            "openai_compatible",
            payload["provider_adapters"]["available_adapters"],
        )
        self.assertEqual(
            payload["provider_adapters"]["configured_adapter"],
            kb.PROVIDER_ADAPTER_ID,
        )

    def test_asset_api_is_disabled_by_default_setting_and_returns_404(self):
        with patch.object(kb, "ASSET_API_ENABLED", False):
            response = self.request("GET", f"/v1/assets/{self.asset_hash}")
        self.assertEqual(response.status_code, 404)

    def test_asset_api_serves_verified_content_with_immutable_etag(self):
        with patch.object(kb, "ASSET_API_ENABLED", True):
            response = self.request("GET", f"/v1/assets/{self.asset_hash}")
            cached = self.request(
                "GET",
                f"/v1/assets/{self.asset_hash}",
                headers={"If-None-Match": f'"{self.asset_hash}"'},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, PNG_BYTES)
        self.assertEqual(response.headers["content-type"], "image/png")
        self.assertEqual(response.headers["etag"], f'"{self.asset_hash}"')
        self.assertIn("immutable", response.headers["cache-control"])
        self.assertEqual(response.headers["x-content-type-options"], "nosniff")
        self.assertEqual(cached.status_code, 304)
        self.assertEqual(cached.headers["etag"], f'"{self.asset_hash}"')

    def test_asset_api_does_not_return_unknown_hashes(self):
        with patch.object(kb, "ASSET_API_ENABLED", True):
            response = self.request("GET", f"/v1/assets/{'0' * 64}")
        self.assertEqual(response.status_code, 404)


    def test_asset_catalogue_lists_metadata_with_bounded_pagination(self):
        with patch.object(kb, "ASSET_API_ENABLED", True):
            response = self.request("GET", "/v1/assets?limit=1&offset=0")
            invalid = self.request("GET", "/v1/assets?limit=201&offset=0")

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["object"], "list")
        self.assertEqual(payload["total"], 1)
        self.assertEqual(payload["limit"], 1)
        self.assertEqual(len(payload["data"]), 1)
        item = payload["data"][0]
        self.assertEqual(item["id"], self.asset_hash)
        self.assertEqual(item["media_type"], "image/png")
        self.assertEqual(item["occurrence_count"], 1)
        self.assertEqual(item["document_count"], 1)
        self.assertEqual(item["url"], f"/v1/assets/{self.asset_hash}")
        self.assertEqual(invalid.status_code, 422)

    def test_asset_metadata_returns_occurrence_context_without_local_paths(self):
        with patch.object(kb, "ASSET_API_ENABLED", True):
            response = self.request(
                "GET", f"/v1/assets/{self.asset_hash}/metadata"
            )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["object"], "asset.metadata")
        self.assertEqual(payload["id"], self.asset_hash)
        self.assertEqual(payload["occurrence_count"], 1)
        occurrence = payload["occurrences"][0]
        self.assertEqual(occurrence["document_filename"], "anatomy.docx")
        self.assertEqual(occurrence["section"], "Heart")
        self.assertEqual(occurrence["alt_text"], "Heart diagram")
        self.assertEqual(occurrence["caption"], "Four chambers")
        self.assertNotIn("source_path", occurrence)

    def test_explicitly_allowed_vision_model_receives_only_retrieved_image_parts(self):
        context = (
            "[Source: anatomy.docx, section 1]\n"
            "[IMAGE 1]\n"
            f"Image asset SHA-256: {self.asset_hash}\n"
            "Caption: A labelled heart diagram."
        )
        messages = [{"role": "user", "content": "What does this image show?"}]

        with (
            patch.object(kb, "IMAGE_RETRIEVAL_ENABLED", True),
            patch.object(kb, "VISION_CAPABLE_MODELS", ("vision-model",)),
            patch.object(kb, "IMAGE_MAX_PER_REQUEST", 3),
            patch.object(kb, "IMAGE_MAX_TOTAL_BYTES", 1024 * 1024),
        ):
            attached = kb._append_retrieved_images(
                messages, 0, "vision-model", context
            )

        self.assertEqual(attached, 1)
        content = messages[0]["content"]
        self.assertEqual(content[0], {
            "type": "text",
            "text": "What does this image show?",
        })
        self.assertEqual(content[1]["type"], "image_url")
        data_url = content[1]["image_url"]["url"]
        self.assertTrue(data_url.startswith("data:image/png;base64,"))
        self.assertEqual(
            base64.b64decode(data_url.split(",", 1)[1]),
            PNG_BYTES,
        )


    def test_disabling_multimodal_provider_module_preserves_text_only_client(self):
        context = f"Image asset SHA-256: {self.asset_hash}"
        messages = [{"role": "user", "content": "Describe the figure."}]
        with (
            patch.object(kb, "IMAGE_RETRIEVAL_ENABLED", True),
            patch.object(kb, "PROVIDER_MULTIMODAL_ENABLED", False),
            patch.object(kb, "VISION_CAPABLE_MODELS", ("vision-model",)),
        ):
            count = kb._append_retrieved_images(
                messages, 0, "vision-model", context
            )
        self.assertEqual(count, 0)
        self.assertEqual(
            messages,
            [{"role": "user", "content": "Describe the figure."}],
        )

    def test_unlisted_text_model_and_disabled_setting_receive_no_images(self):
        context = f"Image asset SHA-256: {self.asset_hash}"
        original = [{"role": "user", "content": "Describe the figure."}]

        with (
            patch.object(kb, "IMAGE_RETRIEVAL_ENABLED", True),
            patch.object(kb, "VISION_CAPABLE_MODELS", ("vision-model",)),
        ):
            text_model_messages = [dict(original[0])]
            text_count = kb._append_retrieved_images(
                text_model_messages, 0, "text-only-model", context
            )

        with patch.object(kb, "IMAGE_RETRIEVAL_ENABLED", False):
            disabled_messages = [dict(original[0])]
            disabled_count = kb._append_retrieved_images(
                disabled_messages, 0, "vision-model", context
            )

        self.assertEqual(text_count, 0)
        self.assertEqual(disabled_count, 0)
        self.assertEqual(text_model_messages, original)
        self.assertEqual(disabled_messages, original)


if __name__ == "__main__":
    unittest.main()
