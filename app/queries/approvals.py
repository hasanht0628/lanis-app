"""Approvals inbox and the evidence behind one approval."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.principal import Principal
from app.core.errors import NotFoundError
from app.db.models import Account, AgentTask, Approval, Case, Client, Consumer
from app.queries.common import (
    ChecklistView,
    DocumentRef,
    HoldView,
    UserRef,
    checklist_for_execution,
    documents_for,
    holds_for,
    money,
    users_by_id,
)
from app.rules.repository import load_rule_set

ApprovalStatus = Literal["pending", "approved", "rejected", "changes_requested", "withdrawn"]


class ApprovalItem(BaseModel):
    id: UUID
    status: str
    case_id: UUID
    case_number: str
    client_name: str
    consumer_name: str
    title: str  # the lifecycle step, e.g. "Attorney pre-demand review and sign-off"
    stage: str | None
    step: str | None
    approval_type: str
    rule: str | None
    approver_roles: list[str]
    summary: str | None
    requested_at: datetime
    decided_at: datetime | None
    reviewer: UserRef | None
    can_decide: bool  # pending and the signed-in user has one of the approver roles


class CaseSnapshot(BaseModel):
    """What the reviewer needs at a glance (full details are on the case page)."""

    status: str
    lifecycle_stage: str
    creditor: str | None
    current_balance: str | None
    charge_off_date: str | None
    product: str | None


class ApprovalDetail(ApprovalItem):
    review_notes: str | None
    case: CaseSnapshot
    checklist: ChecklistView | None
    holds: list[HoldView]
    documents: list[DocumentRef]


async def list_approvals(
    session: AsyncSession,
    principal: Principal,
    *,
    status: ApprovalStatus = "pending",
    case_id: UUID | None = None,
    limit: int = 100,
) -> list[ApprovalItem]:
    query = (
        select(Approval, Case, Client.name, Consumer.legal_name, AgentTask)
        .join(Case, Case.id == Approval.case_id)
        .join(Client, Client.id == Case.client_id)
        .join(Account, Account.id == Case.account_id)
        .join(Consumer, Consumer.id == Account.consumer_id)
        .outerjoin(AgentTask, AgentTask.id == Approval.target_id)
        .where(Approval.status == status)
        .order_by(Approval.requested_at if status == "pending" else Approval.decided_at.desc())
        .limit(limit)
    )
    if case_id is not None:
        query = query.where(Approval.case_id == case_id)
    rows = (await session.execute(query)).all()
    roles = await _approver_roles(session)
    users = await users_by_id(session, {a.reviewer_user_id for a, *_ in rows})
    return [
        _item(approval, case, client, consumer, task, roles, users, principal)
        for approval, case, client, consumer, task in rows
    ]


async def get_approval(
    session: AsyncSession, principal: Principal, approval_id: UUID
) -> ApprovalDetail:
    row = (
        await session.execute(
            select(Approval, Case, Client.name, Consumer.legal_name, AgentTask, Account)
            .join(Case, Case.id == Approval.case_id)
            .join(Client, Client.id == Case.client_id)
            .join(Account, Account.id == Case.account_id)
            .join(Consumer, Consumer.id == Account.consumer_id)
            .outerjoin(AgentTask, AgentTask.id == Approval.target_id)
            .where(Approval.id == approval_id)
        )
    ).one_or_none()
    if row is None:
        raise NotFoundError(f"Approval {approval_id} not found")
    approval, case, client, consumer, task, account = row
    roles = await _approver_roles(session)
    users = await users_by_id(session, {approval.reviewer_user_id})
    item = _item(approval, case, client, consumer, task, roles, users, principal)
    return ApprovalDetail(
        **item.model_dump(),
        review_notes=approval.review_notes,
        case=CaseSnapshot(
            status=case.status,
            lifecycle_stage=case.lifecycle_stage,
            creditor=account.creditor_name,
            current_balance=money(account.current_balance),
            charge_off_date=(
                account.charge_off_date.isoformat() if account.charge_off_date else None
            ),
            product=account.product_code,
        ),
        checklist=await _checklist_behind(session, task),
        holds=await holds_for(session, case.id),
        documents=await documents_for(session, case.id),
    )


async def _checklist_behind(session: AsyncSession, task: AgentTask | None) -> ChecklistView | None:
    """The agent run the approval step was requested after (e.g. the pre-demand checklist)."""
    context_id = (task.result_refs or {}).get("context_task_id") if task else None
    if not context_id:
        return None
    context = await session.get(AgentTask, UUID(context_id))
    execution_id = (context.result_refs or {}).get("execution_id") if context else None
    return await checklist_for_execution(session, UUID(execution_id) if execution_id else None)


async def _approver_roles(session: AsyncSession) -> dict[str, list[str]]:
    rules = await load_rule_set(session)
    return {
        key: [str(r) for r in rule.parameters.get("approver_roles", [])]
        for key, rule in rules.rules.items()
        if rule.enforcement_type == "require_approval"
    }


def _item(
    approval: Approval,
    case: Case,
    client: str,
    consumer: str,
    task: AgentTask | None,
    roles: dict[str, list[str]],
    users: dict[UUID, UserRef],
    principal: Principal,
) -> ApprovalItem:
    refs = (task.result_refs or {}) if task else {}
    inputs = (task.input_refs or {}) if task else {}
    rule_key = refs.get("approval_rule")
    approver_roles = roles.get(rule_key, []) if rule_key else []
    return ApprovalItem(
        id=approval.id,
        status=approval.status,
        case_id=case.id,
        case_number=case.case_number,
        client_name=client,
        consumer_name=consumer,
        title=refs.get("step") or (task.title if task else approval.approval_type),
        stage=inputs.get("stage"),
        step=inputs.get("step"),
        approval_type=approval.approval_type,
        rule=refs.get("rule"),
        approver_roles=approver_roles,
        summary=approval.request_summary,
        requested_at=approval.requested_at,
        decided_at=approval.decided_at,
        reviewer=users.get(approval.reviewer_user_id) if approval.reviewer_user_id else None,
        can_decide=approval.status == "pending" and principal.has_any(set(approver_roles)),
    )
