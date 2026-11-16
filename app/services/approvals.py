"""Approvals: listing pending ones, recording a reviewer's decision, delivering it to the workflow.

Lifecycle approval steps create the approvals (app/services/lifecycle.py `request_approval`). The
decision goes to Temporal as an UPDATE (`submit_decision`) on the case's lifecycle workflow; the
workflow validates it, persists it to PostgreSQL through an activity (`record_decision`: role
check from the step's firm rule + the approvals trigger) and only then continues - so Temporal and
the database never disagree. Phase 5 puts authenticated API endpoints in front of this.
"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

import structlog
from pydantic import BaseModel
from sqlalchemy import func, select, update
from sqlalchemy.exc import DBAPIError
from temporalio.client import Client, WorkflowUpdateFailedError
from temporalio.service import RPCError, RPCStatusCode

from app.core.errors import (
    ConflictError,
    NotFoundError,
    PermanentBusinessError,
    PermissionDeniedError,
)
from app.db.models import AgentPlan, AgentTask, Approval, Case, CaseEvent, User
from app.db.session import Database
from app.rules.repository import load_rule_set
from app.workflows.contracts.approvals import (
    APPROVAL_STATUS_FOR,
    Decision,
    DecisionInput,
    DecisionRecorded,
)

log = structlog.get_logger(__name__)


class PendingApproval(BaseModel):
    approval_id: UUID
    case_number: str
    action: str | None
    summary: str | None
    requested_at: datetime


async def list_pending(db: Database) -> list[PendingApproval]:
    async with db.session() as session:
        rows = await session.execute(
            select(Approval, Case.case_number, AgentTask.result_refs)
            .join(Case, Case.id == Approval.case_id)
            .outerjoin(AgentTask, AgentTask.id == Approval.target_id)
            .where(Approval.status == "pending")
            .order_by(Approval.requested_at)
        )
    return [
        PendingApproval(
            approval_id=approval.id,
            case_number=case_number,
            action=(refs or {}).get("step"),
            summary=approval.request_summary,
            requested_at=approval.requested_at,
        )
        for approval, case_number, refs in rows.all()
    ]


async def workflow_for_approval(db: Database, approval_id: UUID) -> str:
    """The lifecycle workflow waiting for this approval (recorded on the case's plan)."""
    async with db.session() as session:
        workflow_id = await session.scalar(
            select(AgentPlan.plan["temporal_workflow_id"].astext)
            .join(AgentTask, AgentTask.plan_id == AgentPlan.id)
            .join(Approval, Approval.target_id == AgentTask.id)
            .where(Approval.id == approval_id)
        )
    if not workflow_id:
        raise NotFoundError(f"No waiting workflow for approval {approval_id}")
    return workflow_id


async def user_id_for_email(db: Database, email: str) -> UUID:
    async with db.session() as session:
        user_id = await session.scalar(select(User.id).where(User.email == email))
    if user_id is None:
        raise NotFoundError(f"No user {email}")
    return user_id


# ---------------------------------------------------------------- recording (activity)


async def record_decision(db: Database, params: DecisionInput) -> DecisionRecorded:
    """Persist a reviewer's decision. Idempotent for the same reviewer + decision.

    Who may decide comes from the firm rule the approval step names (`approver_roles`); the
    approvals trigger enforces the attorney role for attorney approvals as a last line of defence.
    """
    status = APPROVAL_STATUS_FOR[params.decision]
    async with db.session() as session:
        approval = await session.scalar(
            select(Approval).where(Approval.id == params.approval_id).with_for_update()
        )
        if approval is None:
            raise NotFoundError(f"Approval {params.approval_id} not found")
        if approval.status != "pending":
            if approval.status == status and approval.reviewer_user_id == params.reviewer_user_id:
                return DecisionRecorded(
                    approval_id=approval.id, status=status, reviewer_user_id=params.reviewer_user_id
                )
            raise ConflictError(f"Approval {approval.id} was already decided ({approval.status})")

        task = await session.get(AgentTask, approval.target_id)
        refs = (task.result_refs or {}) if task else {}
        rule_key = refs.get("approval_rule")
        rule = (await load_rule_set(session)).get(rule_key) if rule_key else None
        if rule is None:
            raise PermissionDeniedError(f"No approval rule in force for approval {approval.id}")
        allowed_roles = set(rule.parameters.get("approver_roles", []))
        reviewer = await session.get(User, params.reviewer_user_id)
        if reviewer is None or reviewer.status != "active":
            raise PermissionDeniedError("Reviewer must be an active user")
        if not allowed_roles & set(reviewer.roles):
            raise PermissionDeniedError(
                f"Reviewer lacks a role allowed to decide {refs.get('step')} "
                f"({sorted(allowed_roles)})"
            )
        try:
            await session.execute(
                update(Approval)
                .where(Approval.id == approval.id)
                .values(
                    status=status,
                    reviewer_user_id=params.reviewer_user_id,
                    review_notes=params.notes,
                    decided_at=func.now(),
                )
            )
            session.add(
                CaseEvent(
                    case_id=approval.case_id,
                    event_type=f"approval.{status}",
                    event_schema_version=1,
                    actor_type="human",
                    actor_id=params.reviewer_user_id,
                    correlation_id=approval.id,
                    payload={"approval_id": str(approval.id), "task_id": str(approval.target_id)},
                )
            )
            await session.commit()
        except DBAPIError:
            # The approvals trigger is the last line of defence (roles, immutability).
            raise PermissionDeniedError("The database rejected this decision") from None
    log.info("approval.decided", approval_id=str(params.approval_id), status=status)
    return DecisionRecorded(
        approval_id=params.approval_id, status=status, reviewer_user_id=params.reviewer_user_id
    )


# ---------------------------------------------------------------- delivery (client side)


async def submit_decision(
    client: Client,
    db: Database,
    *,
    approval_id: UUID,
    reviewer_user_id: UUID,
    decision: Decision,
    notes: str | None,
) -> DecisionRecorded:
    workflow_id = await workflow_for_approval(db, approval_id)
    handle = client.get_workflow_handle(workflow_id)
    try:
        return await handle.execute_update(
            "submit_decision",
            DecisionInput(
                approval_id=approval_id,
                reviewer_user_id=reviewer_user_id,
                decision=decision,
                notes=notes,
            ),
            result_type=DecisionRecorded,
        )
    except WorkflowUpdateFailedError as exc:
        raise PermanentBusinessError(f"Decision not accepted: {innermost_message(exc)}") from None
    except RPCError as exc:
        if exc.status == RPCStatusCode.NOT_FOUND:  # workflow finished / no longer waiting
            raise ConflictError(
                f"Approval {approval_id} is no longer awaiting a decision (workflow completed)"
            ) from None
        raise


def innermost_message(exc: BaseException) -> str:
    """The reason (e.g. the reviewer's role) is on the innermost error of the cause chain."""
    cause: BaseException | None = getattr(exc, "cause", None)
    while getattr(cause, "cause", None) is not None:
        cause = cause.cause  # type: ignore[union-attr]
    return getattr(cause, "message", None) or str(cause or exc)
