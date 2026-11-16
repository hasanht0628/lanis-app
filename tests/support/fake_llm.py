"""Fake Case Assessment models (PydanticAI FunctionModel) - no API calls, no cost.

The fake behaves like the real agent: first it calls the read-only tools, then it answers with an
assessment that cites records the tools returned, recommending a chosen action.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any
from uuid import uuid4

from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_core import to_jsonable_python

TOOLS_TO_CALL = ("get_case", "get_account", "get_consumer", "get_case_holds")


def tool_records(messages: list[ModelMessage]) -> dict[str, list[dict[str, Any]]]:
    """table -> records returned by tools so far."""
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


def assessment_json(
    records: dict[str, list[dict[str, Any]]],
    *,
    action: str = "request_human_review",
    cite_unknown: bool = False,
) -> str:
    case_ref = {"table": "cases", "id": records["cases"][0]["id"]}
    account_ref = {"table": "accounts", "id": records["accounts"][0]["id"]}
    if cite_unknown:
        account_ref = {"table": "accounts", "id": str(uuid4())}
    return json.dumps(
        {
            "summary": "Synthetic case under intake review.",
            "key_facts": [
                {"statement": "The case is under intake review.", "sources": [case_ref]},
                {"statement": "The account has an opening balance.", "sources": [account_ref]},
            ],
            "missing_information": [
                {"item": "Supporting documents", "why_it_matters": "Needed to verify the debt."}
            ],
            "data_quality_issues": [
                {"description": "Balance has not been verified.", "sources": [account_ref]}
            ],
            "open_questions": ["Which documents does the client hold?"],
            "confidence": "medium",
            "recommended_action": action,
            "action_reasoning": "The records are incomplete.",
            "hold_reason": "Records incomplete." if action == "place_on_hold" else None,
        }
    )


def fake_model(
    behaviour: Callable[[int, dict[str, list[dict[str, Any]]]], str] | None = None,
    *,
    action: str = "request_human_review",
) -> tuple[FunctionModel, dict[str, int]]:
    """Returns (model, calls): calls["n"] counts answer turns (after the tool round)."""
    calls = {"n": 0, "tool_rounds": 0}

    def respond(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        records = tool_records(messages)
        if "cases" not in records:
            calls["tool_rounds"] += 1
            return ModelResponse(parts=[ToolCallPart(tool_name=t, args={}) for t in TOOLS_TO_CALL])
        calls["n"] += 1
        if behaviour is not None:
            text = behaviour(calls["n"], records)
        else:
            text = assessment_json(records, action=action)
        return ModelResponse(parts=[TextPart(text)])

    return FunctionModel(respond, model_name="fake-assessor"), calls


def raising_model(exc: Exception) -> FunctionModel:
    def respond(_messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        raise exc

    return FunctionModel(respond, model_name="fake-failing")
