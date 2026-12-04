"""Approvals: the inbox, one approval with its evidence, and deciding it."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

from app.api.deps import DatabaseDep, PrincipalDep, SessionDep, TemporalDep
from app.queries.approvals import ApprovalDetail, ApprovalItem, ApprovalStatus
from app.queries.approvals import get_approval as get_approval_view
from app.queries.approvals import list_approvals as list_approval_views
from app.services.approvals import submit_decision
from app.services.review_time import record_review_time
from app.workflows.contracts.approvals import Decision, DecisionRecorded

router = APIRouter(prefix="/approvals", tags=["approvals"])


class ReviewTimeBody(BaseModel):
    active_seconds: int = Field(ge=0, le=86_400)


class DecisionBody(BaseModel):
    decision: Decision
    notes: str | None = Field(default=None, max_length=4000)
    choices: dict[str, Any] | None = None  # structured choices when the approval asks for them


@router.get("", response_model=list[ApprovalItem])
async def list_approvals(
    principal: PrincipalDep,
    session: SessionDep,
    status: ApprovalStatus = "pending",
    case_id: UUID | None = None,
    limit: int = Query(default=100, ge=1, le=500),
) -> list[ApprovalItem]:
    return await list_approval_views(
        session, principal, status=status, case_id=case_id, limit=limit
    )


@router.get("/{approval_id}", response_model=ApprovalDetail)
async def get_approval(
    approval_id: UUID, principal: PrincipalDep, session: SessionDep
) -> ApprovalDetail:
    return await get_approval_view(session, principal, approval_id)


@router.post("/{approval_id}/decision", response_model=DecisionRecorded)
async def decide(
    approval_id: UUID,
    body: DecisionBody,
    principal: PrincipalDep,
    db: DatabaseDep,
    temporal: TemporalDep,
) -> DecisionRecorded:
    """Sent to the case's workflow, which checks the approver role (firm rule) and records it;
    the database trigger checks the attorney role again for attorney approvals."""
    return await submit_decision(
        await temporal.client(),
        db,
        approval_id=approval_id,
        reviewer_user_id=principal.user_id,
        decision=body.decision,
        notes=body.notes,
        choices=body.choices,
    )


@router.post("/{approval_id}/review-time", status_code=204)
async def review_time(
    approval_id: UUID, body: ReviewTimeBody, principal: PrincipalDep, session: SessionDep
) -> None:
    """How long the signed-in person had this approval open and visible (one viewing)."""
    await record_review_time(
        session, approval_id=approval_id, user_id=principal.user_id,
        active_seconds=body.active_seconds,
    )  # fmt: skip
    await session.commit()
