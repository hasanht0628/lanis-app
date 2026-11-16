"""Case Assessment Agent with fake models - no database, no API calls."""

from __future__ import annotations

from datetime import UTC, date, datetime
from uuid import uuid4

import pytest
from pydantic_ai.exceptions import (
    ContentFilterError,
    ModelAPIError,
    ModelHTTPError,
    UnexpectedModelBehavior,
)
from pydantic_ai.models.anthropic import AnthropicModel

from app.agents.case_assessment.agent import (
    AssessmentDeps,
    build_user_prompt,
    case_assessment_agent,
)
from app.agents.case_assessment.contracts import (
    AccountRecord,
    CaseContext,
    CaseRecord,
    ClientRecord,
    ConsumerRecord,
)
from app.agents.models import build_model, build_model_settings, describe_model
from app.core.config import LlmSettings
from app.core.errors import ConfigurationError
from app.services.case_assessment import (
    AssessmentFailedError,
    AssessmentUnavailableError,
    _classify,
)
from tests.support.fake_llm import assessment_json, fake_model


def make_context() -> CaseContext:
    return CaseContext(
        case=CaseRecord(
            id=uuid4(),
            case_number="T-1",
            lifecycle_stage="intake",
            status="intake_review",
            opened_at=datetime(2026, 1, 1, tzinfo=UTC),
            closed_at=None,
            closure_reason=None,
        ),
        client=ClientRecord(id=uuid4(), name="Client", client_type="debt_buyer"),
        consumer=ConsumerRecord(
            id=uuid4(),
            legal_name="Test Consumer",
            date_of_birth=date(1980, 3, 14),
            ssn_on_file=False,
            email_count=1,
            phone_count=1,
            address_count=0,
            identity_review_status="unverified",
        ),
        account=AccountRecord(
            id=uuid4(),
            external_account_id_on_file=True,
            original_ygc_case_id_on_file=False,
            product_code="credit_card",
            creditor_name="Creditor",
            charge_off_date=None,
            opening_balance="100.00",
            current_balance="100.00",
            currency="USD",
            balance_verified_at=None,
            data_quality_status="pending",
        ),
        documents=[],
        holds=[],
        compliance_checks=[],
    )


async def run(context: CaseContext, model: object):  # type: ignore[no-untyped-def]
    return await case_assessment_agent.run(
        build_user_prompt(context),
        deps=AssessmentDeps(context=context),
        model=model,  # type: ignore[arg-type]
        instructions="Assess the case.",
    )


async def test_valid_cited_assessment_is_accepted() -> None:
    model, calls = fake_model()
    result = await run(make_context(), model)
    assert result.output.confidence == "medium"
    assert calls["n"] == 1


async def test_bad_citation_gets_one_correction() -> None:
    model, calls = fake_model(lambda n, records: assessment_json(records, cite_unknown=n == 1))
    context = make_context()
    result = await run(context, model)
    assert calls["n"] == 2  # first answer rejected by the citation guard, second accepted
    assert result.output.cited_refs() <= context.citable_refs()


async def test_persistent_bad_citations_fail_the_run() -> None:
    model, calls = fake_model(lambda _n, records: assessment_json(records, cite_unknown=True))
    with pytest.raises(UnexpectedModelBehavior):
        await run(make_context(), model)
    assert calls["n"] == 2  # original + one retry, then give up


def test_context_sent_to_the_model_is_minimised() -> None:
    prompt = build_user_prompt(make_context())
    for forbidden in ("encrypted_ssn", 'external_account_id":', "contact_data"):
        assert forbidden not in prompt
    assert '"ssn_on_file": false' in prompt
    assert '"date_of_birth": "1980-03-14"' in prompt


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
    assert describe_model(settings) == {
        "provider": "anthropic",
        "model": "claude-opus-5-5",
        "effort": "medium",
    }
    assert "sk-ant" not in repr(settings)


@pytest.mark.parametrize(
    ("exc", "error_type", "code"),
    [
        (ContentFilterError("declined"), AssessmentFailedError, "model_refusal"),
        (UnexpectedModelBehavior("bad"), AssessmentFailedError, "invalid_output"),
        (ModelHTTPError(429, "m"), AssessmentUnavailableError, "provider_http_429"),
        (ModelHTTPError(529, "m"), AssessmentUnavailableError, "provider_http_529"),
        (ModelHTTPError(400, "m"), AssessmentFailedError, "provider_http_400"),
        (ModelAPIError("m", "conn reset"), AssessmentUnavailableError, "provider_unavailable"),
        (RuntimeError("boom"), AssessmentFailedError, "internal_error"),
    ],
)
def test_failures_are_classified_for_retries(
    exc: Exception, error_type: type[Exception], code: str
) -> None:
    error = _classify(exc)
    assert isinstance(error, error_type)
    assert error.error_code == code  # type: ignore[attr-defined]
