"""Fake LLMs for agent tests (PydanticAI FunctionModel) - no API calls, no cost."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any
from uuid import uuid4

from pydantic_ai.messages import ModelMessage, ModelRequest, ModelResponse, TextPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

PROMPT_MARKER = "Case records (JSON):\n"


def case_records(messages: list[ModelMessage]) -> dict[str, Any]:
    """The CaseContext JSON the agent sent in its first user prompt."""
    for message in messages:
        if isinstance(message, ModelRequest):
            for part in message.parts:
                content = part.content if isinstance(part, UserPromptPart) else None
                if isinstance(content, str) and PROMPT_MARKER in content:
                    return json.loads(content.split(PROMPT_MARKER, 1)[1])
    raise AssertionError("case records not found in the prompt")


def assessment_json(records: dict[str, Any], *, cite_unknown: bool = False) -> str:
    case_ref = {"table": "cases", "id": records["case"]["id"]}
    account_ref = {"table": "accounts", "id": records["account"]["id"]}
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
            "suggested_next_steps": [
                {"action": "Request account documents.", "rationale": "None are on file."}
            ],
            "open_questions": ["Which documents does the client hold?"],
            "confidence": "medium",
        }
    )


def fake_model(
    behaviour: Callable[[int, dict[str, Any]], str] | None = None,
) -> tuple[FunctionModel, dict[str, int]]:
    """FunctionModel driven by `behaviour(call_number, records) -> response JSON`.

    Returns (model, calls) where calls["n"] counts model requests."""
    calls = {"n": 0}

    def respond(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        calls["n"] += 1
        records = case_records(messages)
        text = behaviour(calls["n"], records) if behaviour else assessment_json(records)
        return ModelResponse(parts=[TextPart(text)])

    return FunctionModel(respond, model_name="fake-assessor"), calls


def raising_model(exc: Exception) -> FunctionModel:
    def respond(_messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        raise exc

    return FunctionModel(respond, model_name="fake-failing")
