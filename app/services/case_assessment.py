"""Runs the Case Assessment Agent for one case and records the outcome.

1. Load the active `case_assessment` agent definition and the case context (read-only).
2. Record an `agent_executions` row (`running`) and commit - the run is visible even if it crashes.
3. Call the model OUTSIDE any database transaction (no connection held during the LLM call).
4. Success: one transaction writes a `case_assessment.completed` case event (assessment + agent
   version + model + usage, always flagged for attorney review) and marks the run `completed`.
   Failure: one transaction marks the run `failed` and writes a `case_assessment.failed` event
   carrying only an error code (agent_executions has no error column in V1.2).

Logs carry IDs, timings and token counts only - never prompts or model output (they hold PII).
Errors are classified for retries: provider outages are TransientError, everything else permanent.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import structlog
from pydantic_ai.exceptions import (
    ContentFilterError,
    ModelAPIError,
    ModelHTTPError,
    UnexpectedModelBehavior,
)
from pydantic_ai.models import Model
from sqlalchemy import func, select, update

from app.agents.case_assessment.agent import (
    STABLE_NAME,
    AssessmentDeps,
    build_user_prompt,
    case_assessment_agent,
)
from app.agents.case_assessment.context import load_case_context
from app.agents.case_assessment.contracts import CaseAssessment
from app.agents.models import build_model, build_model_settings, describe_model
from app.core.config import LlmSettings
from app.core.errors import ConfigurationError, PermanentBusinessError, TransientError
from app.db.models import AgentDefinition, AgentExecution, CaseEvent
from app.db.session import Database

log = structlog.get_logger(__name__)

COMPLETED_EVENT = "case_assessment.completed"
FAILED_EVENT = "case_assessment.failed"
EVENT_SCHEMA_VERSION = 1


class AssessmentFailedError(PermanentBusinessError):
    """The assessment could not be produced; retrying the same input will not help."""

    def __init__(self, error_code: str) -> None:
        super().__init__(f"Case assessment failed ({error_code})")
        self.error_code = error_code


class AssessmentUnavailableError(TransientError):
    """The model provider is temporarily unavailable; the assessment may succeed later."""

    def __init__(self, error_code: str) -> None:
        super().__init__(f"Case assessment temporarily unavailable ({error_code})")
        self.error_code = error_code


@dataclass(frozen=True)
class AssessmentResult:
    execution_id: UUID
    case_event_id: UUID
    assessment: CaseAssessment
    model: dict[str, Any]
    usage: dict[str, int]


def _classify(exc: Exception) -> Exception:
    """Map an agent/provider failure to a (non-PII) application error."""
    if isinstance(exc, ContentFilterError):
        return AssessmentFailedError("model_refusal")
    if isinstance(exc, UnexpectedModelBehavior):
        return AssessmentFailedError("invalid_output")
    if isinstance(exc, ModelHTTPError):
        if exc.status_code == 429 or exc.status_code >= 500:
            return AssessmentUnavailableError(f"provider_http_{exc.status_code}")
        return AssessmentFailedError(f"provider_http_{exc.status_code}")
    if isinstance(exc, ModelAPIError | TimeoutError):
        return AssessmentUnavailableError("provider_unavailable")
    return AssessmentFailedError("internal_error")


async def _active_definition(db: Database) -> AgentDefinition:
    async with db.session() as session:
        definition = await session.scalar(
            select(AgentDefinition)
            .where(AgentDefinition.stable_name == STABLE_NAME, AgentDefinition.active.is_(True))
            .order_by(AgentDefinition.version.desc())
            .limit(1)
        )
    if definition is None:
        raise ConfigurationError(f"No active agent definition '{STABLE_NAME}' - run `make seed`")
    return definition


async def assess_case(
    db: Database,
    case_id: UUID,
    *,
    llm: LlmSettings,
    model: Model | None = None,
) -> AssessmentResult:
    """Assess one case. `model` overrides the configured LLM (tests use PydanticAI's fakes)."""
    model = model or build_model(llm)  # fails fast on missing config, before any DB writes
    model_info = describe_model(llm)
    definition = await _active_definition(db)

    async with db.session() as session:
        context = await load_case_context(session, case_id)
        execution = AgentExecution(
            case_id=case_id,
            agent_definition_id=definition.id,
            status="running",
            started_at=func.now(),
        )
        session.add(execution)
        await session.commit()
    execution_id = execution.id
    bound_log = log.bind(case_id=str(case_id), execution_id=str(execution_id))
    bound_log.info("case_assessment.started", agent_version=definition.version, **model_info)

    started = time.monotonic()
    try:
        run = await case_assessment_agent.run(
            build_user_prompt(context),
            deps=AssessmentDeps(context=context),
            model=model,
            instructions=definition.system_prompt,
            model_settings=build_model_settings(llm),
        )
    except Exception as exc:
        error = _classify(exc)
        error_code = getattr(error, "error_code", "internal_error")
        await _record_failure(db, case_id, execution_id, error_code)
        bound_log.warning(
            "case_assessment.failed",
            error_code=error_code,
            error_type=type(exc).__name__,
            duration_ms=round((time.monotonic() - started) * 1000),
        )
        raise error from None

    usage = {
        "input_tokens": run.usage.input_tokens,
        "output_tokens": run.usage.output_tokens,
        "requests": run.usage.requests,
    }
    assessment = run.output
    async with db.session() as session:
        event = CaseEvent(
            case_id=case_id,
            event_type=COMPLETED_EVENT,
            event_schema_version=EVENT_SCHEMA_VERSION,
            actor_type="agent",
            actor_id=execution_id,
            correlation_id=execution_id,
            source_reference=f"agent_executions:{execution_id}",
            payload={
                "assessment": assessment.model_dump(mode="json"),
                # Set by code, not by the model: every AI assessment needs attorney review.
                "requires_attorney_review": True,
                "agent": {
                    "stable_name": definition.stable_name,
                    "version": definition.version,
                    "definition_id": str(definition.id),
                },
                "model": model_info,
                "usage": usage,
            },
        )
        session.add(event)
        await session.execute(
            update(AgentExecution)
            .where(AgentExecution.id == execution_id)
            .values(status="completed", finished_at=func.now())
        )
        await session.commit()

    bound_log.info(
        "case_assessment.completed",
        case_event_id=str(event.id),
        duration_ms=round((time.monotonic() - started) * 1000),
        confidence=assessment.confidence,
        **usage,
    )
    return AssessmentResult(
        execution_id=execution_id,
        case_event_id=event.id,
        assessment=assessment,
        model=model_info,
        usage=usage,
    )


async def _record_failure(db: Database, case_id: UUID, execution_id: UUID, error_code: str) -> None:
    async with db.session() as session:
        await session.execute(
            update(AgentExecution)
            .where(AgentExecution.id == execution_id)
            .values(status="failed", finished_at=func.now())
        )
        session.add(
            CaseEvent(
                case_id=case_id,
                event_type=FAILED_EVENT,
                event_schema_version=EVENT_SCHEMA_VERSION,
                actor_type="agent",
                actor_id=execution_id,
                correlation_id=execution_id,
                source_reference=f"agent_executions:{execution_id}",
                payload={"error_code": error_code},
            )
        )
        await session.commit()
