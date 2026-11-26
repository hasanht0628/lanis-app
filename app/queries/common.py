"""Views shared by several screens."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Approval, CaseEvent, CaseHold, Document, User


class Page[T](BaseModel):
    items: list[T]
    total: int
    limit: int
    offset: int


class UserRef(BaseModel):
    id: UUID
    display_name: str
    email: str


class HoldView(BaseModel):
    id: UUID
    hold_type: str
    status: str
    reason: str | None
    restricts: list[str]
    opened_at: datetime
    resolved_at: datetime | None
    resolved_by: UserRef | None = None


class DocumentRef(BaseModel):
    id: UUID
    title: str
    document_type: str
    status: str
    mime_type: str
    source_type: str | None
    sha256: str
    created_at: datetime


class EventView(BaseModel):
    id: UUID
    event_type: str
    actor_type: str
    actor_id: UUID | None
    occurred_at: datetime
    payload: dict[str, Any]


class ChecklistItemView(BaseModel):
    key: str
    status: str
    note: str
    sources: list[dict[str, Any]]


class ChecklistView(BaseModel):
    """The Pre-demand Checklist Agent's answer, as the attorney reviews it."""

    execution_id: UUID | None
    outcome: str | None
    summary: str | None
    items: list[ChecklistItemView]
    mismatches: list[Any]
    model: dict[str, Any] | None  # provider, model, effort
    usage: dict[str, Any]


def money(value: Decimal | None) -> str | None:
    return None if value is None else f"{value:.2f}"


async def users_by_id(session: AsyncSession, ids: set[UUID | None]) -> dict[UUID, UserRef]:
    wanted = {i for i in ids if i is not None}
    if not wanted:
        return {}
    rows = await session.scalars(select(User).where(User.id.in_(wanted)))
    return {u.id: UserRef(id=u.id, display_name=u.display_name, email=u.email) for u in rows}


async def holds_for(session: AsyncSession, case_id: UUID) -> list[HoldView]:
    rows = (
        await session.scalars(
            select(CaseHold).where(CaseHold.case_id == case_id).order_by(CaseHold.opened_at.desc())
        )
    ).all()
    users = await users_by_id(session, {h.resolved_by_user_id for h in rows})
    return [
        HoldView(
            id=h.id,
            hold_type=h.hold_type,
            status=h.status,
            reason=h.reason,
            restricts=list(h.restricted_capabilities or []),
            opened_at=h.opened_at,
            resolved_at=h.resolved_at,
            resolved_by=users.get(h.resolved_by_user_id) if h.resolved_by_user_id else None,
        )
        for h in rows
    ]


async def documents_for(session: AsyncSession, case_id: UUID) -> list[DocumentRef]:
    rows = await session.scalars(
        select(Document).where(Document.case_id == case_id).order_by(Document.created_at.desc())
    )
    return [document_ref(d) for d in rows]


def document_ref(d: Document) -> DocumentRef:
    return DocumentRef(
        id=d.id,
        title=d.title,
        document_type=d.document_type,
        status=d.status,
        mime_type=d.mime_type,
        source_type=d.source_type,
        sha256=d.sha256,
        created_at=d.created_at,
    )


async def checklist_for_execution(
    session: AsyncSession, execution_id: UUID | None
) -> ChecklistView | None:
    if execution_id is None:
        return None
    event = await session.scalar(
        select(CaseEvent)
        .where(CaseEvent.actor_id == execution_id, CaseEvent.event_type == "checklist.prefilled")
        .limit(1)
    )
    if event is None:
        return None
    checklist = event.payload.get("checklist") or {}
    return ChecklistView(
        execution_id=execution_id,
        outcome=event.payload.get("outcome"),
        summary=checklist.get("summary"),
        items=[ChecklistItemView.model_validate(i) for i in checklist.get("items", [])],
        mismatches=list(checklist.get("mismatches", [])),
        model=event.payload.get("model"),
        usage=dict(event.payload.get("usage") or {}),
    )


async def pending_approval_counts(session: AsyncSession, case_ids: list[UUID]) -> dict[UUID, int]:
    from sqlalchemy import func

    if not case_ids:
        return {}
    rows = await session.execute(
        select(Approval.case_id, func.count())
        .where(Approval.case_id.in_(case_ids), Approval.status == "pending")
        .group_by(Approval.case_id)
    )
    return {case_id: count for case_id, count in rows.all()}
