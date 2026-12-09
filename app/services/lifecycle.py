"""Case lifecycle bookkeeping: plans, steps, the can-act gate, holds, approvals, escalations, end.

Every function is idempotent (Temporal activities run at least once): ids come from the workflow
(`workflow.uuid4()`), inserts use ON CONFLICT DO NOTHING, and repeated calls return what was
recorded the first time.

Records:
* `agent_plans`   one per lifecycle run of a case; `plan` pins the workflow definition version
* `agent_tasks`   one per step executed (+ one per escalation), linked to the plan
* `case_events`   the history: stage entered, step completed, holds, approvals, escalations, end
* `case_holds`, `approvals`, `cases.lifecycle_stage` / `status`
Logs carry ids and codes only.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import structlog
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert

from app.agents.models import build_model_settings, describe_model
from app.agents.pre_demand.contracts import ChecklistResult
from app.core.config import LlmSettings
from app.core.errors import (
    ConfigurationError,
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
)
from app.db.models import (
    AgentDefinition,
    AgentExecution,
    AgentPlan,
    AgentTask,
    Approval,
    Case,
    CaseEvent,
    CaseHold,
    Client,
    User,
)
from app.db.session import Database
from app.lifecycle.repository import definition_by_id, definition_in_force, workflow_key_for
from app.rules.repository import load_rule_set
from app.workflows.contracts.lifecycle import (
    BeginStepInput,
    EscalateInput,
    FinishPlanInput,
    FinishStepInput,
    GateInput,
    GateResult,
    HoldRef,
    HoldReleased,
    OpenHoldInput,
    PlanStarted,
    PrepareAgentInput,
    PreparedAgent,
    RecordAgentFailureInput,
    RecordAgentResultInput,
    RecordResumeInput,
    ReleaseHoldRequest,
    RequestApprovalInput,
    ResumeRecorded,
    StartPlanInput,
    StepResult,
)

log = structlog.get_logger(__name__)

EVENT_SCHEMA_VERSION = 1
SIGNOFF_PREFIX = "lifecycle.signoff."
# Who may report events, resume an escalated case.
REPORTER_ROLES = {"operator", "reviewer", "attorney", "firm_admin"}
RESUME_ROLES = {"attorney", "reviewer", "firm_admin"}


def _event(
    case_id: UUID,
    event_type: str,
    payload: dict[str, Any],
    *,
    actor_type: str = "system",
    actor_id: UUID | None = None,
    correlation: UUID | None = None,
    event_id: UUID | None = None,
) -> CaseEvent:
    event = CaseEvent(
        case_id=case_id,
        event_type=event_type,
        event_schema_version=EVENT_SCHEMA_VERSION,
        actor_type=actor_type,
        actor_id=actor_id,
        correlation_id=correlation,
        payload=payload,
    )
    if event_id is not None:
        event.id = event_id
    return event


async def _event_exists(session: Any, correlation: UUID, event_type: str) -> bool:
    found = await session.scalar(
        select(CaseEvent.id).where(
            CaseEvent.correlation_id == correlation, CaseEvent.event_type == event_type
        )
    )
    return found is not None


async def _require_user(session: Any, user_id: UUID, roles: set[str], what: str) -> User:
    user = await session.get(User, user_id)
    if user is None or user.status != "active":
        raise PermissionDeniedError(f"{what}: the user must be an active user")
    if not roles & set(user.roles):
        raise PermissionDeniedError(f"{what}: needs one of the roles {sorted(roles)}")
    return user


# ---------------------------------------------------------------- plan


async def start_plan(
    db: Database, params: StartPlanInput, *, workflow_id: str | None = None
) -> PlanStarted:
    async with db.session() as session:
        case = await session.get(Case, params.case_id)
        if case is None:
            raise NotFoundError(f"Case {params.case_id} not found")
        if params.definition_id is not None:
            definition = await definition_by_id(session, params.definition_id)
        else:
            client = await session.get(Client, case.client_id)
            assert client is not None
            key = workflow_key_for(client, params.workflow_key)
            definition = await definition_in_force(session, key, case.client_id)

        existing = await session.get(AgentPlan, params.plan_id)
        if existing is None:
            # One lifecycle per case at a time (the workflow id guarantees it in Temporal);
            # an older plan left active by a terminated run is superseded.
            await session.execute(
                update(AgentPlan)
                .where(AgentPlan.case_id == case.id, AgentPlan.status == "active")
                .values(status="superseded")
            )
            await session.execute(
                insert(AgentPlan)
                .values(
                    id=params.plan_id,
                    case_id=case.id,
                    goal=f"Run the case through: {definition.title}",
                    plan={
                        "workflow_key": definition.workflow_key,
                        "workflow_version": definition.version,
                        "workflow_definition_id": str(definition.id),
                        "definition_sha256": definition.definition_sha256,
                        "temporal_workflow_id": workflow_id,
                    },
                    status="active",
                    rationale_summary="Deterministic workflow definition (not agent-generated).",
                )
                .on_conflict_do_nothing(index_elements=["id"])
            )
            session.add(
                _event(
                    case.id,
                    "lifecycle.started",
                    {
                        "plan_id": str(params.plan_id),
                        "workflow": f"{definition.workflow_key}@v{definition.version}",
                    },
                    correlation=params.plan_id,
                )
            )
            await session.commit()
    log.info(
        "lifecycle.started",
        case_id=str(params.case_id),
        plan_id=str(params.plan_id),
        workflow=f"{definition.workflow_key}@v{definition.version}",
    )
    return PlanStarted(
        plan_id=params.plan_id,
        definition_id=definition.id,
        workflow_key=definition.workflow_key,
        version=definition.version,
        definition=definition.definition,
    )


async def begin_step(db: Database, params: BeginStepInput) -> None:
    async with db.session() as session:
        result = await session.execute(
            insert(AgentTask)
            .values(
                id=params.task_id,
                case_id=params.case_id,
                plan_id=params.plan_id,
                title=f"{params.stage}/{params.step}: {params.title}"[:500],
                status="running",
                input_refs={
                    "stage": params.stage,
                    "step": params.step,
                    "kind": params.kind,
                    "visit": params.visit,
                },
            )
            .on_conflict_do_nothing(index_elements=["id"])
        )
        if result.rowcount and params.stage_changed:  # type: ignore[attr-defined]
            await session.execute(
                update(Case).where(Case.id == params.case_id).values(lifecycle_stage=params.stage)
            )
            session.add(
                _event(
                    params.case_id,
                    "lifecycle.stage_entered",
                    {"stage": params.stage, "plan_id": str(params.plan_id)},
                    correlation=params.task_id,
                )
            )
        await session.commit()


async def finish_step(db: Database, params: FinishStepInput) -> None:
    async with db.session() as session:
        task = await session.get(AgentTask, params.task_id)
        if task is None:
            raise NotFoundError(f"Task {params.task_id} not found")
        if await _event_exists(session, params.task_id, "lifecycle.step_completed"):
            return
        await session.execute(
            update(AgentTask)
            .where(AgentTask.id == task.id)
            .values(
                status=params.status,
                completed_at=func.now(),
                result_refs={
                    **(task.result_refs or {}),
                    "outcome": params.outcome,
                    "detail": params.detail,
                    "transition": params.transition,
                    **params.refs,
                },
            )
        )
        session.add(
            _event(
                params.case_id,
                "lifecycle.step_completed",
                {
                    "step": task.input_refs.get("step"),
                    "stage": task.input_refs.get("stage"),
                    "outcome": params.outcome,
                    "transition": params.transition,
                    "task_id": str(task.id),
                },
                correlation=params.task_id,
            )
        )
        await session.commit()


# ---------------------------------------------------------------- gate


async def can_act(db: Database, params: GateInput) -> GateResult:
    """May the case use these capabilities NOW? No blocking hold, every required sign-off exists.

    Sign-off rules (`lifecycle.signoff.*`) apply whatever the workflow definition says, so an
    edited definition cannot skip an attorney sign-off.
    """
    wanted = set(params.capabilities)
    async with db.session() as session:
        case = await session.get(Case, params.case_id)
        if case is None:
            raise NotFoundError(f"Case {params.case_id} not found")
        holds = (
            await session.scalars(
                select(CaseHold).where(
                    CaseHold.case_id == params.case_id, CaseHold.status == "active"
                )
            )
        ).all()
        blocking = [
            HoldRef(id=h.id, hold_type=h.hold_type)
            for h in holds
            if wanted & set(h.restricted_capabilities)
        ]
        missing: list[str] = []
        if case.status == "closed":
            missing.append("case is closed")
        rules = await load_rule_set(session)
        for rule in rules.rules.values():
            if not rule.rule_key.startswith(SIGNOFF_PREFIX) or rule.capability not in wanted:
                continue
            approval_rule = rule.parameters.get("approval_rule")
            signed = await session.scalar(
                select(Approval.id)
                .join(AgentTask, AgentTask.id == Approval.target_id)
                .where(
                    Approval.case_id == params.case_id,
                    Approval.status == "approved",
                    AgentTask.plan_id == params.plan_id,
                    AgentTask.result_refs["approval_rule"].astext == approval_rule,
                )
                .limit(1)
            )
            if signed is None:
                missing.append(f"{rule.ref}: no approved {approval_rule}")
    return GateResult(
        allowed=not blocking and not missing, blocking_holds=blocking, missing_signoffs=missing
    )


# ---------------------------------------------------------------- approvals


async def request_approval(db: Database, params: RequestApprovalInput) -> UUID:
    async with db.session() as session:
        existing = await session.scalar(
            select(Approval.id).where(
                Approval.target_id == params.task_id, Approval.status == "pending"
            )
        )
        if existing is not None:
            return existing
        rule = (await load_rule_set(session)).get(params.rule_key)
        if rule is None or rule.enforcement_type != "require_approval":
            raise ConfigurationError(f"No approval rule {params.rule_key!r} in force")
        approval_type = rule.parameters.get("approval_type")
        if not approval_type or not rule.parameters.get("approver_roles"):
            raise ConfigurationError(f"{rule.ref} needs approval_type and approver_roles")
        task = await session.get(AgentTask, params.task_id)
        if task is None:
            raise NotFoundError(f"Task {params.task_id} not found")
        summary = params.title
        if params.context_task_id is not None:
            context = await session.get(AgentTask, params.context_task_id)
            if context is not None and context.result_refs.get("summary"):
                summary = f"{params.title}\n{context.result_refs['summary']}"
        await session.execute(
            update(AgentTask)
            .where(AgentTask.id == task.id)
            .values(
                status="waiting",
                result_refs={
                    **(task.result_refs or {}),
                    "approval_rule": params.rule_key,
                    "rule": rule.ref,
                    "step": params.title,
                    **(
                        {"context_task_id": str(params.context_task_id)}
                        if params.context_task_id
                        else {}
                    ),
                    **({"choices_spec": params.choices} if params.choices else {}),
                },
            )
        )
        approval = Approval(
            case_id=params.case_id,
            approval_type=approval_type,
            target_type="agent_task",
            target_id=params.task_id,
            status="pending",
            request_summary=summary[:2000],
        )
        session.add(approval)
        await session.flush()
        session.add(
            _event(
                params.case_id,
                "approval.requested",
                {"approval_id": str(approval.id), "rule": rule.ref, "task_id": str(task.id)},
                correlation=approval.id,
            )
        )
        await session.commit()
        return approval.id


async def withdraw_approval(db: Database, approval_id: UUID) -> None:
    """A hold routed the case elsewhere while it waited: the request no longer applies."""
    async with db.session() as session:
        approval = await session.get(Approval, approval_id)
        if approval is None or approval.status != "pending":
            return
        await session.execute(
            update(Approval).where(Approval.id == approval_id).values(status="withdrawn")
        )
        from app.services.document_approvals import withdraw_document_approval

        await withdraw_document_approval(session, approval)  # its document goes back to draft
        session.add(
            _event(
                approval.case_id,
                "approval.withdrawn",
                {"approval_id": str(approval_id)},
                correlation=approval_id,
            )
        )
        await session.commit()


# ---------------------------------------------------------------- holds


async def open_hold(db: Database, params: OpenHoldInput) -> HoldRef:
    async with db.session() as session:
        existing_event = await session.get(CaseEvent, params.request_id)
        if existing_event is not None:  # repeated activity
            hold = await session.scalar(
                select(CaseHold).where(CaseHold.source_event_id == params.request_id)
            )
            assert hold is not None
            return HoldRef(id=hold.id, hold_type=hold.hold_type)
        if params.reported_by_user_id is not None:
            # The event definition already says who may report it. Checking a second, shorter
            # list here rejected reporters record_event had just accepted (e.g. client_viewer).
            roles = set(params.reported_by_roles) or REPORTER_ROLES
            await _require_user(session, params.reported_by_user_id, roles, "Report")
        if params.reuse_for_event_id is not None:  # confirming a proposal: keep its hold
            reused = await proposal_hold(session, params.case_id, params.reuse_for_event_id)
            if reused is not None and reused.hold_type == params.hold_type:
                return HoldRef(id=reused.id, hold_type=reused.hold_type)
        event = _event(
            params.case_id,
            "hold.opened",
            {
                "hold_type": params.hold_type,
                "source": params.source,
                "event_type": params.event_type,
                "task_id": str(params.source_task_id) if params.source_task_id else None,
                "note": params.note,
                **(
                    {"reported_event_id": str(params.reported_event_id)}
                    if params.reported_event_id
                    else {}
                ),
            },
            actor_type="human" if params.reported_by_user_id else "system",
            actor_id=params.reported_by_user_id,
            correlation=params.source_task_id,
            event_id=params.request_id,
        )
        session.add(event)
        await session.flush()
        hold = CaseHold(
            case_id=params.case_id,
            hold_type=params.hold_type,
            reason=params.title if not params.note else f"{params.title}: {params.note}"[:2000],
            restricted_capabilities=list(params.restricts),
            source_event_id=event.id,
        )
        session.add(hold)
        await session.commit()
    log.info("hold.opened", case_id=str(params.case_id), hold_type=params.hold_type)
    return HoldRef(id=hold.id, hold_type=hold.hold_type)


async def proposal_hold(session: Any, case_id: UUID, reported_event_id: UUID) -> CaseHold | None:
    """The ACTIVE hold a report opened (its hold.opened event names the report)."""
    return await session.scalar(
        select(CaseHold)
        .join(CaseEvent, CaseEvent.id == CaseHold.source_event_id)
        .where(
            CaseHold.case_id == case_id,
            CaseHold.status == "active",
            CaseEvent.payload["reported_event_id"].astext == str(reported_event_id),
        )
        .limit(1)
    )


async def active_holds(db: Database, case_id: UUID) -> list[HoldRef]:
    """The case's active holds, oldest first."""
    async with db.session() as session:
        holds = (
            await session.scalars(
                select(CaseHold)
                .where(CaseHold.case_id == case_id, CaseHold.status == "active")
                .order_by(CaseHold.opened_at, CaseHold.id)
            )
        ).all()
    return [HoldRef(id=h.id, hold_type=h.hold_type) for h in holds]


async def release_hold(db: Database, params: ReleaseHoldRequest) -> HoldReleased:
    async with db.session() as session:
        hold = await session.scalar(
            select(CaseHold).where(CaseHold.id == params.hold_id).with_for_update()
        )
        if hold is None or hold.case_id != params.case_id:
            raise NotFoundError(f"Hold {params.hold_id} is not on this case")
        if hold.status != "active":
            if hold.resolved_by_user_id == params.user_id:  # repeated activity
                return HoldReleased(hold_id=hold.id, hold_type=hold.hold_type)
            raise ConflictError(f"Hold {hold.id} is already resolved")
        roles = set(params.release_roles.get(hold.hold_type, params.default_release_roles))
        if not roles:
            raise PermissionDeniedError(f"A {hold.hold_type} hold cannot be released")
        await _require_user(session, params.user_id, roles, f"Releasing a {hold.hold_type} hold")
        await session.execute(
            update(CaseHold)
            .where(CaseHold.id == hold.id)
            .values(status="resolved", resolved_at=func.now(), resolved_by_user_id=params.user_id)
        )
        session.add(
            _event(
                hold.case_id,
                "hold.released",
                {"hold_id": str(hold.id), "hold_type": hold.hold_type, "notes": params.notes},
                actor_type="human",
                actor_id=params.user_id,
                correlation=hold.id,
            )
        )
        await session.commit()
    log.info("hold.released", case_id=str(params.case_id), hold_type=hold.hold_type)
    return HoldReleased(hold_id=hold.id, hold_type=hold.hold_type)


# ---------------------------------------------------------------- escalation


async def escalate(db: Database, params: EscalateInput) -> None:
    """Off the map: a person decides where the case continues (a waiting human task)."""
    async with db.session() as session:
        result = await session.execute(
            insert(AgentTask)
            .values(
                id=params.task_id,
                case_id=params.case_id,
                plan_id=params.plan_id,
                title=f"Needs attention: {params.reason}"[:500],
                status="waiting",
                input_refs={"reason": params.reason, "stage": params.stage},
            )
            .on_conflict_do_nothing(index_elements=["id"])
        )
        if result.rowcount:  # type: ignore[attr-defined]
            session.add(
                _event(
                    params.case_id,
                    "lifecycle.escalated",
                    {"reason": params.reason, "task_id": str(params.task_id)},
                    correlation=params.task_id,
                )
            )
        await session.commit()
    log.warning("lifecycle.escalated", case_id=str(params.case_id), reason=params.reason)


async def record_resume(db: Database, params: RecordResumeInput) -> ResumeRecorded:
    async with db.session() as session:
        await _require_user(session, params.user_id, RESUME_ROLES, "Resuming a case")
        task = await session.get(AgentTask, params.task_id)
        if task is None:
            raise NotFoundError(f"Task {params.task_id} not found")
        if task.status != "completed":
            await session.execute(
                update(AgentTask)
                .where(AgentTask.id == task.id)
                .values(
                    status="completed",
                    assigned_user_id=params.user_id,
                    completed_at=func.now(),
                    result_refs={"resumed_to": params.target, "notes": params.notes},
                )
            )
            session.add(
                _event(
                    params.case_id,
                    "lifecycle.resumed",
                    {"target": params.target, "task_id": str(task.id), "notes": params.notes},
                    actor_type="human",
                    actor_id=params.user_id,
                    correlation=task.id,
                )
            )
            await session.commit()
    return ResumeRecorded(target=params.target, user_id=params.user_id)


# ---------------------------------------------------------------- end


async def finish_plan(db: Database, params: FinishPlanInput) -> None:
    async with db.session() as session:
        plan = await session.get(AgentPlan, params.plan_id)
        if plan is None:
            raise NotFoundError(f"Plan {params.plan_id} not found")
        if plan.status == "completed":
            return
        case = await session.get(Case, params.case_id)
        assert case is not None
        if case.status != "closed":
            values: dict[str, Any] = {"status": params.case_status}
            if params.case_status == "closed":
                values |= {"closed_at": func.now(), "closure_reason": params.closure_reason}
            await session.execute(update(Case).where(Case.id == case.id).values(**values))
        await session.execute(
            update(AgentPlan).where(AgentPlan.id == plan.id).values(status="completed")
        )
        session.add(
            _event(
                params.case_id,
                "lifecycle.ended",
                {"ending": params.ending, "title": params.title, "plan_id": str(plan.id)},
                correlation=plan.id,
            )
        )
        await session.commit()
    log.info("lifecycle.ended", case_id=str(params.case_id), ending=params.ending)


# ---------------------------------------------------------------- agent steps


async def prepare_agent(
    db: Database, params: PrepareAgentInput, *, llm: LlmSettings, workflow_id: str | None
) -> PreparedAgent:
    async with db.session() as session:
        definition = await session.scalar(
            select(AgentDefinition)
            .where(AgentDefinition.stable_name == params.agent, AgentDefinition.active.is_(True))
            .order_by(AgentDefinition.version.desc())
            .limit(1)
        )
        if definition is None:
            raise ConfigurationError(f"No active agent definition {params.agent!r} - `make seed`")
        await session.execute(
            insert(AgentExecution)
            .values(
                id=params.execution_id,
                case_id=params.case_id,
                task_id=params.task_id,
                agent_definition_id=definition.id,
                status="running",
                temporal_workflow_id=workflow_id,
                started_at=func.now(),
            )
            .on_conflict_do_nothing(index_elements=["id"])
        )
        await session.execute(
            update(AgentTask)
            .where(AgentTask.id == params.task_id)
            .values(assigned_agent_definition_id=definition.id)
        )
        await session.commit()
    return PreparedAgent(
        execution_id=params.execution_id,
        definition_id=definition.id,
        version=definition.version,
        system_prompt=definition.system_prompt,
        model=describe_model(llm),
        model_settings=dict(build_model_settings(llm, durable=True)),
    )


async def record_agent_result(db: Database, params: RecordAgentResultInput) -> StepResult:
    result = ChecklistResult.model_validate(params.output)
    outcome = result.outcome()  # computed by code, not chosen by the model
    flagged = [i.key for i in result.items if i.status != "supported"]
    async with db.session() as session:
        if not await _event_exists(session, params.prepared.execution_id, "checklist.prefilled"):
            session.add(
                _event(
                    params.case_id,
                    "checklist.prefilled",
                    {
                        "checklist": result.model_dump(mode="json"),
                        "outcome": outcome,
                        "requires_attorney_review": True,
                        "agent": {"version": params.prepared.version},
                        "model": params.prepared.model,
                        "usage": params.usage,
                    },
                    actor_type="agent",
                    actor_id=params.prepared.execution_id,
                    correlation=params.prepared.execution_id,
                )
            )
            task = await session.get(AgentTask, params.task_id)
            assert task is not None
            await session.execute(
                update(AgentTask)
                .where(AgentTask.id == task.id)
                .values(
                    result_refs={
                        **(task.result_refs or {}),
                        "summary": (
                            f"Checklist: {len(result.items) - len(flagged)}/{len(result.items)} "
                            f"supported" + (f"; check {', '.join(flagged)}" if flagged else "")
                        ),
                        "flagged_items": flagged,
                        "execution_id": str(params.prepared.execution_id),
                    }
                )
            )
            await session.execute(
                update(AgentExecution)
                .where(AgentExecution.id == params.prepared.execution_id)
                .values(status="completed", finished_at=func.now())
            )
            await session.commit()
    log.info("checklist.prefilled", case_id=str(params.case_id), outcome=outcome, **params.usage)
    return StepResult(outcome=outcome, detail=f"{len(flagged)} item(s) to check")


async def record_agent_failure(db: Database, params: RecordAgentFailureInput) -> None:
    async with db.session() as session:
        if await _event_exists(session, params.prepared.execution_id, "checklist.failed"):
            return
        session.add(
            _event(
                params.case_id,
                "checklist.failed",
                {"error_code": params.error_code, "usage": params.usage},
                actor_type="agent",
                actor_id=params.prepared.execution_id,
                correlation=params.prepared.execution_id,
            )
        )
        await session.execute(
            update(AgentExecution)
            .where(AgentExecution.id == params.prepared.execution_id)
            .values(status="failed", finished_at=func.now())
        )
        await session.commit()
