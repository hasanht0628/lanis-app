"""What the agents are doing: every agent run, with its output, model and token usage.

Runs are `agent_executions`. What a run produced is in the case event it wrote:
  * Pre-demand Checklist Agent -> `checklist.prefilled` / `checklist.failed` (actor_id = run id)
  * Notes Extraction Agent     -> `intake.decision` (payload.extraction.execution_id = run id)
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import Uuid, cast, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import NotFoundError
from app.db.models import AgentDefinition, AgentExecution, AgentTask, Case, CaseEvent
from app.queries.common import ChecklistView, checklist_for_execution

RESULT_EVENTS = ("checklist.prefilled", "checklist.failed")


class AgentRun(BaseModel):
    id: UUID
    agent: str
    agent_version: int
    status: str
    case_id: UUID | None
    case_number: str | None
    step: str | None  # the lifecycle step it ran for (lifecycle agents)
    started_at: datetime | None
    finished_at: datetime | None
    duration_ms: int | None
    model: dict[str, Any] | None  # provider, model, effort
    usage: dict[str, Any]
    outcome: str | None
    error_code: str | None
    created_at: datetime


class AgentRunDetail(AgentRun):
    role_description: str | None
    allowed_capabilities: list[str]
    temporal_workflow_id: str | None
    checklist: ChecklistView | None  # Pre-demand Checklist Agent output
    facts: dict[str, Any] | None  # Notes Extraction Agent output (cited facts)


class AgentDefinitionView(BaseModel):
    id: UUID
    name: str
    version: int
    active: bool
    role_description: str | None
    model_config_: dict[str, Any]
    allowed_capabilities: list[str]
    created_at: datetime


async def list_runs(
    session: AsyncSession,
    *,
    agent: str | None = None,
    status: str | None = None,
    case_id: UUID | None = None,
    limit: int = 50,
    before: datetime | None = None,
) -> list[AgentRun]:
    query = (
        select(AgentExecution, AgentDefinition, Case.case_number, AgentTask.input_refs)
        .join(AgentDefinition, AgentDefinition.id == AgentExecution.agent_definition_id)
        .outerjoin(Case, Case.id == AgentExecution.case_id)
        .outerjoin(AgentTask, AgentTask.id == AgentExecution.task_id)
        .order_by(AgentExecution.created_at.desc())
        .limit(limit)
    )
    if agent:
        query = query.where(AgentDefinition.stable_name == agent)
    if status:
        query = query.where(AgentExecution.status == status)
    if before:
        query = query.where(AgentExecution.created_at < before)
    if case_id is not None:
        intake_runs = select(
            cast(CaseEvent.payload["extraction"]["execution_id"].astext, Uuid)
        ).where(CaseEvent.case_id == case_id, CaseEvent.event_type == "intake.decision")
        query = query.where(
            or_(AgentExecution.case_id == case_id, AgentExecution.id.in_(intake_runs))
        )
    rows = (await session.execute(query)).all()
    results = await _results(session, [e.id for e, *_ in rows])
    runs = [_run(e, d, number, inputs, results.get(e.id)) for e, d, number, inputs in rows]
    return await _with_case_numbers(session, runs)


async def get_run(session: AsyncSession, run_id: UUID) -> AgentRunDetail:
    row = (
        await session.execute(
            select(AgentExecution, AgentDefinition, Case.case_number, AgentTask.input_refs)
            .join(AgentDefinition, AgentDefinition.id == AgentExecution.agent_definition_id)
            .outerjoin(Case, Case.id == AgentExecution.case_id)
            .outerjoin(AgentTask, AgentTask.id == AgentExecution.task_id)
            .where(AgentExecution.id == run_id)
        )
    ).one_or_none()
    if row is None:
        raise NotFoundError(f"Agent run {run_id} not found")
    execution, definition, number, inputs = row
    event = (await _results(session, [execution.id])).get(execution.id)
    [run] = await _with_case_numbers(session, [_run(execution, definition, number, inputs, event)])
    facts = None
    if event is not None and event.event_type == "intake.decision":
        facts = event.payload.get("facts")
    return AgentRunDetail(
        **run.model_dump(),
        role_description=definition.role_description,
        allowed_capabilities=list(definition.allowed_capabilities or []),
        temporal_workflow_id=execution.temporal_workflow_id,
        checklist=await checklist_for_execution(session, execution.id),
        facts=facts,
    )


async def list_definitions(session: AsyncSession) -> list[AgentDefinitionView]:
    rows = await session.scalars(
        select(AgentDefinition).order_by(
            AgentDefinition.stable_name, AgentDefinition.version.desc()
        )
    )
    return [
        AgentDefinitionView(
            id=d.id,
            name=d.stable_name,
            version=d.version,
            active=d.active,
            role_description=d.role_description,
            model_config_=d.model_config or {},
            allowed_capabilities=list(d.allowed_capabilities or []),
            created_at=d.created_at,
        )
        for d in rows
    ]


async def _results(session: AsyncSession, ids: list[UUID]) -> dict[UUID, CaseEvent]:
    """The case event each run produced (see module docstring)."""
    if not ids:
        return {}
    found: dict[UUID, CaseEvent] = {}
    for event in await session.scalars(
        select(CaseEvent).where(
            CaseEvent.actor_id.in_(ids), CaseEvent.event_type.in_(RESULT_EVENTS)
        )
    ):
        found[event.actor_id] = event  # type: ignore[index]
    text_ids = [str(i) for i in ids]
    for event in await session.scalars(
        select(CaseEvent).where(
            CaseEvent.event_type == "intake.decision",
            CaseEvent.payload["extraction"]["execution_id"].astext.in_(text_ids),
        )
    ):
        found[UUID(event.payload["extraction"]["execution_id"])] = event
    return found


async def _with_case_numbers(session: AsyncSession, runs: list[AgentRun]) -> list[AgentRun]:
    """Intake runs are scoped to an intake record; their case comes from the decision event."""
    missing = {r.case_id for r in runs if r.case_id is not None and r.case_number is None}
    if not missing:
        return runs
    numbers = dict(
        (await session.execute(select(Case.id, Case.case_number).where(Case.id.in_(missing)))).all()
    )
    return [
        r.model_copy(update={"case_number": numbers.get(r.case_id)}) if r.case_id in missing else r
        for r in runs
    ]


def _run(
    execution: AgentExecution,
    definition: AgentDefinition,
    case_number: str | None,
    inputs: dict[str, Any] | None,
    event: CaseEvent | None,
) -> AgentRun:
    payload = event.payload if event is not None else {}
    extraction = payload.get("extraction") or {}
    duration = None
    if execution.started_at and execution.finished_at:
        duration = int((execution.finished_at - execution.started_at).total_seconds() * 1000)
    case_id = execution.case_id or (event.case_id if event is not None else None)
    outcome = payload.get("outcome")
    return AgentRun(
        id=execution.id,
        agent=definition.stable_name,
        agent_version=definition.version,
        status=execution.status,
        case_id=case_id,
        case_number=case_number,
        step=(inputs or {}).get("step"),
        started_at=execution.started_at,
        finished_at=execution.finished_at,
        duration_ms=duration,
        model=payload.get("model") or extraction.get("model"),
        usage=dict(payload.get("usage") or extraction.get("usage") or {}),
        outcome=str(outcome) if outcome is not None else None,
        error_code=payload.get("error_code") or extraction.get("error_code"),
        created_at=execution.created_at,
    )
