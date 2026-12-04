"""Cases: list, one case, its live lifecycle progress and events, and the actions a person can
take on a running lifecycle (report an event, release a hold, resume an escalated case)."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

from app.api.deps import PrincipalDep, SessionDep, TemporalDep
from app.core.errors import TransientError
from app.queries.cases import CaseDetail, CaseListItem, case_events, get_case, list_cases
from app.queries.common import EventView, Page
from app.services import case_actions
from app.workflows.contracts.lifecycle import LifecycleProgress

router = APIRouter(prefix="/cases", tags=["cases"])


class ReportEventBody(BaseModel):
    event_type: str = Field(min_length=1, max_length=100)
    note: str | None = Field(default=None, max_length=2000)
    occurred_on: date | None = None  # dated events: the day it happened
    details: dict[str, Any] | None = None  # structured fields, e.g. channel and disputes


class NotesBody(BaseModel):
    notes: str | None = Field(default=None, max_length=2000)


class ResumeBody(NotesBody):
    target: str = Field(pattern=r"^(stage|step|end):[a-z0-9_]+$")


class ActionResult(BaseModel):
    accepted: bool = True
    detail: Any = None


@router.get("", response_model=Page[CaseListItem])
async def cases(
    _: PrincipalDep,
    session: SessionDep,
    search: str | None = Query(default=None, max_length=100),
    status: str | None = None,
    stage: str | None = None,
    client_id: UUID | None = None,
    hold: str | None = None,
    needs_attention: bool | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> Page[CaseListItem]:
    return await list_cases(
        session, search=search, status=status, stage=stage, client_id=client_id, hold=hold,
        needs_attention=needs_attention, limit=limit, offset=offset,
    )  # fmt: skip


@router.get("/{case_id}", response_model=CaseDetail)
async def case(case_id: UUID, _: PrincipalDep, session: SessionDep) -> CaseDetail:
    return await get_case(session, case_id)


@router.get("/{case_id}/progress", response_model=LifecycleProgress | None)
async def progress(
    case_id: UUID, _: PrincipalDep, temporal: TemporalDep
) -> LifecycleProgress | None:
    """Live state of the running lifecycle; null if it is not running or not answering."""
    try:
        client = await temporal.client()
    except TransientError:
        return None
    return await case_actions.progress(client, case_id)


@router.get("/{case_id}/events", response_model=list[EventView])
async def events(
    case_id: UUID,
    _: PrincipalDep,
    session: SessionDep,
    limit: int = Query(default=100, ge=1, le=500),
    before: datetime | None = None,
) -> list[EventView]:
    return await case_events(session, case_id, limit=limit, before=before)


@router.post("/{case_id}/events", response_model=ActionResult, status_code=202)
async def report_event(
    case_id: UUID, body: ReportEventBody, principal: PrincipalDep, temporal: TemporalDep
) -> ActionResult:
    result = await case_actions.report_event(
        await temporal.client(), case_id, event_type=body.event_type,
        user_id=principal.user_id, note=body.note, occurred_on=body.occurred_on,
        details=body.details,
    )  # fmt: skip
    return ActionResult(detail=result)


@router.post("/{case_id}/holds/{hold_id}/release", response_model=ActionResult, status_code=202)
async def release_hold(
    case_id: UUID, hold_id: UUID, body: NotesBody, principal: PrincipalDep, temporal: TemporalDep
) -> ActionResult:
    result = await case_actions.release_hold(
        await temporal.client(), case_id, hold_id=hold_id, user_id=principal.user_id,
        notes=body.notes,
    )  # fmt: skip
    return ActionResult(detail=result)


@router.post("/{case_id}/resume", response_model=ActionResult, status_code=202)
async def resume(
    case_id: UUID, body: ResumeBody, principal: PrincipalDep, temporal: TemporalDep
) -> ActionResult:
    result = await case_actions.resume(
        await temporal.client(), case_id, target=body.target, user_id=principal.user_id,
        notes=body.notes,
    )  # fmt: skip
    return ActionResult(detail=result)
