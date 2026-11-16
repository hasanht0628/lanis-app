"""Case Assessment: idempotent steps shared by the direct path and the Temporal workflow.

  prepare_assessment  -> load agent definition + case context, record the run (`agent_executions`)
  (agent run)         -> in a workflow: durable, each model call is a Temporal activity
  record_success      -> `case_assessment.completed` event + run `completed`   (one transaction)
  record_failure      -> `case_assessment.failed` event (error code only) + run `failed`

Every step is safe to repeat (Temporal activities run at least once): the run id is chosen by the
caller (the workflow uses a deterministic id), and success/failure are written once per run.
Logs carry IDs, timings and token counts only - never prompts or model output.
"""

from __future__ import annotations

import time
from typing import Any
from uuid import UUID, uuid4

import structlog
from pydantic import BaseModel
from pydantic_ai.models import Model
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert

from app.agents.case_assessment.agent import (
    STABLE_NAME,
    AssessmentDeps,
    build_user_prompt,
    case_assessment_agent,
)
from app.agents.case_assessment.context import load_case_context
from app.agents.case_assessment.contracts import CaseAssessment
from app.agents.errors import agent_error_code
from app.agents.models import build_model, build_model_settings, describe_model
from app.core.config import LlmSettings
from app.core.errors import ConfigurationError, PermanentBusinessError, TransientError
from app.db.models import AgentDefinition, AgentExecution, CaseEvent
from app.db.session import Database
from app.workflows.contracts.assessment import PreparedAssessment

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


class AssessmentResult(BaseModel):
    execution_id: UUID
    case_event_id: UUID
    assessment: CaseAssessment
    model: dict[str, Any]
    usage: dict[str, int]


def _classify(exc: Exception) -> Exception:
    """Map an agent/provider failure to a (non-PII) application error."""
    code, transient = agent_error_code(exc)
    return AssessmentUnavailableError(code) if transient else AssessmentFailedError(code)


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


# ---------------------------------------------------------------- steps


async def prepare_assessment(
    db: Database, case_id: UUID, execution_id: UUID, *, llm: LlmSettings, durable: bool
) -> PreparedAssessment:
    definition = await _active_definition(db)
    async with db.session() as session:
        context = await load_case_context(session, case_id)
        await session.execute(
            insert(AgentExecution)
            .values(
                id=execution_id,
                case_id=case_id,
                agent_definition_id=definition.id,
                status="running",
                started_at=func.now(),
            )
            .on_conflict_do_nothing(index_elements=["id"])
        )
        completed = await session.scalar(
            select(CaseEvent.id).where(
                CaseEvent.correlation_id == execution_id, CaseEvent.event_type == COMPLETED_EVENT
            )
        )
        await session.commit()
    log.info(
        "case_assessment.prepared",
        case_id=str(case_id),
        execution_id=str(execution_id),
        agent_version=definition.version,
    )
    return PreparedAssessment(
        execution_id=execution_id,
        case_id=case_id,
        definition_id=definition.id,
        stable_name=definition.stable_name,
        version=definition.version,
        system_prompt=definition.system_prompt,
        context=context,
        model=describe_model(llm),
        model_settings=dict(build_model_settings(llm, durable=durable)),
        completed_event_id=completed,
    )


async def record_success(
    db: Database, prepared: PreparedAssessment, assessment: CaseAssessment, usage: dict[str, int]
) -> UUID:
    async with db.session() as session:
        existing = await session.scalar(
            select(CaseEvent.id).where(
                CaseEvent.correlation_id == prepared.execution_id,
                CaseEvent.event_type == COMPLETED_EVENT,
            )
        )
        if existing is not None:
            return existing
        event = CaseEvent(
            case_id=prepared.case_id,
            event_type=COMPLETED_EVENT,
            event_schema_version=EVENT_SCHEMA_VERSION,
            actor_type="agent",
            actor_id=prepared.execution_id,
            correlation_id=prepared.execution_id,
            source_reference=f"agent_executions:{prepared.execution_id}",
            payload={
                "assessment": assessment.model_dump(mode="json"),
                # Set by code, not by the model: every AI assessment needs attorney review.
                "requires_attorney_review": True,
                "agent": {
                    "stable_name": prepared.stable_name,
                    "version": prepared.version,
                    "definition_id": str(prepared.definition_id),
                },
                "model": prepared.model,
                "usage": usage,
            },
        )
        session.add(event)
        await session.execute(
            update(AgentExecution)
            .where(AgentExecution.id == prepared.execution_id)
            .values(status="completed", finished_at=func.now())
        )
        await session.commit()
    log.info(
        "case_assessment.completed",
        case_id=str(prepared.case_id),
        execution_id=str(prepared.execution_id),
        case_event_id=str(event.id),
        confidence=assessment.confidence,
        **usage,
    )
    return event.id


async def record_failure(db: Database, prepared: PreparedAssessment, error_code: str) -> None:
    async with db.session() as session:
        existing = await session.scalar(
            select(CaseEvent.id).where(
                CaseEvent.correlation_id == prepared.execution_id,
                CaseEvent.event_type.in_([FAILED_EVENT, COMPLETED_EVENT]),
            )
        )
        if existing is None:
            session.add(
                CaseEvent(
                    case_id=prepared.case_id,
                    event_type=FAILED_EVENT,
                    event_schema_version=EVENT_SCHEMA_VERSION,
                    actor_type="agent",
                    actor_id=prepared.execution_id,
                    correlation_id=prepared.execution_id,
                    source_reference=f"agent_executions:{prepared.execution_id}",
                    payload={"error_code": error_code},
                )
            )
            await session.execute(
                update(AgentExecution)
                .where(AgentExecution.id == prepared.execution_id)
                .values(status="failed", finished_at=func.now())
            )
            await session.commit()
    log.warning(
        "case_assessment.failed",
        case_id=str(prepared.case_id),
        execution_id=str(prepared.execution_id),
        error_code=error_code,
    )


def usage_of(run: Any) -> dict[str, int]:
    return {
        "input_tokens": run.usage.input_tokens,
        "output_tokens": run.usage.output_tokens,
        "requests": run.usage.requests,
    }


# ---------------------------------------------------------------- direct (non-durable) path


async def assess_case(
    db: Database,
    case_id: UUID,
    *,
    llm: LlmSettings,
    model: Model | None = None,
) -> AssessmentResult:
    """Assess one case in-process (no Temporal). `model` overrides the configured LLM (tests)."""
    model = model or build_model(llm)  # fails fast on missing config, before any DB writes
    prepared = await prepare_assessment(db, case_id, uuid4(), llm=llm, durable=False)
    started = time.monotonic()
    try:
        run = await case_assessment_agent.run(
            build_user_prompt(prepared.context),
            deps=AssessmentDeps(context=prepared.context),
            model=model,
            instructions=prepared.system_prompt,
            model_settings=prepared.model_settings,  # type: ignore[arg-type]
        )
    except Exception as exc:
        error = _classify(exc)
        await record_failure(db, prepared, getattr(error, "error_code", "internal_error"))
        log.warning(
            "case_assessment.error",
            error_type=type(exc).__name__,
            duration_ms=round((time.monotonic() - started) * 1000),
        )
        raise error from None
    usage = usage_of(run)
    event_id = await record_success(db, prepared, run.output, usage)
    return AssessmentResult(
        execution_id=prepared.execution_id,
        case_event_id=event_id,
        assessment=run.output,
        model=prepared.model,
        usage=usage,
    )
