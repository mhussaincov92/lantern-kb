"""Runtime validators for adapter request and response boundaries."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any


class AdapterContractViolation(ValueError):
    """An adapter returned data outside its declared pipeline contract."""


def require_json_object(value: Any, label: str) -> dict[str, Any]:
    """Require a JSON-compatible object and return a plain dictionary copy."""
    if not isinstance(value, Mapping):
        raise AdapterContractViolation(f"{label} must be a JSON object.")
    result = dict(value)
    if any(not isinstance(key, str) for key in result):
        raise AdapterContractViolation(f"{label} object keys must be strings.")
    try:
        json.dumps(result, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError, OverflowError, RecursionError) as exc:
        raise AdapterContractViolation(
            f"{label} must contain only finite JSON-compatible values."
        ) from exc
    return result


def validate_model_ids(value: Any) -> list[str]:
    """Normalise a model-discovery result to unique, non-empty model IDs."""
    if not isinstance(value, list):
        raise AdapterContractViolation(
            "Model-discovery adapters must return a list of model ID strings."
        )

    models: list[str] = []
    seen: set[str] = set()
    for index, item in enumerate(value):
        if not isinstance(item, str):
            raise AdapterContractViolation(
                f"Model-discovery result item {index} must be a string."
            )
        model_id = item.strip()
        if not model_id or any(
            ord(character) < 32 or ord(character) == 127
            for character in model_id
        ):
            raise AdapterContractViolation(
                f"Model-discovery result item {index} is empty or contains control characters."
            )
        if model_id not in seen:
            models.append(model_id)
            seen.add(model_id)
    return models


def validate_chat_request_payload(value: Any) -> dict[str, Any]:
    """Validate the minimum app-facing chat request shape after translation."""
    payload = require_json_object(value, "Chat request payload")
    model = payload.get("model")
    if not isinstance(model, str) or not model.strip():
        raise AdapterContractViolation("Chat request model must be a non-empty string.")

    messages = payload.get("messages")
    if not isinstance(messages, list):
        raise AdapterContractViolation("Chat request messages must be a list.")
    for index, message in enumerate(messages):
        if not isinstance(message, Mapping):
            raise AdapterContractViolation(
                f"Chat request message {index} must be an object."
            )
        role = message.get("role")
        if not isinstance(role, str) or not role.strip():
            raise AdapterContractViolation(
                f"Chat request message {index} must declare a non-empty role."
            )

    if not isinstance(payload.get("stream"), bool):
        raise AdapterContractViolation("Chat request stream must be a boolean.")
    return payload


def validate_chat_response_payload(value: Any) -> dict[str, Any]:
    """Validate the normalised non-streaming OpenAI Chat Completion envelope."""
    payload = require_json_object(value, "Chat completion response")
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices:
        raise AdapterContractViolation(
            "Chat completion response choices must be a non-empty list."
        )
    for index, choice in enumerate(choices):
        if not isinstance(choice, Mapping):
            raise AdapterContractViolation(
                f"Chat completion choice {index} must be an object."
            )
        message = choice.get("message")
        if not isinstance(message, Mapping):
            raise AdapterContractViolation(
                f"Chat completion choice {index} must contain a message object."
            )
        role = message.get("role")
        if not isinstance(role, str) or not role.strip():
            raise AdapterContractViolation(
                f"Chat completion choice {index} message must declare a role."
            )
        if "content" in message and message["content"] is not None and not isinstance(
            message["content"], str
        ):
            raise AdapterContractViolation(
                f"Chat completion choice {index} content must be a string or null."
            )
        tool_calls = message.get("tool_calls")
        if tool_calls is not None:
            if not isinstance(tool_calls, list):
                raise AdapterContractViolation(
                    f"Chat completion choice {index} tool_calls must be a list."
                )
            for tool_index, tool_call in enumerate(tool_calls):
                if not isinstance(tool_call, Mapping):
                    raise AdapterContractViolation(
                        f"Chat completion choice {index} tool call {tool_index} must be an object."
                    )
        if "content" not in message and not tool_calls:
            raise AdapterContractViolation(
                f"Chat completion choice {index} message must contain content or tool_calls."
            )
    return payload


def validate_stream_state(value: Any) -> dict[str, Any]:
    """Require mutable per-request mapping state for translated streams."""
    if not isinstance(value, dict):
        raise AdapterContractViolation(
            "Streaming adapters must create a dictionary stream state."
        )
    return value


def validate_stream_lines(value: Any, label: str) -> list[str]:
    """Validate adapter-produced SSE/NDJSON translation lines."""
    if not isinstance(value, (list, tuple)):
        raise AdapterContractViolation(f"{label} must return a list of strings.")
    lines: list[str] = []
    for index, line in enumerate(value):
        if not isinstance(line, str) or "\r" in line or "\n" in line:
            raise AdapterContractViolation(
                f"{label} item {index} must be one string without line breaks."
            )
        lines.append(line)
    return lines


__all__ = [
    "AdapterContractViolation",
    "require_json_object",
    "validate_chat_request_payload",
    "validate_chat_response_payload",
    "validate_model_ids",
    "validate_stream_lines",
    "validate_stream_state",
]
