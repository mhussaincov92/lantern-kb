"""Regression tests for cancellable upstream HTTP streaming."""

import asyncio
import unittest

import httpx

import lantern_kb as kb


class _BytesStream(httpx.AsyncByteStream):
    def __init__(self, payload: bytes):
        self.payload = payload
        self.closed = False

    async def __aiter__(self):
        yield self.payload

    async def aclose(self):
        self.closed = True


class _BlockingStream(httpx.AsyncByteStream):
    def __init__(self):
        self.started = asyncio.Event()
        self.closed = asyncio.Event()

    async def __aiter__(self):
        self.started.set()
        await asyncio.Event().wait()
        yield b"data: never reached\n\n"

    async def aclose(self):
        self.closed.set()


class _SingleResponseTransport(httpx.AsyncBaseTransport):
    def __init__(self, status_code: int, stream: httpx.AsyncByteStream):
        self.status_code = status_code
        self.stream = stream

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            self.status_code,
            stream=self.stream,
            request=request,
        )

    async def aclose(self) -> None:
        return None


async def _collect(generator):
    return [part async for part in generator]


class UpstreamStreamingTests(unittest.TestCase):
    def test_sse_blank_lines_and_done_marker_are_preserved(self):
        async def run():
            raw = (
                b'data: {"choices":[{"delta":{"content":"hello"}}]}\r\n'
                b"\r\n"
                b"data: [DONE]\r\n\r\n"
            )
            stream = _BytesStream(raw)
            transport = _SingleResponseTransport(200, stream)
            async with httpx.AsyncClient(transport=transport) as client:
                result = "".join(
                    await _collect(
                        kb.stream_ollama_chat(
                            client,
                            "http://ollama.test/v1/chat/completions",
                            {"stream": True},
                        )
                    )
                )
            self.assertEqual(
                result,
                'data: {"choices":[{"delta":{"content":"hello"}}]}\n\n'
                "data: [DONE]\n\n",
            )
            self.assertTrue(stream.closed)

        asyncio.run(run())

    def test_upstream_http_error_becomes_openai_sse_error_and_done(self):
        async def run():
            stream = _BytesStream(b'{"error":"model unavailable"}')
            transport = _SingleResponseTransport(503, stream)
            async with httpx.AsyncClient(transport=transport) as client:
                result = "".join(
                    await _collect(
                        kb.stream_ollama_chat(
                            client,
                            "http://ollama.test/v1/chat/completions",
                            {"stream": True},
                        )
                    )
                )
            self.assertIn('"status": 503', result)
            self.assertIn("model unavailable", result)
            self.assertTrue(result.endswith("data: [DONE]\n\n"))
            self.assertTrue(stream.closed)

        asyncio.run(run())

    def test_downstream_cancellation_closes_upstream_response(self):
        async def run():
            stream = _BlockingStream()
            transport = _SingleResponseTransport(200, stream)
            async with httpx.AsyncClient(transport=transport) as client:
                task = asyncio.create_task(
                    _collect(
                        kb.stream_ollama_chat(
                            client,
                            "http://ollama.test/v1/chat/completions",
                            {"stream": True},
                        )
                    )
                )
                await asyncio.wait_for(stream.started.wait(), timeout=1.0)
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
                await asyncio.wait_for(stream.closed.wait(), timeout=1.0)

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
