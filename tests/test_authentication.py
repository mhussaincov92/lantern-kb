"""Regression tests for optional proxy and upstream Bearer authentication."""

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import httpx

import lantern_kb as kb


class ProxyAuthenticationTests(unittest.TestCase):
    def test_proxy_routes_are_open_when_no_proxy_key_is_configured(self):
        async def run():
            transport = httpx.ASGITransport(app=kb.app)
            with patch.object(kb, "PROXY_API_KEY", ""):
                async with httpx.AsyncClient(
                    transport=transport, base_url="http://proxy.test"
                ) as client:
                    response = await client.get("/route-that-does-not-exist")
            self.assertEqual(response.status_code, 404)

        asyncio.run(run())

    def test_proxy_rejects_missing_and_invalid_bearer_tokens(self):
        async def run():
            transport = httpx.ASGITransport(app=kb.app)
            with patch.object(kb, "PROXY_API_KEY", "proxy-secret"):
                async with httpx.AsyncClient(
                    transport=transport, base_url="http://proxy.test"
                ) as client:
                    missing = await client.get("/route-that-does-not-exist")
                    wrong = await client.get(
                        "/route-that-does-not-exist",
                        headers={"Authorization": "Bearer wrong-secret"},
                    )
                    malformed = await client.get(
                        "/route-that-does-not-exist",
                        headers={"Authorization": "Basic proxy-secret"},
                    )
            for response in (missing, wrong, malformed):
                self.assertEqual(response.status_code, 401)
                self.assertEqual(response.headers["www-authenticate"], "Bearer")
                self.assertNotIn("proxy-secret", response.text)

        asyncio.run(run())

    def test_valid_proxy_bearer_token_passes_authentication_middleware(self):
        async def run():
            transport = httpx.ASGITransport(app=kb.app)
            with patch.object(kb, "PROXY_API_KEY", "proxy-secret"):
                async with httpx.AsyncClient(
                    transport=transport, base_url="http://proxy.test"
                ) as client:
                    response = await client.get(
                        "/route-that-does-not-exist",
                        headers={"Authorization": "bEaReR proxy-secret"},
                    )
            self.assertEqual(response.status_code, 404)

        asyncio.run(run())

    def test_server_upstream_key_takes_precedence_over_client_key(self):
        request = SimpleNamespace(headers={"authorization": "Bearer client-key"})
        with patch.object(kb, "UPSTREAM_API_KEY", "server-upstream-key"), patch.object(
            kb, "PROXY_API_KEY", ""
        ), patch.object(kb, "CHAT_COMPLETIONS_URL", "https://provider.test/v1/chat/completions"):
            self.assertEqual(
                kb._upstream_auth_headers(request, "chat"),
                {"Authorization": "Bearer server-upstream-key"},
            )

    def test_client_key_is_forwarded_to_custom_chat_endpoint_when_proxy_is_open(self):
        request = SimpleNamespace(headers={"authorization": "Bearer client-upstream-key"})
        with patch.object(kb, "UPSTREAM_API_KEY", ""), patch.object(
            kb, "PROXY_API_KEY", ""
        ), patch.object(kb, "CHAT_COMPLETIONS_URL", "https://provider.test/v1/chat/completions"):
            self.assertEqual(
                kb._upstream_auth_headers(request, "chat"),
                {"Authorization": "Bearer client-upstream-key"},
            )

    def test_client_key_is_not_forwarded_to_default_local_ollama(self):
        request = SimpleNamespace(headers={"authorization": "Bearer client-key"})
        with patch.object(kb, "UPSTREAM_API_KEY", ""), patch.object(
            kb, "PROXY_API_KEY", ""
        ), patch.object(kb, "CHAT_COMPLETIONS_URL", ""):
            self.assertIsNone(kb._upstream_auth_headers(request, "chat"))

    def test_proxy_access_key_is_never_forwarded_as_upstream_key(self):
        request = SimpleNamespace(headers={"authorization": "Bearer proxy-access-key"})
        with patch.object(kb, "UPSTREAM_API_KEY", ""), patch.object(
            kb, "PROXY_API_KEY", "proxy-access-key"
        ), patch.object(kb, "CHAT_COMPLETIONS_URL", "https://provider.test/v1/chat/completions"):
            self.assertIsNone(kb._upstream_auth_headers(request, "chat"))

    def test_model_list_client_key_only_targets_explicit_model_endpoint(self):
        request = SimpleNamespace(headers={"authorization": "Bearer per-client-key"})
        with patch.object(kb, "UPSTREAM_API_KEY", ""), patch.object(
            kb, "PROXY_API_KEY", ""
        ), patch.object(kb, "MODEL_LIST_URL", "https://provider.test/v1/models"):
            self.assertEqual(
                kb._upstream_auth_headers(request, "models"),
                {"Authorization": "Bearer per-client-key"},
            )
        with patch.object(kb, "UPSTREAM_API_KEY", ""), patch.object(
            kb, "PROXY_API_KEY", ""
        ), patch.object(kb, "MODEL_LIST_URL", ""):
            self.assertIsNone(kb._upstream_auth_headers(request, "models"))

    def test_client_scoped_model_catalogue_bypasses_shared_cache(self):
        request = SimpleNamespace(headers={"authorization": "Bearer account-key"})
        with patch.object(kb, "UPSTREAM_API_KEY", ""), patch.object(
            kb, "PROXY_API_KEY", ""
        ), patch.object(kb, "MODEL_LIST_URL", "https://provider.test/v1/models"):
            self.assertTrue(kb._uses_client_scoped_model_list(request))

    def test_shared_model_catalogue_cache_remains_for_server_key_or_local_ollama(self):
        request = SimpleNamespace(headers={"authorization": "Bearer account-key"})
        with patch.object(kb, "UPSTREAM_API_KEY", ""), patch.object(
            kb, "PROXY_API_KEY", ""
        ), patch.object(kb, "MODEL_LIST_URL", ""):
            self.assertFalse(kb._uses_client_scoped_model_list(request))
        with patch.object(kb, "UPSTREAM_API_KEY", "server-key"), patch.object(
            kb, "PROXY_API_KEY", ""
        ), patch.object(kb, "MODEL_LIST_URL", "https://provider.test/v1/models"):
            self.assertFalse(kb._uses_client_scoped_model_list(request))


if __name__ == "__main__":
    unittest.main()
