"""What the agents are doing: runs (newest first) and agent definitions (prompt versions)."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Query

from app.api.deps import PrincipalDep, SessionDep
from app.queries.agents import (
    AgentDefinitionView,
    AgentRun,
    AgentRunDetail,
    get_run,
    list_definitions,
    list_runs,
)

router = APIRouter(tags=["agents"])


@router.get("/agent-runs", response_model=list[AgentRun])
async def agent_runs(
    _: PrincipalDep,
    session: SessionDep,
    agent: str | None = None,
    status: str | None = None,
    case_id: UUID | None = None,
    before: datetime | None = None,
    limit: int = Query(default=50, ge=1, le=200),
) -> list[AgentRun]:
    return await list_runs(
        session, agent=agent, status=status, case_id=case_id, before=before, limit=limit
    )


@router.get("/agent-runs/{run_id}", response_model=AgentRunDetail)
async def agent_run(run_id: UUID, _: PrincipalDep, session: SessionDep) -> AgentRunDetail:
    return await get_run(session, run_id)


@router.get("/agents", response_model=list[AgentDefinitionView])
async def agents(_: PrincipalDep, session: SessionDep) -> list[AgentDefinitionView]:
    return await list_definitions(session)
