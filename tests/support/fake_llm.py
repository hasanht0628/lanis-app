"""Helpers for fake (PydanticAI FunctionModel) case agents - no API calls, no cost."""

from __future__ import annotations

from typing import Any

from pydantic_ai.messages import ModelMessage, ModelRequest, ToolReturnPart
from pydantic_core import to_jsonable_python


def tool_records(messages: list[ModelMessage]) -> dict[str, list[dict[str, Any]]]:
    """table -> records returned by the case tools so far."""
    found: dict[str, list[dict[str, Any]]] = {}

    def walk(value: Any) -> None:
        if isinstance(value, dict):
            if "table" in value and "id" in value:
                found.setdefault(value["table"], []).append(value)
            for v in value.values():
                walk(v)
        elif isinstance(value, list):
            for v in value:
                walk(v)

    for message in messages:
        if isinstance(message, ModelRequest):
            for part in message.parts:
                if isinstance(part, ToolReturnPart):
                    walk(to_jsonable_python(part.content))
    return found
