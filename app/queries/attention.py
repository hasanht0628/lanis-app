"""What needs a person: escalated cases (the engine stopped and is waiting for a decision on
where to continue) and agent runs that failed."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AgentDefinition, AgentExecution, AgentTask, Case, Client


class AttentionItem(BaseModel):
    kind: Literal["escalation", "failed_agent_run"]
    case_id: UUID | None
    case_number: str | None
    client_name: str | None
    stage: str | None
    reason: str
    since: datetime
    task_id: UUID | None = None
    run_id: UUID | None = None


async def list_attention(session: AsyncSession, *, limit: int = 200) -> list[AttentionItem]:
    escalations = (
        await session.execute(
            select(AgentTask, Case.case_number, Client.name)
            .join(Case, Case.id == AgentTask.case_id)
            .join(Client, Client.id == Case.client_id)
            .where(AgentTask.status == "waiting", AgentTask.input_refs.has_key("reason"))
            .order_by(AgentTask.created_at)
            .limit(limit)
        )
    ).all()
    failures = (
        await session.execute(
            select(AgentExecution, AgentDefinition.stable_name, Case.case_number, Client.name)
            .join(AgentDefinition, AgentDefinition.id == AgentExecution.agent_definition_id)
            .outerjoin(Case, Case.id == AgentExecution.case_id)
            .outerjoin(Client, Client.id == Case.client_id)
            .where(AgentExecution.status == "failed")
            .order_by(AgentExecution.created_at.desc())
            .limit(limit)
        )
    ).all()
    items = [
        AttentionItem(
            kind="escalation",
            case_id=task.case_id,
            case_number=number,
            client_name=client,
            stage=(task.input_refs or {}).get("stage"),
            reason=str((task.input_refs or {}).get("reason") or task.title),
            since=task.created_at,
            task_id=task.id,
        )
        for task, number, client in escalations
    ]
    items += [
        AttentionItem(
            kind="failed_agent_run",
            case_id=run.case_id,
            case_number=number,
            client_name=client,
            stage=None,
            reason=f"{agent} run failed",
            since=run.finished_at or run.created_at,
            run_id=run.id,
        )
        for run, agent, number, client in failures
    ]
    return sorted(items, key=lambda i: i.since)
