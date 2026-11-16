"""Pending approvals and delivering a reviewer's decision to the waiting workflow.

The decision goes to Temporal as an UPDATE (`submit_decision`) on the workflow that requested the
approval - a CaseAssessmentWorkflow (agent proposal) or a CaseLifecycleWorkflow (approval step);
both define the same update. The workflow validates it, persists it to PostgreSQL through an
activity (role checks + approvals trigger) and only then continues. Phase 5 puts authenticated API
endpoints in front of this.
"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import select
from temporalio.client import Client, WorkflowUpdateFailedError
from temporalio.service import RPCError, RPCStatusCode

from app.core.errors import ConflictError, NotFoundError, PermanentBusinessError
from app.db.models import AgentExecution, AgentPlan, AgentTask, Approval, Case, User
from app.db.session import Database
from app.workflows.contracts.assessment import Decision, DecisionInput, DecisionRecorded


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
            action=(refs or {}).get("recommended_action") or (refs or {}).get("step"),
            summary=approval.request_summary,
            requested_at=approval.requested_at,
        )
        for approval, case_number, refs in rows.all()
    ]


async def workflow_for_approval(db: Database, approval_id: UUID) -> str:
    async with db.session() as session:
        workflow_id = await session.scalar(
            select(AgentExecution.temporal_workflow_id)
            .join(Approval, Approval.requested_by_agent_execution_id == AgentExecution.id)
            .where(Approval.id == approval_id)
        )
        if not workflow_id:  # a lifecycle approval step: the plan knows its workflow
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
