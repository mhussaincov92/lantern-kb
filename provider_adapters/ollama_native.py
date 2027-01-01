"""Native Ollama REST adapter.

This is deliberately distinct from Ollama's OpenAI-compatible chat endpoint.
Chat uses /api/chat (NDJSON streaming); the companion embedding and
model-discovery pipelines own their respective endpoints through their own
adapter registries.
"""

from __future__ import annotations

import base64
import copy
import json
import time
import uuid
from collections.abc import Mapping
from typing import Any

from .base import ProviderAdapter


class OllamaNativeAdapter(ProviderAdapter):
    """Translate the public OpenAI Chat Completions contract to Ollama /api/chat."""

    adapter_id = "ollama_native"
    display_name = "Ollama native REST API"
    upstream_chat_protocol = "ollama-native-chat"
    chat_completions_path = "/api/chat"
    multimodal_image_formats = ("image/png", "image/jpeg")
    stream_format = "ndjson"

    @staticmethod
    def _endpoint_url(base_url: str, path: str) -> str:
        # Native Ollama endpoints live at the API root, not under /v1.
        base = base_url.rstrip("/")
        if base.endswith("/v1"):
            base = base[:-3]
        return base + path

    def build_auth_headers(self, api_key: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {api_key}"} if api_key else {}

    @staticmethod
    def _decode_data_image(url: str) -> tuple[str, str]:
        if not isinstance(url, str) or not url.startswith("data:"):
            raise ValueError(
                "The native Ollama adapter accepts inline data-URI images only; "
                "remote image URLs must be supplied as inline image data."
            )
        try:
            metadata, encoded = url.split(",", 1)
            media_type = metadata[5:].split(";", 1)[0].strip().lower()
            if ";base64" not in metadata.lower():
                raise ValueError("image data URI must use base64 encoding")
            if media_type not in {"image/png", "image/jpeg"}:
                raise ValueError(
                    "Native Ollama chat accepts PNG and JPEG image content."
                )
            decoded = base64.b64decode(encoded, validate=True)
        except (ValueError, TypeError) as exc:
            raise ValueError(f"Invalid inline image data URI: {exc}") from exc
        if not decoded:
            raise ValueError("Inline image data URI is empty.")
        return media_type, base64.b64encode(decoded).decode("ascii")

    @staticmethod
    def _tool_call_for_native(call: Mapping[str, Any]) -> dict[str, Any]:
        result = copy.deepcopy(dict(call))
        function = result.get("function")
        if isinstance(function, dict):
            arguments = function.get("arguments")
            if isinstance(arguments, str):
                try:
                    function["arguments"] = json.loads(arguments)
                except json.JSONDecodeError as exc:
                    raise ValueError(
                        "OpenAI tool-call arguments must contain valid JSON."
                    ) from exc
        # Ollama native tool calls do not require OpenAI's id/type wrapper.
        result.pop("id", None)
        result.pop("type", None)
        return result

    def _prepare_messages(self, messages: list[Any]) -> list[dict[str, Any]]:
        prepared: list[dict[str, Any]] = []
        tool_names_by_id: dict[str, str] = {}
        for raw_message in messages:
            if not isinstance(raw_message, Mapping):
                raise ValueError("Each chat message must be an object.")
            message = copy.deepcopy(dict(raw_message))
            role = message.get("role")
            if role == "developer":
                # Ollama's native message roles use system/user/assistant/tool.
                message["role"] = "system"

            content = message.get("content", "")
            raw_images = message.get("images", [])
            if raw_images is None:
                raw_images = []
            if not isinstance(raw_images, list) or any(
                not isinstance(image, str) or not image.strip()
                for image in raw_images
            ):
                raise ValueError("Native Ollama message images must be base64 strings.")
            native_images = list(raw_images)

            if isinstance(content, list):
                text_parts: list[str] = []
                for part in content:
                    if not isinstance(part, Mapping):
                        raise ValueError("Message content parts must be objects.")
                    part_type = part.get("type")
                    if part_type in {"text", "input_text"}:
                        text_value = part.get("text")
                        if not isinstance(text_value, str):
                            raise ValueError("Text content parts must contain string text.")
                        text_parts.append(text_value)
                    elif part_type in {"image_url", "input_image"}:
                        image_value = part.get("image_url", part.get("image"))
                        if isinstance(image_value, Mapping):
                            image_value = image_value.get("url")
                        _media_type, encoded = self._decode_data_image(image_value)
                        native_images.append(encoded)
                    else:
                        raise ValueError(
                            f"Native Ollama chat does not support content part '{part_type}'."
                        )
                message["content"] = "".join(text_parts)
            elif not isinstance(content, str):
                raise ValueError("Chat message content must be text or content parts.")

            if native_images:
                message["images"] = native_images
            else:
                message.pop("images", None)

            tool_calls = message.get("tool_calls")
            if isinstance(tool_calls, list):
                native_tool_calls = []
                for call in tool_calls:
                    if not isinstance(call, Mapping):
                        raise ValueError("Assistant tool calls must be objects.")
                    function = call.get("function")
                    function_name = (
                        str(function.get("name") or "")
                        if isinstance(function, Mapping) else ""
                    )
                    call_id = str(call.get("id") or "")
                    if call_id and function_name:
                        tool_names_by_id[call_id] = function_name
                    native_tool_calls.append(self._tool_call_for_native(call))
                message["tool_calls"] = native_tool_calls

            # Native Ollama uses tool_name instead of OpenAI's tool_call_id.
            if message.get("role") == "tool":
                tool_name = message.get("name")
                if not tool_name:
                    tool_call_id = str(message.get("tool_call_id") or "")
                    tool_name = tool_names_by_id.get(tool_call_id)
                if not tool_name:
                    raise ValueError(
                        "Native Ollama tool result messages require a matching tool call "
                        "so the provider tool name can be determined."
                    )
                message["tool_name"] = str(tool_name)
            message.pop("tool_call_id", None)
            prepared.append(message)
        return prepared

    def prepare_chat_payload(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        if not isinstance(payload.get("messages"), list):
            raise ValueError("OpenAI-compatible chat requests require a messages array.")

        stream_value = payload.get("stream", True)
        if not isinstance(stream_value, bool):
            raise ValueError("The chat 'stream' value must be a boolean.")
        native: dict[str, Any] = {
            "model": payload.get("model"),
            "messages": self._prepare_messages(payload["messages"]),
            "stream": stream_value,
        }

        # Keep caller-supplied Ollama options and map common OpenAI generation
        # settings into Ollama's native options object.
        raw_options = payload.get("options")
        if raw_options is None:
            options: dict[str, Any] = {}
        elif isinstance(raw_options, Mapping):
            options = copy.deepcopy(dict(raw_options))
        else:
            raise ValueError("The native Ollama 'options' value must be an object.")
        option_names = (
            "temperature", "top_p", "top_k", "min_p", "seed", "stop",
            "repeat_penalty", "num_ctx", "num_predict", "num_gpu", "num_thread",
        )
        for name in option_names:
            if name in payload and name not in options:
                options[name] = payload[name]

        max_tokens = payload.get("max_completion_tokens")
        if max_tokens is None:
            max_tokens = payload.get("max_tokens")
        if max_tokens is not None:
            if isinstance(max_tokens, bool) or not isinstance(max_tokens, int):
                raise ValueError("max_tokens must be an integer.")
            options["num_predict"] = max_tokens
        if options:
            native["options"] = options

        response_format = payload.get("response_format")
        if isinstance(response_format, Mapping):
            format_type = response_format.get("type")
            if format_type == "json":
                native["format"] = "json"
            elif format_type == "json_schema":
                schema_config = response_format.get("json_schema")
                if not isinstance(schema_config, Mapping):
                    raise ValueError("response_format.json_schema must be an object.")
                schema = schema_config.get("schema")
                if not isinstance(schema, Mapping):
                    raise ValueError("response_format.json_schema.schema must be an object.")
                native["format"] = copy.deepcopy(dict(schema))

        tools = payload.get("tools")
        tool_choice = payload.get("tool_choice")
        if tool_choice in (None, "auto"):
            if isinstance(tools, list):
                native["tools"] = copy.deepcopy(tools)
        elif tool_choice == "none":
            # Explicitly suppress provider tools for this completion.
            pass
        else:
            raise ValueError(
                "Native Ollama chat does not support forced OpenAI tool_choice values."
            )
        # Default thinking off, but honour explicit native/OpenAI controls.
        if "think" in payload:
            think_value = payload["think"]
        elif isinstance(payload.get("reasoning"), Mapping):
            think_value = payload["reasoning"].get("effort", False)
        elif "reasoning_effort" in payload:
            think_value = payload["reasoning_effort"]
        else:
            think_value = False
        if isinstance(think_value, str) and think_value.strip().casefold() == "none":
            think_value = False
        native["think"] = copy.deepcopy(think_value)

        for name in ("keep_alive", "raw"):
            if name in payload:
                native[name] = copy.deepcopy(payload[name])
        return native

    def append_images_to_message(
        self,
        messages: list[Any],
        message_index: int,
        image_assets: list[tuple[str, bytes]],
    ) -> tuple[list[Any], int]:
        if not 0 <= message_index < len(messages):
            return messages, 0
        source_message = messages[message_index]
        if not isinstance(source_message, Mapping) or source_message.get("role") != "user":
            return messages, 0

        encoded_images = [
            base64.b64encode(data).decode("ascii")
            for media_type, data in image_assets
            if media_type in self.multimodal_image_formats
        ]
        if not encoded_images:
            return messages, 0

        updated = list(messages)
        new_message = copy.deepcopy(dict(source_message))
        existing = new_message.get("images", [])
        if not isinstance(existing, list):
            existing = []
        new_message["images"] = list(existing) + encoded_images
        updated[message_index] = new_message
        return updated, len(encoded_images)

    @staticmethod
    def _finish_reason(done_reason: Any, has_tool_calls: bool = False) -> str:
        if has_tool_calls:
            return "tool_calls"
        reason = str(done_reason or "stop").lower()
        return "length" if reason in {"length", "max_tokens", "limit"} else "stop"

    @staticmethod
    def _normalise_tool_calls(tool_calls: Any) -> list[dict[str, Any]]:
        if not isinstance(tool_calls, list):
            return []
        normalized: list[dict[str, Any]] = []
        for call in tool_calls:
            if not isinstance(call, Mapping):
                continue
            function = call.get("function")
            if not isinstance(function, Mapping):
                continue
            arguments = function.get("arguments", {})
            if not isinstance(arguments, str):
                arguments = json.dumps(arguments, ensure_ascii=False, separators=(",", ":"))
            normalized.append({
                "id": str(call.get("id") or f"call_{uuid.uuid4().hex[:24]}"),
                "type": "function",
                "function": {
                    "name": str(function.get("name") or ""),
                    "arguments": arguments,
                },
            })
        return normalized

    def normalise_chat_response(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        message = payload.get("message")
        if not isinstance(message, Mapping):
            raise ValueError("Native Ollama chat response is missing its message object.")
        normalized_message = {
            "role": str(message.get("role") or "assistant"),
            "content": message.get("content") or "",
        }
        tool_calls = self._normalise_tool_calls(message.get("tool_calls"))
        if tool_calls:
            normalized_message["tool_calls"] = tool_calls

        prompt_tokens = int(payload.get("prompt_eval_count") or 0)
        completion_tokens = int(payload.get("eval_count") or 0)
        response: dict[str, Any] = {
            "id": f"chatcmpl-{uuid.uuid4().hex}",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": str(payload.get("model") or ""),
            "choices": [{
                "index": 0,
                "message": normalized_message,
                "finish_reason": self._finish_reason(
                    payload.get("done_reason"), bool(tool_calls)
                ),
            }],
            "usage": {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": prompt_tokens + completion_tokens,
            },
        }
        return response

    def create_stream_state(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "id": f"chatcmpl-{uuid.uuid4().hex}",
            "created": int(time.time()),
            "model": str(payload.get("model") or ""),
            "role_sent": False,
            "done": False,
            "has_tool_calls": False,
            "tool_call_ids": {},
            "include_usage": bool(
                (payload.get("stream_options") or {}).get("include_usage", False)
                if isinstance(payload.get("stream_options"), Mapping)
                else False
            ),
        }

    @staticmethod
    def _sse_chunk(state: Mapping[str, Any], delta: dict[str, Any], finish_reason=None) -> str:
        chunk = {
            "id": state["id"],
            "object": "chat.completion.chunk",
            "created": state["created"],
            "model": state["model"],
            "choices": [{
                "index": 0,
                "delta": delta,
                "finish_reason": finish_reason,
            }],
        }
        return "data: " + json.dumps(chunk, ensure_ascii=False, separators=(",", ":"))

    def translate_stream_line(
        self, line: str, state: dict[str, Any]
    ) -> list[str]:
        if not line.strip():
            return []
        try:
            payload = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError("Native Ollama stream returned invalid JSON.") from exc
        if not isinstance(payload, Mapping):
            raise ValueError("Native Ollama stream event must be a JSON object.")
        if payload.get("error"):
            raise ValueError("Native Ollama reported an upstream streaming error.")

        message = payload.get("message")
        message = message if isinstance(message, Mapping) else {}
        delta: dict[str, Any] = {}
        if not state["role_sent"]:
            delta["role"] = "assistant"
            state["role_sent"] = True
        content = message.get("content")
        if isinstance(content, str) and content:
            delta["content"] = content

        raw_tool_calls = message.get("tool_calls")
        if isinstance(raw_tool_calls, list) and raw_tool_calls:
            state["has_tool_calls"] = True
            tool_deltas = []
            for index, call in enumerate(raw_tool_calls):
                if not isinstance(call, Mapping):
                    continue
                function = call.get("function")
                if not isinstance(function, Mapping):
                    continue
                call_id = state["tool_call_ids"].setdefault(
                    index,
                    str(call.get("id") or f"call_{uuid.uuid4().hex[:24]}"),
                )
                arguments = function.get("arguments", {})
                if not isinstance(arguments, str):
                    arguments = json.dumps(
                        arguments, ensure_ascii=False, separators=(",", ":")
                    )
                tool_delta = {
                    "index": index,
                    "id": call_id,
                    "type": "function",
                    "function": {
                        "name": str(function.get("name") or ""),
                        "arguments": arguments,
                    },
                }
                tool_deltas.append(tool_delta)
            if tool_deltas:
                delta["tool_calls"] = tool_deltas

        output: list[str] = []
        if delta:
            output.extend([self._sse_chunk(state, delta), ""])

        if payload.get("done") is True:
            finish_reason = self._finish_reason(
                payload.get("done_reason"), bool(state["has_tool_calls"])
            )
            final_delta: dict[str, Any] = {}
            final = self._sse_chunk(state, final_delta, finish_reason)
            if state.get("include_usage"):
                prompt_tokens = int(payload.get("prompt_eval_count") or 0)
                completion_tokens = int(payload.get("eval_count") or 0)
                final_payload = json.loads(final[6:])
                final_payload["usage"] = {
                    "prompt_tokens": prompt_tokens,
                    "completion_tokens": completion_tokens,
                    "total_tokens": prompt_tokens + completion_tokens,
                }
                final = "data: " + json.dumps(
                    final_payload, ensure_ascii=False, separators=(",", ":")
                )
            output.extend([final, "", "data: [DONE]", ""])
            state["done"] = True
        return output

    def finish_stream(self, state: dict[str, Any]) -> list[str]:
        if state.get("done"):
            return []
        state["done"] = True
        return ["data: [DONE]", ""]


__all__ = ["OllamaNativeAdapter"]
