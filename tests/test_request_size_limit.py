"""Regression tests for bounded inbound chat request bodies."""

import unittest
from unittest.mock import patch

import httpx

import lantern_kb as kb


class ChunkedBody(httpx.AsyncByteStream):
    def __init__(self, chunks):
        self.chunks = chunks

    async def __aiter__(self):
        for chunk in self.chunks:
            yield chunk

    async def aclose(self):
        return None


class ChatRequestSizeLimitTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=kb.app),
            base_url="http://lantern-kb.test",
        )
        self.proxy_key_patch = patch.object(kb, "PROXY_API_KEY", "")
        self.proxy_key_patch.start()

    async def asyncTearDown(self):
        await self.client.aclose()
        self.proxy_key_patch.stop()

    async def test_declared_content_length_over_limit_returns_413(self):
        with patch.object(kb, "MAX_CHAT_REQUEST_BYTES", 32):
            response = await self.client.post(
                "/v1/chat/completions",
                content=b"x" * 33,
                headers={"content-type": "application/json"},
            )

        self.assertEqual(response.status_code, 413)
        self.assertIn("configured maximum of 32 bytes", response.json()["detail"])

    async def test_chunked_body_is_limited_even_without_content_length(self):
        stream = ChunkedBody([b"x" * 16, b"y" * 17])
        with patch.object(kb, "MAX_CHAT_REQUEST_BYTES", 32):
            response = await self.client.post(
                "/v1/chat/completions",
                content=stream,
                headers={"content-type": "application/json"},
            )

        self.assertEqual(response.status_code, 413)

    async def test_body_exactly_at_limit_reaches_json_validation(self):
        body = b"{}" + (b" " * 30)
        with patch.object(kb, "MAX_CHAT_REQUEST_BYTES", 32):
            response = await self.client.post(
                "/v1/chat/completions",
                content=body,
                headers={"content-type": "application/json"},
            )

        # It is not rejected by the size guard; the existing request-shape
        # validation then returns 400 because this JSON object has no messages.
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["detail"], "'messages' must be a list.")


if __name__ == "__main__":
    unittest.main()
