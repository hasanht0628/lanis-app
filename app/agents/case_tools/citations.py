"""Citation guard: an agent may only cite records its tools actually returned in this run."""

from __future__ import annotations

from contextlib import suppress
from typing import Any
from uuid import UUID

from pydantic_ai.messages import ModelMessage, ModelRequest, ToolReturnPart
from pydantic_core import to_jsonable_python


def _collect_refs(value: Any, found: set[tuple[str, UUID]]) -> None:
    if isinstance(value, dict):
        if isinstance(value.get("table"), str) and value.get("id"):
            with suppress(ValueError):
                found.add((value["table"], UUID(str(value["id"]))))
        for item in value.values():
            _collect_refs(item, found)
    elif isinstance(value, list):
        for item in value:
            _collect_refs(item, found)


def retrieved_refs(messages: list[ModelMessage]) -> set[tuple[str, UUID]]:
    """Every (table, id) a tool returned in this run - the only things the agent may cite."""
    found: set[tuple[str, UUID]] = set()
    for message in messages:
        if isinstance(message, ModelRequest):
            for part in message.parts:
                if isinstance(part, ToolReturnPart):
                    _collect_refs(to_jsonable_python(part.content), found)
    return found
