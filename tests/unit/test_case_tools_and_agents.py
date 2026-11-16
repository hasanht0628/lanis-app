"""Case tools, citation guard, checklist agent guard, model factory, error codes (no DB, no API)."""

from __future__ import annotations

from uuid import uuid4

import pytest
from pydantic_ai.exceptions import (
    ContentFilterError,
    ModelAPIError,
    ModelHTTPError,
    UnexpectedModelBehavior,
)
from pydantic_ai.messages import ModelRequest, ToolReturnPart
from pydantic_ai.models.anthropic import AnthropicModel

from app.agents.case_tools.citations import retrieved_refs
from app.agents.case_tools.contracts import CaseRecord, HoldRecord
from app.agents.errors import agent_error_code
from app.agents.models import build_model, build_model_settings, describe_model
from app.agents.pre_demand.agent import build_instructions, pre_demand_read_tools
from app.core.config import LlmSettings
from app.core.errors import ConfigurationError


def test_tools_are_read_only_and_take_no_case_id() -> None:
    assert set(pre_demand_read_tools.tools) == {
        "get_case", "get_client", "get_account", "get_consumer", "get_case_holds",
        "get_documents", "get_compliance_checks", "get_case_events",
    }  # fmt: skip
    for name, tool in pre_demand_read_tools.tools.items():
        params = tool.function_schema.json_schema.get("properties", {})
        assert "case_id" not in params, f"{name} must not accept a case id (access boundary)"


def test_citable_records_come_only_from_tool_returns() -> None:
    case_id, hold_id = uuid4(), uuid4()
    case = CaseRecord(
        id=case_id, case_number="T-1", lifecycle_stage="scrubs", status="active",
        opened_at="2026-01-01T00:00:00Z", closed_at=None, closure_reason=None,
    )  # fmt: skip
    hold = HoldRecord(
        id=hold_id, hold_type="h", status="active", reason=None, restricted_capabilities=[]
    )
    messages = [
        ModelRequest(parts=[ToolReturnPart(tool_name="get_case", content=case, tool_call_id="1")]),
        ModelRequest(
            parts=[ToolReturnPart(tool_name="get_case_holds", content=[hold], tool_call_id="2")]
        ),
    ]
    assert retrieved_refs(messages) == {("cases", case_id), ("case_holds", hold_id)}


def test_attorney_feedback_is_added_to_the_instructions() -> None:
    assert build_instructions("PROMPT", None) == "PROMPT"
    assert "Check the creditor" in build_instructions("PROMPT", "Check the creditor")


def test_model_factory_needs_an_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(ConfigurationError, match="ANTHROPIC_API_KEY"):
        build_model(LlmSettings(_env_file=None))  # type: ignore[call-arg]


def test_model_factory_builds_configured_claude_model(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-not-real")
    settings = LlmSettings(_env_file=None)  # type: ignore[call-arg]
    model = build_model(settings)
    assert isinstance(model, AnthropicModel)
    assert model.model_name == "claude-opus-5-5"
    assert build_model_settings(settings)["anthropic_effort"] == "medium"  # type: ignore[typeddict-item]
    assert build_model_settings(settings, durable=True)["max_retries"] == 0  # Temporal retries
    assert describe_model(settings) == {
        "provider": "anthropic", "model": "claude-opus-5-5", "effort": "medium"
    }  # fmt: skip
    assert "sk-ant" not in repr(settings)


@pytest.mark.parametrize(
    ("exc", "code", "transient"),
    [
        (ContentFilterError("declined"), "model_refusal", False),
        (UnexpectedModelBehavior("bad"), "invalid_output", False),
        (ModelHTTPError(429, "m"), "provider_http_429", True),
        (ModelHTTPError(529, "m"), "provider_http_529", True),
        (ModelHTTPError(400, "m"), "provider_http_400", False),
        (ModelAPIError("m", "conn reset"), "provider_unavailable", True),
        (RuntimeError("boom"), "internal_error", False),
    ],
)
def test_failures_are_classified_for_retries(exc: Exception, code: str, transient: bool) -> None:
    assert agent_error_code(exc) == (code, transient)
