"""Agent and oversight statistics (the stats page)."""

from __future__ import annotations

from fastapi import APIRouter, Query

from app.api.deps import PrincipalDep, SessionDep
from app.queries.stats import AgentStats, agent_stats

router = APIRouter(tags=["stats"])


@router.get("/stats/agents", response_model=AgentStats)
async def stats(
    _: PrincipalDep,
    session: SessionDep,
    days: int = Query(default=30, ge=1, le=365),
    workflow_version: int | None = Query(default=None, ge=1),
) -> AgentStats:
    """What ran, failed, is waiting; approval rates, interventions, tokens and people's time.
    `workflow_version` narrows to one collections-lifecycle version (before/after a redesign)."""
    return await agent_stats(session, days=days, workflow_version=workflow_version)
