"""Fake Pre-demand Checklist model (PydanticAI FunctionModel) - no API calls, no cost.

Behaves like the real agent: calls the read-only tools, then answers every checklist item from the
prompt, citing records the tools returned. `statuses` overrides an item's status.
"""

from __future__ import annotations

import json
from typing import Any

from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel

from tests.support.fake_llm import tool_records

TOOLS = ("get_case", "get_account", "get_consumer", "get_compliance_checks")


def _checklist(messages: list[ModelMessage]) -> list[dict[str, Any]]:
    for message in messages:
        if isinstance(message, ModelRequest):
            for part in message.parts:
                if isinstance(part, UserPromptPart) and "CHECKLIST: " in str(part.content):
                    return json.loads(str(part.content).split("CHECKLIST: ", 1)[1])
    raise AssertionError("no checklist in the prompt")


def fake_checklist_model(
    statuses: dict[str, str] | None = None,
) -> tuple[FunctionModel, dict[str, Any]]:
    calls: dict[str, Any] = {"answers": 0, "saw_feedback": []}

    def respond(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        records = tool_records(messages)
        if "cases" not in records:
            return ModelResponse(parts=[ToolCallPart(tool_name=t, args={}) for t in TOOLS])
        calls["answers"] += 1
        calls["saw_feedback"].append(any("asked for changes" in str(m) for m in messages))
        case_ref = {"table": "cases", "id": records["cases"][0]["id"]}
        items = [
            {
                "key": item["key"],
                "status": (statuses or {}).get(item["key"], "supported"),
                "note": "Synthetic answer.",
                "sources": [case_ref],
            }
            for item in _checklist(messages)
        ]
        answer = {"items": items, "mismatches": [], "summary": "Synthetic checklist."}
        return ModelResponse(parts=[TextPart(json.dumps(answer))])

    return FunctionModel(respond, model_name="fake-checklist"), calls
