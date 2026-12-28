"""Regression tests for cancellable upstream HTTP streaming."""

import asyncio
import json
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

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
        self.request = request
        return httpx.Response(
            self.status_code,
            stream=self.stream,
            request=request,
        )

    async def aclose(self) -> None:
        return None


async def _collect(generator):
    return [part async for part in generator]


def _json_stream_response(status_code: int, payload, request, headers=None):
    body = json.dumps(payload).encode("utf-8")
    response_headers = {"Content-Length": str(len(body)), "Content-Encoding": "identity"}
    response_headers.update(headers or {})
    return httpx.Response(
        status_code,
        headers=response_headers,
        stream=_BytesStream(body),
        request=request,
    )


class UpstreamStreamingTests(unittest.TestCase):
    def test_chat_limit_holds_slot_until_stream_finishes(self):
        async def run():
            started = asyncio.Event()
            release = asyncio.Event()
            calls = 0
            payload = (
                b'data: {"choices":[{"delta":{"content":"ok"}}]}\n\n'
                b"data: [DONE]\n\n"
            )

            class GatedStream(httpx.AsyncByteStream):
                def __init__(self, should_wait):
                    self.should_wait = should_wait

                async def __aiter__(self):
                    if self.should_wait:
                        started.set()
                        await release.wait()
                    yield payload

                async def aclose(self):
                    return None

            class MultiResponseTransport(httpx.AsyncBaseTransport):
                async def handle_async_request(self, request):
                    nonlocal calls
                    calls += 1
                    return httpx.Response(
                        200,
                        stream=GatedStream(should_wait=(calls == 1)),
                        request=request,
                    )

                async def aclose(self):
                    return None

            async with httpx.AsyncClient(
                transport=MultiResponseTransport()
            ) as upstream:
                kb.app.state.ollama_client = upstream
                inbound = httpx.ASGITransport(app=kb.app)
                with patch.object(kb, "MAX_CONCURRENT_CHATS", 1), patch.object(
                    kb, "retrieve_async", new=AsyncMock(return_value=("", None))
                ), patch.object(kb, "OLLAMA_URL", "http://ollama.test"):
                    async with httpx.AsyncClient(
                        transport=inbound, base_url="http://proxy.test"
                    ) as client:
                        request_body = {
                            "model": "example-model",
                            "stream": True,
                            "messages": [{"role": "user", "content": "hello"}],
                        }
                        first = asyncio.create_task(
                            client.post("/v1/chat/completions", json=request_body)
                        )
                        await asyncio.wait_for(started.wait(), timeout=1.0)
                        second = asyncio.create_task(
                            client.post("/v1/chat/completions", json=request_body)
                        )
                        await asyncio.sleep(0.05)

                        # The first response is still streaming, so the second
                        # chat must not start another upstream request.
                        self.assertEqual(calls, 1)

                        release.set()
                        first_response, second_response = await asyncio.wait_for(
                            asyncio.gather(first, second), timeout=3.0
                        )

            self.assertEqual(first_response.status_code, 200)
            self.assertEqual(second_response.status_code, 200)
            self.assertEqual(calls, 2)

        asyncio.run(run())

    def test_chat_limit_releases_slot_when_client_cancels_stream(self):
        async def run():
            started = asyncio.Event()
            closed = asyncio.Event()
            payload = b"data: [DONE]\n\n"

            class CancellableStream(httpx.AsyncByteStream):
                def __init__(self, should_block):
                    self.should_block = should_block

                async def __aiter__(self):
                    if self.should_block:
                        started.set()
                        await asyncio.Event().wait()
                    yield payload

                async def aclose(self):
                    closed.set()

            class MultiResponseTransport(httpx.AsyncBaseTransport):
                def __init__(self):
                    self.calls = 0

                async def handle_async_request(self, request):
                    self.calls += 1
                    return httpx.Response(
                        200,
                        stream=CancellableStream(should_block=(self.calls == 1)),
                        request=request,
                    )

                async def aclose(self):
                    return None

            transport = MultiResponseTransport()
            async with httpx.AsyncClient(transport=transport) as upstream:
                kb.app.state.ollama_client = upstream
                inbound = httpx.ASGITransport(app=kb.app)
                with patch.object(kb, "MAX_CONCURRENT_CHATS", 1), patch.object(
                    kb, "retrieve_async", new=AsyncMock(return_value=("", None))
                ), patch.object(kb, "OLLAMA_URL", "http://ollama.test"):
                    async with httpx.AsyncClient(
                        transport=inbound, base_url="http://proxy.test"
                    ) as client:
                        request_body = {
                            "model": "example-model",
                            "stream": True,
                            "messages": [{"role": "user", "content": "hello"}],
                        }
                        first = asyncio.create_task(
                            client.post("/v1/chat/completions", json=request_body)
                        )
                        await asyncio.wait_for(started.wait(), timeout=1.0)
                        first.cancel()
                        with self.assertRaises(asyncio.CancelledError):
                            await first
                        await asyncio.wait_for(closed.wait(), timeout=1.0)

                        second = await asyncio.wait_for(
                            client.post("/v1/chat/completions", json=request_body),
                            timeout=2.0,
                        )

            self.assertEqual(second.status_code, 200)
            self.assertEqual(transport.calls, 2)

        asyncio.run(run())

    def test_chat_route_preserves_standard_model_ids_and_multimodal_messages(self):
        async def run():
            raw = b'data: {"choices":[{"delta":{"content":"ok"}}]}\n\ndata: [DONE]\n\n'
            stream = _BytesStream(raw)
            transport = _SingleResponseTransport(200, stream)
            async with httpx.AsyncClient(transport=transport) as upstream:
                kb.app.state.ollama_client = upstream
                inbound = httpx.ASGITransport(app=kb.app)
                with patch.object(kb, "retrieve_async", new=AsyncMock(return_value=("Reference excerpt [Source: notes.txt, section 2]", 4))), patch.object(
                    kb, "OLLAMA_URL", "http://ollama.test"
                ), patch.object(
                    kb, "CHAT_COMPLETIONS_URL", "http://compatible.test/v1/chat/completions"
                ), patch.object(kb, "UPSTREAM_API_KEY", "test-token"):
                    async with httpx.AsyncClient(transport=inbound, base_url="http://proxy.test") as client:
                        response = await client.post(
                            "/v1/chat/completions",
                            json={
                                "model": "example-model",
                                "stream": True,
                                "messages": [
                                    {
                                        "role": "user",
                                        "content": [
                                            {"type": "text", "text": "Describe this"},
                                            {
                                                "type": "image_url",
                                                "image_url": {"url": "data:image/jpeg;base64,AAAA"},
                                            },
                                        ],
                                    }
                                ],
                            },
                        )
                self.assertEqual(response.status_code, 200)
                self.assertIn("text/event-stream", response.headers["content-type"])
                self.assertEqual(response.text, raw.decode().replace("\r\n", "\n"))
                sent = json.loads(transport.request.content)
                self.assertEqual(sent["model"], "example-model")
                self.assertEqual(str(transport.request.url), "http://compatible.test/v1/chat/completions")
                self.assertEqual(transport.request.headers["authorization"], "Bearer test-token")
                self.assertEqual(sent["messages"][0]["role"], "system")
                self.assertIn("Reference excerpt", sent["messages"][0]["content"])
                self.assertEqual(sent["messages"][1]["role"], "user")
                self.assertEqual(
                    sent["messages"][1]["content"],
                    [
                        {"type": "text", "text": "Describe this"},
                        {
                            "type": "image_url",
                            "image_url": {"url": "data:image/jpeg;base64,AAAA"},
                        },
                    ],
                )
                self.assertTrue(stream.closed)

        asyncio.run(run())

    def test_chat_route_keeps_non_streaming_response_compatible(self):
        async def run():
            response_body = b'{"id":"chatcmpl-test","choices":[{"message":{"role":"assistant","content":"ok"}}]}'
            stream = _BytesStream(response_body)
            transport = _SingleResponseTransport(200, stream)
            async with httpx.AsyncClient(transport=transport) as upstream:
                kb.app.state.ollama_client = upstream
                inbound = httpx.ASGITransport(app=kb.app)
                with patch.object(kb, "retrieve_async", new=AsyncMock(return_value=("", None))), patch.object(
                    kb, "OLLAMA_URL", "http://ollama.test"
                ):
                    async with httpx.AsyncClient(transport=inbound, base_url="http://proxy.test") as client:
                        response = await client.post(
                            "/v1/chat/completions",
                            json={
                                "model": "example-model-kb",
                                "stream": False,
                                "reasoning_effort": "none",
                                "messages": [{"role": "user", "content": "hello"}],
                            },
                        )
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["id"], "chatcmpl-test")
                sent = json.loads(transport.request.content)
                self.assertEqual(sent["model"], "example-model")
                self.assertFalse(sent["stream"])
                self.assertEqual(sent["reasoning_effort"], "none")
                self.assertTrue(stream.closed)

        asyncio.run(run())

    def test_chat_without_model_or_fallback_returns_actionable_400(self):
        async def run():
            transport = _SingleResponseTransport(200, _BytesStream(b"{}"))
            async with httpx.AsyncClient(transport=transport) as upstream:
                kb.app.state.ollama_client = upstream
                inbound = httpx.ASGITransport(app=kb.app)
                retrieval = AsyncMock(return_value=("", None))
                with patch.object(kb, "DEFAULT_MODEL", ""), patch.object(
                    kb, "retrieve_async", new=retrieval
                ):
                    async with httpx.AsyncClient(
                        transport=inbound, base_url="http://proxy.test"
                    ) as client:
                        response = await client.post(
                            "/v1/chat/completions",
                            json={
                                "stream": False,
                                "messages": [{"role": "user", "content": "hello"}],
                            },
                        )
            self.assertEqual(response.status_code, 400)
            self.assertIn("no upstream.default_model fallback", response.json()["detail"])
            retrieval.assert_not_awaited()
            self.assertFalse(hasattr(transport, "request"))

        asyncio.run(run())

    def test_chat_uses_configured_model_fallback_when_client_omits_model(self):
        async def run():
            response_body = b'{"id":"chatcmpl-test","choices":[{"message":{"role":"assistant","content":"ok"}}]}'
            transport = _SingleResponseTransport(200, _BytesStream(response_body))
            async with httpx.AsyncClient(transport=transport) as upstream:
                kb.app.state.ollama_client = upstream
                inbound = httpx.ASGITransport(app=kb.app)
                with patch.object(kb, "DEFAULT_MODEL", "configured-fallback"), patch.object(
                    kb, "retrieve_async", new=AsyncMock(return_value=("", None))
                ), patch.object(
                    kb, "CHAT_COMPLETIONS_URL", "http://compatible.test/v1/chat/completions"
                ):
                    async with httpx.AsyncClient(
                        transport=inbound, base_url="http://proxy.test"
                    ) as client:
                        response = await client.post(
                            "/v1/chat/completions",
                            json={
                                "stream": False,
                                "messages": [{"role": "user", "content": "hello"}],
                            },
                        )
            self.assertEqual(response.status_code, 200)
            sent = json.loads(transport.request.content)
            self.assertEqual(sent["model"], "configured-fallback")

        asyncio.run(run())

    def test_nonstream_success_response_is_bounded_before_json_parsing(self):
        async def run():
            class UnreadableStream(httpx.AsyncByteStream):
                def __init__(self):
                    self.closed = False

                async def __aiter__(self):
                    raise AssertionError("oversized non-streaming response must not be read")
                    yield b"unreachable"

                async def aclose(self):
                    self.closed = True

            stream = UnreadableStream()

            class OversizedTransport(httpx.AsyncBaseTransport):
                async def handle_async_request(self, request):
                    return httpx.Response(
                        200,
                        headers={
                            "Content-Length": str(kb.MAX_NONSTREAM_CHAT_RESPONSE_BYTES + 1),
                            "Content-Encoding": "identity",
                        },
                        stream=stream,
                        request=request,
                    )

                async def aclose(self):
                    return None

            async with httpx.AsyncClient(transport=OversizedTransport()) as upstream:
                kb.app.state.ollama_client = upstream
                inbound = httpx.ASGITransport(app=kb.app)
                with patch.object(
                    kb, "retrieve_async", new=AsyncMock(return_value=("", None))
                ), patch.object(kb, "OLLAMA_URL", "http://ollama.test"):
                    async with httpx.AsyncClient(
                        transport=inbound, base_url="http://proxy.test"
                    ) as client:
                        response = await client.post(
                            "/v1/chat/completions",
                            json={
                                "model": "example-model",
                                "stream": False,
                                "messages": [{"role": "user", "content": "hello"}],
                            },
                        )

            self.assertEqual(response.status_code, 502)
            self.assertIn(
                "Upstream chat response exceeds", response.json()["detail"]
            )
            self.assertTrue(stream.closed)

        asyncio.run(run())

    def test_nonstream_upstream_error_is_closed_without_reading_body(self):
        async def run():
            class UnreadableErrorStream(httpx.AsyncByteStream):
                def __init__(self):
                    self.closed = False

                async def __aiter__(self):
                    raise AssertionError("non-streaming error response body must not be read")
                    yield b"unreachable"

                async def aclose(self):
                    self.closed = True

            stream = UnreadableErrorStream()
            transport = _SingleResponseTransport(503, stream)
            async with httpx.AsyncClient(transport=transport) as upstream:
                kb.app.state.ollama_client = upstream
                inbound = httpx.ASGITransport(app=kb.app)
                with patch.object(
                    kb, "retrieve_async", new=AsyncMock(return_value=("", None))
                ), patch.object(kb, "OLLAMA_URL", "http://ollama.test"):
                    async with httpx.AsyncClient(
                        transport=inbound, base_url="http://proxy.test"
                    ) as client:
                        response = await client.post(
                            "/v1/chat/completions",
                            json={
                                "model": "example-model",
                                "stream": False,
                                "messages": [{"role": "user", "content": "hello"}],
                            },
                        )

            self.assertEqual(response.status_code, 502)
            self.assertEqual(
                response.json()["detail"], "Upstream returned HTTP 503."
            )
            self.assertTrue(stream.closed)

        asyncio.run(run())

    def test_model_list_is_cached_for_configured_ttl(self):
        async def run():
            calls = []

            class ModelTransport(httpx.AsyncBaseTransport):
                async def handle_async_request(self, request):
                    calls.append(request.url.path)
                    return _json_stream_response(
                        200,
                        {"models": [{"name": "qwen:test"}, {"name": "nomic-embed-text"}]},
                        request,
                    )

                async def aclose(self):
                    return None

            async with httpx.AsyncClient(transport=ModelTransport()) as upstream:
                state = SimpleNamespace(
                    ollama_client=upstream,
                    models_cache=None,
                    models_cache_lock=asyncio.Lock(),
                )
                request = SimpleNamespace(app=SimpleNamespace(state=state))
                with patch.object(kb, "OLLAMA_URL", "http://ollama.test"), patch.object(
                    kb, "MODEL_LIST_CACHE_TTL", 10.0
                ):
                    first = await kb.list_models(request)
                    second = await kb.list_models(request)
            self.assertEqual(len(calls), 1)
            self.assertEqual(first, second)
            self.assertEqual(first["data"][0]["id"], "qwen:test")
            self.assertTrue(first["data"][0]["cached"])
            self.assertTrue(first["data"][0]["loaded"])
            self.assertEqual(len(first["data"]), 1)

        asyncio.run(run())

    def test_model_list_supports_openai_compatible_data_array(self):
        async def run():
            class CompatibleTransport(httpx.AsyncBaseTransport):
                async def handle_async_request(self, request):
                    self.request = request
                    return _json_stream_response(
                        200,
                        {"data": [{"id": "provider-model"}, {"id": "nomic-embed-text"}]},
                        request,
                    )

                async def aclose(self):
                    return None

            async with httpx.AsyncClient(transport=CompatibleTransport()) as upstream:
                state = SimpleNamespace(
                    ollama_client=upstream,
                    models_cache=None,
                    models_cache_lock=asyncio.Lock(),
                )
                request = SimpleNamespace(app=SimpleNamespace(state=state))
                with patch.object(
                    kb, "MODEL_LIST_URL", "http://compatible.test/v1/models"
                ), patch.object(kb, "UPSTREAM_API_KEY", "model-token"):
                    result = await kb.list_models(request)
            self.assertEqual(
                [item["id"] for item in result["data"]],
                ["provider-model"],
            )
            self.assertEqual(
                upstream._transport.request.headers["authorization"],
                "Bearer model-token",
            )
            self.assertEqual(
                upstream._transport.request.headers["accept-encoding"],
                "identity",
            )

        asyncio.run(run())

    def test_model_list_serves_stale_cache_when_ollama_is_unavailable(self):
        async def run():
            calls = []

            class OfflineTransport(httpx.AsyncBaseTransport):
                async def handle_async_request(self, request):
                    calls.append(request.url.path)
                    return httpx.Response(503, text="temporarily unavailable", request=request)

                async def aclose(self):
                    return None

            async with httpx.AsyncClient(transport=OfflineTransport()) as upstream:
                state = SimpleNamespace(
                    ollama_client=upstream,
                    models_cache=(0.0, ("previous-model",)),
                    models_cache_lock=asyncio.Lock(),
                )
                request = SimpleNamespace(app=SimpleNamespace(state=state))
                with patch.object(kb, "OLLAMA_URL", "http://ollama.test"), patch.object(
                    kb, "MODEL_LIST_CACHE_TTL", 10.0
                ):
                    result = await kb.list_models(request)
                    second = await kb.list_models(request)
            self.assertEqual(len(calls), 1)
            self.assertEqual(result, second)
            self.assertEqual(result["data"][0]["id"], "previous-model")

        asyncio.run(run())

    def test_model_list_recovers_after_ollama_returns(self):
        async def run():
            class OfflineTransport(httpx.AsyncBaseTransport):
                async def handle_async_request(self, request):
                    return httpx.Response(503, text="offline", request=request)

                async def aclose(self):
                    return None

            class OnlineTransport(httpx.AsyncBaseTransport):
                async def handle_async_request(self, request):
                    return _json_stream_response(
                        200, {"models": [{"name": "recovered-model"}]}, request
                    )

                async def aclose(self):
                    return None

            state = SimpleNamespace(
                ollama_client=None,
                models_cache=(0.0, ("previous-model",)),
                models_cache_lock=asyncio.Lock(),
            )
            request = SimpleNamespace(app=SimpleNamespace(state=state))
            with patch.object(kb, "OLLAMA_URL", "http://ollama.test"), patch.object(
                kb, "MODEL_LIST_CACHE_TTL", 10.0
            ):
                async with httpx.AsyncClient(transport=OfflineTransport()) as offline:
                    state.ollama_client = offline
                    stale = await kb.list_models(request)
                self.assertEqual(stale["data"][0]["id"], "previous-model")
                state.models_cache = (0.0, state.models_cache[1])
                async with httpx.AsyncClient(transport=OnlineTransport()) as online:
                    state.ollama_client = online
                    recovered = await kb.list_models(request)
            self.assertEqual(recovered["data"][0]["id"], "recovered-model")

        asyncio.run(run())

    def test_model_list_returns_empty_catalogue_without_inventing_fallbacks(self):
        async def run():
            calls = []

            class EmptyTransport(httpx.AsyncBaseTransport):
                async def handle_async_request(self, request):
                    calls.append(request.url.path)
                    return _json_stream_response(200, {"models": []}, request)

                async def aclose(self):
                    return None

            async with httpx.AsyncClient(transport=EmptyTransport()) as upstream:
                state = SimpleNamespace(
                    ollama_client=upstream,
                    models_cache=None,
                    models_cache_lock=asyncio.Lock(),
                )
                request = SimpleNamespace(app=SimpleNamespace(state=state))
                with patch.object(kb, "OLLAMA_URL", "http://ollama.test"), patch.object(
                    kb, "MODEL_LIST_CACHE_TTL", 10.0
                ):
                    first = await kb.list_models(request)
                    second = await kb.list_models(request)

            self.assertEqual(first, {"object": "list", "data": []})
            self.assertEqual(second, first)
            self.assertEqual(len(calls), 1)
            self.assertEqual(state.models_cache[1], ())

        asyncio.run(run())

    def test_bounded_upstream_json_reader_checks_actual_streamed_bytes(self):
        async def run():
            class ChunkedStream(httpx.AsyncByteStream):
                def __init__(self):
                    self.closed = False
                    self.chunks = 0

                async def __aiter__(self):
                    for chunk in (b"1234", b"5678", b"90"):
                        self.chunks += 1
                        yield chunk

                async def aclose(self):
                    self.closed = True

            stream = ChunkedStream()

            class ChunkedTransport(httpx.AsyncBaseTransport):
                async def handle_async_request(self, request):
                    return httpx.Response(
                        200,
                        headers={"Content-Encoding": "identity"},
                        stream=stream,
                        request=request,
                    )

                async def aclose(self):
                    return None

            async with httpx.AsyncClient(transport=ChunkedTransport()) as client:
                async with client.stream("GET", "http://provider.test/models") as response:
                    with self.assertRaisesRegex(ValueError, "7-byte response limit"):
                        await kb._read_bounded_upstream_json_response(
                            response, 7, "Test JSON"
                        )

            self.assertEqual(stream.chunks, 2)
            self.assertTrue(stream.closed)

        asyncio.run(run())

    def test_model_list_oversized_response_is_closed_before_body_read(self):
        async def run():
            class UnreadableStream(httpx.AsyncByteStream):
                def __init__(self):
                    self.closed = False

                async def __aiter__(self):
                    raise AssertionError("oversized model catalogue body must not be read")
                    yield b"unreachable"

                async def aclose(self):
                    self.closed = True

            stream = UnreadableStream()

            class OversizedTransport(httpx.AsyncBaseTransport):
                async def handle_async_request(self, request):
                    self.request = request
                    return httpx.Response(
                        200,
                        headers={
                            "Content-Length": str(kb.MAX_MODEL_LIST_RESPONSE_BYTES + 1),
                            "Content-Encoding": "identity",
                        },
                        stream=stream,
                        request=request,
                    )

                async def aclose(self):
                    return None

            async with httpx.AsyncClient(transport=OversizedTransport()) as upstream:
                state = SimpleNamespace(
                    ollama_client=upstream,
                    models_cache=None,
                    models_cache_lock=asyncio.Lock(),
                )
                request = SimpleNamespace(app=SimpleNamespace(state=state))
                with patch.object(kb, "OLLAMA_URL", "http://ollama.test"):
                    with self.assertRaises(kb.HTTPException) as raised:
                        await kb.list_models(request)

            self.assertEqual(raised.exception.status_code, 502)
            self.assertTrue(stream.closed)

        asyncio.run(run())

    def test_model_list_failure_without_successful_cache_returns_502(self):
        async def run():
            class OfflineTransport(httpx.AsyncBaseTransport):
                async def handle_async_request(self, request):
                    return httpx.Response(503, text="offline", request=request)

                async def aclose(self):
                    return None

            async with httpx.AsyncClient(transport=OfflineTransport()) as upstream:
                state = SimpleNamespace(
                    ollama_client=upstream,
                    models_cache=None,
                    models_cache_lock=asyncio.Lock(),
                )
                request = SimpleNamespace(app=SimpleNamespace(state=state))
                with patch.object(kb, "OLLAMA_URL", "http://ollama.test"):
                    with self.assertRaises(kb.HTTPException) as raised:
                        await kb.list_models(request)

            self.assertEqual(raised.exception.status_code, 502)
            self.assertEqual(
                raised.exception.detail,
                "Could not retrieve the upstream model catalogue.",
            )
            self.assertIsNone(state.models_cache)

        asyncio.run(run())

    def test_client_credentials_receive_separate_model_catalogues(self):
        async def run():
            class PerClientTransport(httpx.AsyncBaseTransport):
                async def handle_async_request(self, request):
                    token = request.headers["authorization"]
                    model = "account-a-model" if token == "Bearer key-a" else "account-b-model"
                    return _json_stream_response(
                        200, {"data": [{"id": model}]}, request
                    )

                async def aclose(self):
                    return None

            async with httpx.AsyncClient(transport=PerClientTransport()) as upstream:
                state = SimpleNamespace(
                    ollama_client=upstream,
                    models_cache=(0.0, ("shared-stale-model",)),
                    models_cache_lock=asyncio.Lock(),
                )
                app = SimpleNamespace(state=state)
                request_a = SimpleNamespace(
                    app=app, headers={"authorization": "Bearer key-a"}
                )
                request_b = SimpleNamespace(
                    app=app, headers={"authorization": "Bearer key-b"}
                )
                with patch.object(kb, "MODEL_LIST_URL", "https://provider.test/v1/models"), patch.object(
                    kb, "UPSTREAM_API_KEY", ""
                ), patch.object(kb, "PROXY_API_KEY", ""):
                    result_a = await kb.list_models(request_a)
                    result_b = await kb.list_models(request_b)

            self.assertEqual([m["id"] for m in result_a["data"]], ["account-a-model"])
            self.assertEqual([m["id"] for m in result_b["data"]], ["account-b-model"])
            self.assertEqual(state.models_cache, (0.0, ("shared-stale-model",)))

        asyncio.run(run())

    def test_model_list_uses_configured_timeout(self):
        async def run():
            class CaptureTimeoutTransport(httpx.AsyncBaseTransport):
                async def handle_async_request(self, request):
                    self.timeout = request.extensions["timeout"]
                    return _json_stream_response(
                        200, {"data": [{"id": "confirmed-model"}]}, request
                    )

                async def aclose(self):
                    return None

            transport = CaptureTimeoutTransport()
            async with httpx.AsyncClient(transport=transport) as upstream:
                state = SimpleNamespace(
                    ollama_client=upstream,
                    models_cache=None,
                    models_cache_lock=asyncio.Lock(),
                )
                request = SimpleNamespace(app=SimpleNamespace(state=state))
                with patch.object(kb, "MODEL_LIST_URL", "https://provider.test/v1/models"), patch.object(
                    kb, "MODEL_LIST_TIMEOUT", 17.0
                ):
                    result = await kb.list_models(request)

            self.assertEqual(result["data"][0]["id"], "confirmed-model")
            self.assertEqual(transport.timeout["read"], 17.0)
            self.assertEqual(transport.timeout["connect"], 17.0)

        asyncio.run(run())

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

    def test_upstream_http_error_becomes_openai_sse_error_without_reading_body(self):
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
            self.assertIn("Upstream returned HTTP 503.", result)
            self.assertNotIn("model unavailable", result)
            self.assertTrue(result.endswith("data: [DONE]\n\n"))
            self.assertTrue(stream.closed)

        asyncio.run(run())

    def test_large_upstream_error_body_is_closed_without_iteration(self):
        async def run():
            class UnreadableErrorStream(httpx.AsyncByteStream):
                def __init__(self):
                    self.closed = False

                async def __aiter__(self):
                    raise AssertionError("error response body must not be read")
                    yield b"unreachable"

                async def aclose(self):
                    self.closed = True

            stream = UnreadableErrorStream()
            transport = _SingleResponseTransport(502, stream)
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

            self.assertIn('"status": 502', result)
            self.assertIn("Upstream returned HTTP 502.", result)
            self.assertTrue(result.endswith("data: [DONE]\n\n"))
            self.assertTrue(stream.closed)

        asyncio.run(run())

    def test_async_query_embedding_returns_valid_vector(self):
        async def run():
            class EmbeddingTransport(httpx.AsyncBaseTransport):
                async def handle_async_request(self, request):
                    self.request = request
                    body = json.dumps({"embedding": [3.0, 4.0, 0.0]}).encode()
                    self.stream = _BytesStream(body)
                    return httpx.Response(
                        200,
                        headers={"Content-Length": str(len(body))},
                        stream=self.stream,
                        request=request,
                    )

                async def aclose(self):
                    return None

            transport = EmbeddingTransport()
            async with httpx.AsyncClient(transport=transport) as client:
                with patch.object(kb, "OLLAMA_URL", "http://ollama.test"):
                    vector = await kb.embed_text_async("test query", client)
            self.assertEqual(vector.tolist(), [3.0, 4.0, 0.0])
            self.assertEqual(transport.request.headers["accept-encoding"], "identity")

        asyncio.run(run())

    def test_sync_embedding_response_size_limit_is_checked_before_body_read(self):
        response = MagicMock()
        response.headers = {
            "Content-Length": str(kb.MAX_EMBEDDING_RESPONSE_BYTES + 1)
        }

        with self.assertRaisesRegex(ValueError, "exceeds"):
            kb._read_requests_embedding_response(response)

        response.iter_content.assert_not_called()

    def test_async_embedding_response_size_limit_closes_without_reading_body(self):
        async def run():
            class UnreadableStream(httpx.AsyncByteStream):
                def __init__(self):
                    self.closed = False

                async def __aiter__(self):
                    raise AssertionError("oversized embedding response must not be read")
                    yield b"unreachable"

                async def aclose(self):
                    self.closed = True

            stream = UnreadableStream()

            class OversizedTransport(httpx.AsyncBaseTransport):
                async def handle_async_request(self, request):
                    return httpx.Response(
                        200,
                        headers={
                            "Content-Length": str(kb.MAX_EMBEDDING_RESPONSE_BYTES + 1),
                            "Content-Encoding": "identity",
                        },
                        stream=stream,
                        request=request,
                    )

                async def aclose(self):
                    return None

            async with httpx.AsyncClient(transport=OversizedTransport()) as client:
                with patch.object(kb, "OLLAMA_URL", "http://ollama.test"):
                    with self.assertRaisesRegex(ValueError, "exceeds"):
                        await kb.embed_text_async("test query", client)

            self.assertTrue(stream.closed)

        asyncio.run(run())

    def test_async_embedding_rejects_excessive_vector_dimension(self):
        async def run():
            class OversizedVectorTransport(httpx.AsyncBaseTransport):
                async def handle_async_request(self, request):
                    body = json.dumps(
                        {
                            "embedding": [1.0]
                            * (kb.MAX_EMBEDDING_DIMENSION + 1)
                        }
                    ).encode()
                    self.stream = _BytesStream(body)
                    return httpx.Response(
                        200,
                        headers={"Content-Length": str(len(body))},
                        stream=self.stream,
                        request=request,
                    )

                async def aclose(self):
                    return None

            async with httpx.AsyncClient(
                transport=OversizedVectorTransport()
            ) as client:
                with patch.object(kb, "OLLAMA_URL", "http://ollama.test"):
                    with self.assertRaisesRegex(ValueError, "dimension exceeds"):
                        await kb.embed_text_async("test query", client)

        asyncio.run(run())

    def test_async_embedding_rejects_compressed_response_before_reading(self):
        async def run():
            class UnreadableStream(httpx.AsyncByteStream):
                def __init__(self):
                    self.closed = False

                async def __aiter__(self):
                    raise AssertionError("compressed embedding response must not be read")
                    yield b"unreachable"

                async def aclose(self):
                    self.closed = True

            stream = UnreadableStream()

            class CompressedTransport(httpx.AsyncBaseTransport):
                async def handle_async_request(self, request):
                    return httpx.Response(
                        200,
                        headers={"Content-Encoding": "gzip"},
                        stream=stream,
                        request=request,
                    )

                async def aclose(self):
                    return None

            async with httpx.AsyncClient(transport=CompressedTransport()) as client:
                with patch.object(kb, "OLLAMA_URL", "http://ollama.test"):
                    with self.assertRaisesRegex(ValueError, "identity encoding"):
                        await kb.embed_text_async("test query", client)

            self.assertTrue(stream.closed)

        asyncio.run(run())

    def test_async_query_embedding_cancels_and_closes_upstream(self):
        async def run():
            stream = _BlockingStream()
            transport = _SingleResponseTransport(200, stream)
            async with httpx.AsyncClient(transport=transport) as client:
                with patch.object(kb, "OLLAMA_URL", "http://ollama.test"):
                    task = asyncio.create_task(kb.embed_text_async("test query", client))
                    await asyncio.wait_for(stream.started.wait(), timeout=1.0)
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await task
                    await asyncio.wait_for(stream.closed.wait(), timeout=1.0)

        asyncio.run(run())

    def test_configured_read_timeout_ends_stalled_upstream_stream(self):
        async def run():
            async def handle(reader, writer):
                try:
                    await reader.readuntil(b"\r\n\r\n")
                    writer.write(
                        b"HTTP/1.1 200 OK\r\n"
                        b"Content-Type: text/event-stream\r\n"
                        b"Transfer-Encoding: chunked\r\n"
                        b"Connection: close\r\n\r\n"
                    )
                    await writer.drain()
                    await asyncio.sleep(0.2)
                    writer.write(b"1\r\nx\r\n")
                    await writer.drain()
                except ConnectionError:
                    pass
                finally:
                    writer.close()
                    try:
                        await writer.wait_closed()
                    except ConnectionError:
                        pass

            server = await asyncio.start_server(handle, "127.0.0.1", 0)
            port = server.sockets[0].getsockname()[1]
            try:
                timeout = httpx.Timeout(connect=1.0, read=0.05, write=1.0, pool=1.0)
                async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
                    result = "".join(
                        await _collect(
                            kb.stream_ollama_chat(
                                client,
                                f"http://127.0.0.1:{port}/v1/chat/completions",
                                {"stream": True},
                            )
                        )
                    )
                self.assertIn('"error"', result)
                self.assertTrue(result.endswith("data: [DONE]\n\n"))
            finally:
                server.close()
                await server.wait_closed()

        asyncio.run(run())

    def test_lifespan_closes_async_client_and_recreates_sync_sessions(self):
        async def run():
            application = SimpleNamespace(state=SimpleNamespace())
            with patch.object(kb, "initialise_database"), patch.object(
                kb, "rebuild_and_publish_cache"
            ), patch.object(kb, "OLLAMA_READ_TIMEOUT", 0.125), patch.object(
                kb, "AUTO_SCAN_ENABLED", False
            ):
                async with kb.app_lifespan(application):
                    client = application.state.ollama_client
                    self.assertFalse(client.is_closed)
                    self.assertEqual(client.timeout.read, 0.125)
                    old_session = kb.get_http_session()
                    self.assertFalse(old_session._lantern_kb_closed)

                self.assertTrue(client.is_closed)
                self.assertTrue(old_session._lantern_kb_closed)

                replacement = kb.get_http_session()
                self.assertIsNot(replacement, old_session)
                self.assertFalse(replacement._lantern_kb_closed)

                # A second lifespan owns and closes the replacement session.
                async with kb.app_lifespan(application):
                    second_client = application.state.ollama_client
                    self.assertFalse(second_client.is_closed)
                self.assertTrue(second_client.is_closed)
                self.assertTrue(replacement._lantern_kb_closed)
                self.assertTrue(kb._shutdown_event.is_set())

        asyncio.run(run())

    def test_reindex_does_not_build_cache_after_shutdown_starts(self):
        kb._shutdown_event.clear()
        self.assertFalse(kb._ingest_lock.locked())

        def import_then_signal_shutdown(force=False):
            kb._shutdown_event.set()
            return {"status": "imported"}

        try:
            with patch.object(kb, "import_documents", side_effect=import_then_signal_shutdown), patch.object(
                kb, "rebuild_and_publish_cache"
            ) as rebuild:
                with self.assertRaises(kb.ServiceShuttingDown):
                    kb.reindex()
                rebuild.assert_not_called()
            self.assertFalse(kb._ingest_lock.locked())
        finally:
            kb._shutdown_event.clear()

    def test_cache_build_refuses_to_start_during_shutdown(self):
        kb._shutdown_event.set()
        try:
            with patch.object(kb, "connect_db") as connect:
                with self.assertRaises(kb.ServiceShuttingDown):
                    kb.rebuild_and_publish_cache()
                connect.assert_not_called()
        finally:
            kb._shutdown_event.clear()

    def test_document_embedding_uses_separate_connect_and_read_timeouts(self):
        response = MagicMock()
        response.headers = {}
        response.iter_content.return_value = iter([b'{"embedding":[1.0,0.0]}'])
        session = MagicMock()
        session.post.return_value = response
        kb._shutdown_event.clear()
        try:
            with patch.object(kb, "get_http_session", return_value=session):
                vector = kb.embed_text("document chunk")
            self.assertEqual(vector.tolist(), [1.0, 0.0])
            response.close.assert_called_once_with()
            session.post.assert_called_once_with(
                kb.EMBEDDING_ADAPTER.embedding_url(kb.EMBEDDING_BASE_URL),
                json={"model": kb.EMBED_MODEL, "prompt": "document chunk"},
                headers={"Accept-Encoding": "identity"},
                stream=True,
                timeout=(kb.OLLAMA_CONNECT_TIMEOUT, kb.DOCUMENT_EMBED_READ_TIMEOUT),
            )
        finally:
            kb._shutdown_event.clear()

    def test_document_embedding_stops_when_shutdown_is_signalled(self):
        response = MagicMock()
        response.json.return_value = {"embedding": [1.0, 0.0]}
        session = MagicMock()

        def complete_then_signal_shutdown(*args, **kwargs):
            kb._shutdown_event.set()
            return response

        session.post.side_effect = complete_then_signal_shutdown
        kb._shutdown_event.clear()
        try:
            with patch.object(kb, "get_http_session", return_value=session):
                with self.assertRaises(kb.ServiceShuttingDown):
                    kb.embed_text("document chunk")
            session.post.assert_called_once()
        finally:
            kb._shutdown_event.clear()

    def test_lifespan_waits_to_close_session_until_active_embedding_returns(self):
        async def run():
            application = SimpleNamespace(state=SimpleNamespace())
            request_started = threading.Event()
            release_request = threading.Event()
            session = kb.get_http_session()

            def blocking_post(*args, **kwargs):
                request_started.set()
                release_request.wait(timeout=3.0)
                response = MagicMock()
                response.json.return_value = {"embedding": [1.0, 0.0]}
                return response

            with patch.object(kb, "initialise_database"), patch.object(
                kb, "rebuild_and_publish_cache"
            ), patch.object(session, "post", side_effect=blocking_post), patch.object(
                kb, "get_http_session", return_value=session
            ), patch.object(kb, "AUTO_SCAN_ENABLED", False):
                async with kb.app_lifespan(application):
                    worker = asyncio.create_task(
                        asyncio.to_thread(kb.embed_text, "active document chunk")
                    )
                    self.assertTrue(
                        await asyncio.to_thread(request_started.wait, 1.0)
                    )

                # Shutdown has been signalled, but the in-flight session is
                # deliberately left open until its worker has returned.
                self.assertFalse(session._lantern_kb_closed)
                release_request.set()
                with self.assertRaises(kb.ServiceShuttingDown):
                    await worker
                self.assertTrue(session._lantern_kb_closed)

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
