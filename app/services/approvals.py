"""Approvals: listing pending ones, recording a reviewer's decision, delivering it to the workflow.

Lifecycle approval steps create the approvals (app/services/lifecycle.py `request_approval`). The
decision goes to Temporal as an UPDATE (`submit_decision`) on the case's lifecycle workflow; the
workflow validates it, persists it to PostgreSQL through an activity (`record_decision`: role
check from the step's firm rule + the approvals trigger) and only then continues - so Temporal and
the database never disagree. Phase 5 puts authenticated API endpoints in front of this.

Document approvals (`target_type = 'document'`, app/services/document_approvals.py) pin the PDF's
sha256: before a decision is recorded, the document and its stored file must still match the
approval's hash, and the document's status follows the decision in the same transaction.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

import structlog
from pydantic import BaseModel
from sqlalchemy import func, select, update
from sqlalchemy.exc import DBAPIError
from temporalio.client import Client, WorkflowUpdateFailedError
from temporalio.service import RPCError, RPCStatusCode

from app.core.config import Settings
from app.core.errors import (
    ConflictError,
    NotFoundError,
    PermanentBusinessError,
    PermissionDeniedError,
)
from app.db.models import AgentPlan, AgentTask, Approval, Case, CaseEvent, User
from app.db.session import Database
from app.rules.repository import load_rule_set
from app.services import litigation
from app.services.disputes import CHOICES_SPEC, check_choices, latest_response_choice, subject_refs
from app.services.document_approvals import (
    apply_document_decision,
    approval_task,
    check_document_decision,
)
from app.workflows.contracts.approvals import (
    APPROVAL_STATUS_FOR,
    Decision,
    DecisionInput,
    DecisionRecorded,
)

log = structlog.get_logger(__name__)

# D45: each choice spec (app/lifecycle/catalog.py CHOICE_SPECS) and the code that checks it.
CHOICE_CHECKERS = {
    CHOICES_SPEC: check_choices,
    "suit_readiness": litigation.check_suit_choices,
    "contested_case": litigation.check_contested_choices,
}


class PendingApproval(BaseModel):
    approval_id: UUID
    case_number: str
    action: str | None
    summary: str | None
    requested_at: datetime
    document_id: UUID | None = None  # document approvals: the exact PDF to look at
    sha256: str | None = None
    approval_type: str | None = None


async def list_pending(db: Database, *, documents_only: bool = False) -> list[PendingApproval]:
    async with db.session() as session:
        query = (
            select(Approval, Case.case_number)
            .join(Case, Case.id == Approval.case_id)
            .where(Approval.status == "pending")
            .order_by(Approval.requested_at)
        )
        if documents_only:
            query = query.where(Approval.target_type == "document")
        found = []
        for approval, case_number in (await session.execute(query)).all():
            task = await approval_task(session, approval)
            found.append(
                PendingApproval(
                    approval_id=approval.id,
                    case_number=case_number,
                    action=((task.result_refs or {}) if task else {}).get("step"),
                    summary=approval.request_summary,
                    requested_at=approval.requested_at,
                    document_id=approval.target_document_id,
                    sha256=approval.target_hash,
                    approval_type=approval.approval_type,
                )
            )
    return found


async def workflow_for_approval(db: Database, approval_id: UUID) -> str:
    """The lifecycle workflow waiting for this approval (recorded on the case's plan)."""
    async with db.session() as session:
        approval = await session.get(Approval, approval_id)
        task = await approval_task(session, approval) if approval else None
        workflow_id = (
            await session.scalar(
                select(AgentPlan.plan["temporal_workflow_id"].astext).where(
                    AgentPlan.id == task.plan_id
                )
            )
            if task is not None and task.plan_id is not None
            else None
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


async def record_decision(
    db: Database, params: DecisionInput, *, settings: Settings | None = None
) -> DecisionRecorded:
    """Persist a reviewer's decision. Idempotent for the same reviewer + decision.

    Who may decide comes from the firm rule the approval step names (`approver_roles`); the
    approvals trigger enforces the attorney role for attorney approvals as a last line of defence.
    A document approval is recorded only while the document (and, with `settings`, its stored
    file) still matches the approval's sha256; the document's status follows the decision.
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

        task = await approval_task(session, approval)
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
        document = (
            await check_document_decision(
                session, settings, approval, reviewer_user_id=params.reviewer_user_id, status=status
            )
            if approval.target_type == "document"
            else None
        )
        # D45: an approval step that asks for structured choices gets them checked and stored.
        choices = None
        spec = refs.get("choices_spec")
        if spec and status == "approved":
            checker = CHOICE_CHECKERS.get(spec)
            if checker is None or task is None:
                raise ConflictError(f"Unknown choices {spec!r}")
            choices = await checker(session, settings, task, params.choices)
        elif params.choices and not spec:
            raise ConflictError("This approval takes no choices")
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
            if document is not None:
                await apply_document_decision(session, approval, document, status)
            if choices is not None and task is not None:
                context = await latest_response_choice(session, task)
                await session.execute(
                    update(AgentTask)
                    .where(AgentTask.id == task.id)
                    .values(
                        result_refs={
                            **refs,
                            "choices": choices,
                            **subject_refs((context.result_refs or {}) if context else {}),
                        }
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
                    payload={
                        "approval_id": str(approval.id),
                        "task_id": str(task.id if task else approval.target_id),
                        **(
                            {"document_id": str(document.id), "sha256": document.sha256}
                            if document is not None
                            else {}
                        ),
                        **({"choices": choices} if choices is not None else {}),
                    },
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
    choices: dict[str, Any] | None = None,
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
                choices=choices,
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
