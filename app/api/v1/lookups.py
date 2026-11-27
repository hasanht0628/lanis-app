"""Values for the UI's filters: clients, case statuses, lifecycle stages, hold types, agents."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy import select

from app.api.deps import PrincipalDep, SessionDep
from app.db.models import AgentDefinition, Client, WorkflowDefinition
from app.lifecycle.definition import WorkflowSpec
from app.lifecycle.repository import DEFAULT_WORKFLOW_KEY
from app.queries.cases import Choice

router = APIRouter(tags=["lookups"])

CASE_STATUSES = ["intake_review", "active", "paused", "closed"]


class ClientRef(BaseModel):
    id: UUID
    name: str
    code: str | None


class Lookups(BaseModel):
    clients: list[ClientRef]
    case_statuses: list[str]
    stages: list[Choice]
    hold_types: list[Choice]
    agents: list[str]
    workflow_versions: list[int]  # collections lifecycle versions ever loaded (stats filter)


@router.get("/lookups", response_model=Lookups)
async def lookups(_: PrincipalDep, session: SessionDep) -> Lookups:
    clients = await session.scalars(select(Client).order_by(Client.name))
    stages: dict[str, str] = {"intake": "Intake"}
    holds: dict[str, str] = {}
    for row in await session.scalars(
        select(WorkflowDefinition).where(WorkflowDefinition.status == "approved")
    ):
        spec = WorkflowSpec.model_validate(row.definition)
        stages.update({s.key: s.title for s in spec.stages})
        holds.update({k: h.title for k, h in spec.holds.items()})
    agents = await session.scalars(select(AgentDefinition.stable_name).distinct())
    versions = await session.scalars(
        select(WorkflowDefinition.version)
        .where(WorkflowDefinition.workflow_key == DEFAULT_WORKFLOW_KEY)
        .order_by(WorkflowDefinition.version)
    )
    return Lookups(
        clients=[ClientRef(id=c.id, name=c.name, code=c.external_client_code) for c in clients],
        case_statuses=CASE_STATUSES,
        stages=[Choice(value=k, label=v) for k, v in stages.items()],
        hold_types=[Choice(value=k, label=v) for k, v in sorted(holds.items())],
        agents=sorted(agents),
        workflow_versions=list(versions),
    )
