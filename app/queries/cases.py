"""Cases list and one case's full picture (records, lifecycle steps, holds, documents...)."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import NotFoundError
from app.db.models import (
    Account,
    AgentPlan,
    AgentTask,
    Approval,
    Case,
    CaseDeadline,
    CaseEvent,
    CaseHold,
    Client,
    Consumer,
    WorkflowDefinition,
)
from app.lifecycle.definition import WorkflowSpec
from app.queries.common import (
    DocumentRef,
    EventView,
    HoldView,
    Page,
    documents_for,
    holds_for,
    money,
    pending_approval_counts,
)

# ---------------------------------------------------------------- list


class CaseListItem(BaseModel):
    id: UUID
    case_number: str
    client_id: UUID
    client_name: str
    consumer_name: str
    status: str
    lifecycle_stage: str
    current_balance: str | None
    active_holds: list[str]
    pending_approvals: int
    needs_attention: bool
    updated_at: datetime


async def list_cases(
    session: AsyncSession,
    *,
    search: str | None = None,
    status: str | None = None,
    stage: str | None = None,
    client_id: UUID | None = None,
    hold: str | None = None,
    needs_attention: bool | None = None,
    limit: int = 50,
    offset: int = 0,
) -> Page[CaseListItem]:
    base = (
        select(Case, Client.name, Consumer.legal_name, Account.current_balance)
        .join(Client, Client.id == Case.client_id)
        .join(Account, Account.id == Case.account_id)
        .join(Consumer, Consumer.id == Account.consumer_id)
    )
    if search:
        like = f"%{search.strip()}%"
        base = base.where(or_(Case.case_number.ilike(like), Consumer.legal_name.ilike(like)))
    if status:
        base = base.where(Case.status == status)
    if stage:
        base = base.where(Case.lifecycle_stage == stage)
    if client_id:
        base = base.where(Case.client_id == client_id)
    if hold:
        base = base.where(
            select(CaseHold.id)
            .where(
                CaseHold.case_id == Case.id, CaseHold.status == "active", CaseHold.hold_type == hold
            )
            .exists()
        )
    escalated = (
        select(AgentTask.id)
        .where(
            AgentTask.case_id == Case.id,
            AgentTask.status == "waiting",
            AgentTask.input_refs.has_key("reason"),
        )
        .exists()
    )
    if needs_attention is not None:
        base = base.where(escalated if needs_attention else ~escalated)
    total = await session.scalar(select(func.count()).select_from(base.subquery()))
    rows = (
        await session.execute(
            base.add_columns(escalated.label("escalated"))
            .order_by(Case.updated_at.desc())
            .limit(limit)
            .offset(offset)
        )
    ).all()
    ids = [case.id for case, *_ in rows]
    holds = await _active_hold_types(session, ids)
    approvals = await pending_approval_counts(session, ids)
    items = [
        CaseListItem(
            id=case.id,
            case_number=case.case_number,
            client_id=case.client_id,
            client_name=client,
            consumer_name=consumer,
            status=case.status,
            lifecycle_stage=case.lifecycle_stage,
            current_balance=money(balance),
            active_holds=holds.get(case.id, []),
            pending_approvals=approvals.get(case.id, 0),
            needs_attention=bool(flag),
            updated_at=case.updated_at,
        )
        for case, client, consumer, balance, flag in rows
    ]
    return Page(items=items, total=total or 0, limit=limit, offset=offset)


async def _active_hold_types(session: AsyncSession, ids: list[UUID]) -> dict[UUID, list[str]]:
    if not ids:
        return {}
    rows = await session.execute(
        select(CaseHold.case_id, CaseHold.hold_type)
        .where(CaseHold.case_id.in_(ids), CaseHold.status == "active")
        .order_by(CaseHold.opened_at)
    )
    found: dict[UUID, list[str]] = {}
    for case_id, hold_type in rows.all():
        found.setdefault(case_id, []).append(hold_type)
    return found


# ---------------------------------------------------------------- detail


class ConsumerView(BaseModel):
    """Full contact details for staff. The SSN is never included."""

    name: str
    dob: date | None
    addresses: list[dict[str, Any]]
    phones: list[Any]
    emails: list[Any]
    identity_review_status: str


class AccountView(BaseModel):
    creditor: str | None
    product: str | None
    charge_off_date: date | None
    opening_balance: str | None
    current_balance: str | None
    currency: str
    client_reference: str | None  # the client's case id from the placement file
    data_quality_status: str


class StepView(BaseModel):
    task_id: UUID
    stage: str | None
    step: str | None
    kind: str | None
    title: str
    status: str
    outcome: str | None
    detail: str | None
    created_at: datetime
    completed_at: datetime | None
    approval_id: UUID | None = None
    approval_status: str | None = None
    execution_id: UUID | None = None
    document_id: UUID | None = None


class PlanView(BaseModel):
    id: UUID
    status: str
    workflow_key: str | None
    workflow_version: int | None
    temporal_workflow_id: str | None
    created_at: datetime
    steps: list[StepView]


class DeadlineView(BaseModel):
    id: UUID
    deadline_type: str
    due_at: datetime
    status: str
    rule: str | None


class Choice(BaseModel):
    value: str
    label: str


class CaseActions(BaseModel):
    """What a person can do to this case's running lifecycle (from its definition version)."""

    events: list[Choice]  # report an event -> opens its hold
    resume_targets: list[Choice]  # where an escalated case can continue


class CaseDetail(BaseModel):
    id: UUID
    case_number: str
    status: str
    lifecycle_stage: str
    opened_at: datetime
    closed_at: datetime | None
    closure_reason: str | None
    summary: dict[str, Any]
    client_id: UUID
    client_name: str
    consumer: ConsumerView
    account: AccountView
    plans: list[PlanView]  # newest first
    holds: list[HoldView]
    deadlines: list[DeadlineView]
    documents: list[DocumentRef]
    pending_approvals: int
    open_escalation: StepView | None
    actions: CaseActions


async def get_case(session: AsyncSession, case_id: UUID) -> CaseDetail:
    row = (
        await session.execute(
            select(Case, Client.name, Account, Consumer)
            .join(Client, Client.id == Case.client_id)
            .join(Account, Account.id == Case.account_id)
            .join(Consumer, Consumer.id == Account.consumer_id)
            .where(Case.id == case_id)
        )
    ).one_or_none()
    if row is None:
        raise NotFoundError(f"Case {case_id} not found")
    case, client_name, account, consumer = row
    contact = consumer.contact_data or {}
    plans = await _plans(session, case.id)
    escalation = next(
        (s for p in plans for s in p.steps if s.status == "waiting" and s.kind == "escalation"),
        None,
    )
    deadlines = (
        await session.scalars(
            select(CaseDeadline)
            .where(CaseDeadline.case_id == case.id)
            .order_by(CaseDeadline.due_at.desc())
        )
    ).all()
    return CaseDetail(
        id=case.id,
        case_number=case.case_number,
        status=case.status,
        lifecycle_stage=case.lifecycle_stage,
        opened_at=case.opened_at,
        closed_at=case.closed_at,
        closure_reason=case.closure_reason,
        summary=case.summary or {},
        client_id=case.client_id,
        client_name=client_name,
        consumer=ConsumerView(
            name=consumer.legal_name,
            dob=consumer.dob,
            addresses=list(contact.get("addresses") or []),
            phones=list(contact.get("phones") or []),
            emails=list(contact.get("emails") or []),
            identity_review_status=consumer.identity_review_status,
        ),
        account=AccountView(
            creditor=account.creditor_name,
            product=account.product_code,
            charge_off_date=account.charge_off_date,
            opening_balance=money(account.opening_balance),
            current_balance=money(account.current_balance),
            currency=account.currency,
            client_reference=account.original_ygc_case_id or account.external_account_id,
            data_quality_status=account.data_quality_status,
        ),
        plans=plans,
        holds=await holds_for(session, case.id),
        deadlines=[
            DeadlineView(
                id=d.id,
                deadline_type=d.deadline_type,
                due_at=d.due_at,
                status=d.status,
                rule=d.approved_rule_ref,
            )
            for d in deadlines
        ],
        documents=await documents_for(session, case.id),
        pending_approvals=(await pending_approval_counts(session, [case.id])).get(case.id, 0),
        open_escalation=escalation,
        actions=await _actions(session, plans),
    )


async def _plans(session: AsyncSession, case_id: UUID) -> list[PlanView]:
    plans = (
        await session.scalars(
            select(AgentPlan)
            .where(AgentPlan.case_id == case_id)
            .order_by(AgentPlan.created_at.desc())
        )
    ).all()
    if not plans:
        return []
    tasks = (
        await session.scalars(
            select(AgentTask)
            .where(AgentTask.plan_id.in_([p.id for p in plans]))
            .order_by(AgentTask.created_at)
        )
    ).all()
    # Step approvals target the task; document approvals target the document and the task
    # records the approval id (document_approval steps).
    # (Only document_approval steps: L01's generate step also names the approval covering it.)
    by_id = {UUID(t.result_refs["approval_id"]): t.id for t in tasks
             if (t.input_refs or {}).get("kind") == "document_approval"
             and (t.result_refs or {}).get("approval_id")}  # fmt: skip
    approvals: dict[UUID, Approval] = {}
    for approval in await session.scalars(
        select(Approval).where(
            or_(Approval.target_id.in_([t.id for t in tasks]), Approval.id.in_(list(by_id)))
        )
    ):
        approvals[by_id.get(approval.id, approval.target_id)] = approval
    by_plan: dict[UUID, list[StepView]] = {}
    for task in tasks:
        by_plan.setdefault(task.plan_id, []).append(_step(task, approvals.get(task.id)))  # type: ignore[arg-type]
    return [
        PlanView(
            id=p.id,
            status=p.status,
            workflow_key=(p.plan or {}).get("workflow_key"),
            workflow_version=(p.plan or {}).get("workflow_version"),
            temporal_workflow_id=(p.plan or {}).get("temporal_workflow_id"),
            created_at=p.created_at,
            steps=by_plan.get(p.id, []),
        )
        for p in plans
    ]


def _step(task: AgentTask, approval: Approval | None) -> StepView:
    inputs = task.input_refs or {}
    refs = task.result_refs or {}
    escalation = "reason" in inputs and "step" not in inputs
    execution = refs.get("execution_id")
    document = refs.get("document_id")
    prefix = f"{inputs.get('stage')}/{inputs.get('step')}: "
    title = task.title.removeprefix(prefix) if inputs.get("step") else task.title
    return StepView(
        task_id=task.id,
        stage=inputs.get("stage"),
        step=inputs.get("step"),
        kind="escalation" if escalation else inputs.get("kind"),
        title=title,
        status=task.status,
        outcome=refs.get("outcome"),
        detail=refs.get("summary") or refs.get("detail") or inputs.get("reason"),
        created_at=task.created_at,
        completed_at=task.completed_at,
        approval_id=approval.id if approval else None,
        approval_status=approval.status if approval else None,
        execution_id=UUID(execution) if execution else None,
        document_id=UUID(document) if document else None,
    )


async def _actions(session: AsyncSession, plans: list[PlanView]) -> CaseActions:
    if not plans:
        return CaseActions(events=[], resume_targets=[])
    plan = await session.get(AgentPlan, plans[0].id)
    definition_id = ((plan.plan or {}) if plan else {}).get("workflow_definition_id")
    row = await session.get(WorkflowDefinition, UUID(definition_id)) if definition_id else None
    if row is None:
        return CaseActions(events=[], resume_targets=[])
    spec = WorkflowSpec.model_validate(row.definition)
    targets = [Choice(value=f"stage:{s.key}", label=s.title) for s in spec.stages]
    targets += [Choice(value=f"end:{k}", label=e.title) for k, e in spec.endings.items()]
    return CaseActions(
        events=[Choice(value=k, label=e.title) for k, e in spec.events.items()],
        resume_targets=targets,
    )


# ---------------------------------------------------------------- events


async def case_events(
    session: AsyncSession, case_id: UUID, *, limit: int = 100, before: datetime | None = None
) -> list[EventView]:
    query = (
        select(CaseEvent)
        .where(CaseEvent.case_id == case_id)
        .order_by(CaseEvent.occurred_at.desc(), CaseEvent.recorded_at.desc())
        .limit(limit)
    )
    if before is not None:
        query = query.where(CaseEvent.occurred_at < before)
    return [
        EventView(
            id=e.id,
            event_type=e.event_type,
            actor_type=e.actor_type,
            actor_id=e.actor_id,
            occurred_at=e.occurred_at,
            payload=e.payload or {},
        )
        for e in await session.scalars(query)
    ]
