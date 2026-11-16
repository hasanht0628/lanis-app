"""Case assessment -> proposed action -> human approval -> re-checked execution.

Steps (each idempotent - Temporal activities run at least once; the run id comes from the caller):
  prepare_assessment -> active agent definition + run record (`agent_executions`, with Temporal ids)
  (agent run)        -> reads the case through read-only tools, recommends ONE action
  record_proposal    -> `case_assessment.completed` event (history) + `agent_tasks` row (the
                        proposed action) + `approvals` row if the firm rule requires approval
  record_decision    -> reviewer decision on the approval (role-checked here AND by DB trigger)
  execute_action     -> re-checks approval, rule and case holds NOW, then performs the narrow
                        internal action (create a hold / compliance check / record the review)
  close_task         -> rejection or revision request: the task ends, nothing is executed

The agent proposes; firm rules (`agent_action.*` in policy_rules) decide whether it needs
approval and whether it may run; an action with no rule is denied.
Logs carry IDs and counts only - never prompts, records or model output.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

import structlog
from pydantic import BaseModel
from pydantic_ai.models import Model
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import DBAPIError

from app.agents.case_assessment.agent import (
    STABLE_NAME,
    build_instructions,
    build_user_prompt,
    case_assessment_agent,
)
from app.agents.case_assessment.contracts import AssessmentDeps, CaseAssessment
from app.agents.case_assessment.tools import set_tool_database
from app.agents.errors import agent_error_code
from app.agents.models import build_model, build_model_settings, describe_model
from app.core.config import LlmSettings
from app.core.errors import (
    ConfigurationError,
    ConflictError,
    NotFoundError,
    PermanentBusinessError,
    PermissionDeniedError,
    TransientError,
)
from app.db.models import (
    AgentDefinition,
    AgentExecution,
    AgentTask,
    Approval,
    Case,
    CaseEvent,
    CaseHold,
    ComplianceCheck,
    User,
)
from app.db.session import Database
from app.rules.repository import load_rule_set
from app.workflows.contracts.assessment import (
    APPROVAL_STATUS_FOR,
    ActionOutcome,
    DecisionInput,
    DecisionRecorded,
    PreparedAssessment,
    ProposalResult,
)

log = structlog.get_logger(__name__)

COMPLETED_EVENT = "case_assessment.completed"
FAILED_EVENT = "case_assessment.failed"
EVENT_SCHEMA_VERSION = 1
APPROVAL_TYPE = "agent_action"


class AssessmentFailedError(PermanentBusinessError):
    """The assessment could not be produced; retrying the same input will not help."""

    def __init__(self, error_code: str) -> None:
        super().__init__(f"Case assessment failed ({error_code})")
        self.error_code = error_code


class AssessmentUnavailableError(TransientError):
    """The model provider is temporarily unavailable; the assessment may succeed later."""

    def __init__(self, error_code: str) -> None:
        super().__init__(f"Case assessment temporarily unavailable ({error_code})")
        self.error_code = error_code


class AssessmentResult(BaseModel):
    execution_id: UUID
    case_event_id: UUID
    assessment: CaseAssessment
    model: dict[str, Any]
    usage: dict[str, int]
    proposal: ProposalResult | None = None


def _classify(exc: Exception) -> Exception:
    """Map an agent/provider failure to a (non-PII) application error."""
    code, transient = agent_error_code(exc)
    return AssessmentUnavailableError(code) if transient else AssessmentFailedError(code)


def _event(
    case_id: UUID, event_type: str, actor_type: str, correlation: UUID, payload: Any
) -> CaseEvent:
    return CaseEvent(
        case_id=case_id,
        event_type=event_type,
        event_schema_version=EVENT_SCHEMA_VERSION,
        actor_type=actor_type,
        correlation_id=correlation,
        payload=payload,
    )


async def _active_definition(db: Database) -> AgentDefinition:
    async with db.session() as session:
        definition = await session.scalar(
            select(AgentDefinition)
            .where(AgentDefinition.stable_name == STABLE_NAME, AgentDefinition.active.is_(True))
            .order_by(AgentDefinition.version.desc())
            .limit(1)
        )
    if definition is None:
        raise ConfigurationError(f"No active agent definition '{STABLE_NAME}' - run `make seed`")
    return definition


# ---------------------------------------------------------------- prepare / record


async def prepare_assessment(
    db: Database,
    case_id: UUID,
    execution_id: UUID,
    *,
    llm: LlmSettings,
    durable: bool,
    workflow_id: str | None = None,
    run_id: str | None = None,
) -> PreparedAssessment:
    definition = await _active_definition(db)
    async with db.session() as session:
        if await session.get(Case, case_id) is None:
            raise NotFoundError(f"Case {case_id} not found")
        await session.execute(
            insert(AgentExecution)
            .values(
                id=execution_id,
                case_id=case_id,
                agent_definition_id=definition.id,
                status="running",
                temporal_workflow_id=workflow_id,
                temporal_run_id=run_id,
                started_at=func.now(),
            )
            .on_conflict_do_nothing(index_elements=["id"])
        )
        await session.commit()
    log.info(
        "case_assessment.prepared",
        case_id=str(case_id),
        execution_id=str(execution_id),
        agent_version=definition.version,
    )
    return PreparedAssessment(
        execution_id=execution_id,
        case_id=case_id,
        definition_id=definition.id,
        stable_name=definition.stable_name,
        version=definition.version,
        system_prompt=definition.system_prompt,
        model=describe_model(llm),
        model_settings=dict(build_model_settings(llm, durable=durable)),
    )


async def record_proposal(
    db: Database,
    prepared: PreparedAssessment,
    assessment: CaseAssessment,
    usage: dict[str, int],
    *,
    revision_of_task_id: UUID | None = None,
) -> ProposalResult:
    """Assessment event + proposed-action task (+ approval if the rule requires one)."""
    action = assessment.recommended_action
    async with db.session() as session:
        existing = await session.scalar(
            select(AgentTask).where(
                AgentTask.input_refs["execution_id"].astext == str(prepared.execution_id)
            )
        )
        if existing is not None:  # repeated activity: return what was recorded
            approval = await session.scalar(
                select(Approval.id).where(Approval.target_id == existing.id)
            )
            return ProposalResult(
                case_event_id=UUID(existing.input_refs["assessment_event_id"]),
                task_id=existing.id,
                action=action,
                approval_id=approval,
                outcome_if_no_approval=existing.result_refs.get("outcome"),
            )

        rules = await load_rule_set(session)
        rule = rules.get(f"agent_action.{action}")
        event = _event(
            prepared.case_id,
            COMPLETED_EVENT,
            "agent",
            prepared.execution_id,
            {
                "assessment": assessment.model_dump(mode="json"),
                # Set by code, not by the model: every AI assessment needs attorney review.
                "requires_attorney_review": True,
                "agent": {
                    "stable_name": prepared.stable_name,
                    "version": prepared.version,
                    "definition_id": str(prepared.definition_id),
                },
                "model": prepared.model,
                "usage": usage,
            },
        )
        event.actor_id = prepared.execution_id
        event.source_reference = f"agent_executions:{prepared.execution_id}"
        session.add(event)
        await session.flush()

        if action == "insufficient_information":
            status, outcome, detail = "completed", "no_action", "Nothing to approve."
        elif rule is None:
            status, outcome, detail = "cancelled", "denied", "No firm rule allows this action."
        elif rule.enforcement_type != "require_approval":
            status, outcome, detail = "cancelled", "denied", f"Rule {rule.ref} does not allow it."
        else:
            status, outcome, detail = "waiting", None, "Awaiting approval."

        task = AgentTask(
            case_id=prepared.case_id,
            title=f"Proposed action: {action}",
            instructions=assessment.action_reasoning,
            assigned_agent_definition_id=prepared.definition_id,
            status=status,
            input_refs={
                "execution_id": str(prepared.execution_id),
                "assessment_event_id": str(event.id),
                **(
                    {"revision_of_task_id": str(revision_of_task_id)} if revision_of_task_id else {}
                ),
            },
            result_refs={
                "recommended_action": action,
                "hold_reason": assessment.hold_reason,
                "rule": rule.ref if rule else None,
                "outcome": outcome,
                "detail": detail,
            },
            completed_at=func.now() if status in ("completed", "cancelled") else None,
        )
        session.add(task)
        await session.flush()

        approval_id = None
        if status == "waiting":
            approval = Approval(
                case_id=prepared.case_id,
                approval_type=APPROVAL_TYPE,
                target_type="agent_task",
                target_id=task.id,
                requested_by_agent_execution_id=prepared.execution_id,
                status="pending",
                request_summary=f"{action}: {assessment.action_reasoning}"[:2000],
            )
            session.add(approval)
            await session.flush()
            approval_id = approval.id
        else:
            session.add(
                _event(
                    prepared.case_id,
                    f"agent_action.{outcome}",
                    "system",
                    prepared.execution_id,
                    {"task_id": str(task.id), "action": action, "detail": detail},
                )
            )
        await session.execute(
            update(AgentExecution)
            .where(AgentExecution.id == prepared.execution_id)
            .values(status="completed", finished_at=func.now())
        )
        await session.commit()
    log.info(
        "case_assessment.proposed",
        case_id=str(prepared.case_id),
        execution_id=str(prepared.execution_id),
        action=action,
        needs_approval=approval_id is not None,
        **usage,
    )
    return ProposalResult(
        case_event_id=event.id,
        task_id=task.id,
        action=action,
        approval_id=approval_id,
        outcome_if_no_approval=outcome,  # type: ignore[arg-type]
    )


async def record_failure(db: Database, prepared: PreparedAssessment, error_code: str) -> None:
    async with db.session() as session:
        existing = await session.scalar(
            select(CaseEvent.id).where(
                CaseEvent.correlation_id == prepared.execution_id,
                CaseEvent.event_type.in_([FAILED_EVENT, COMPLETED_EVENT]),
            )
        )
        if existing is None:
            event = _event(
                prepared.case_id,
                FAILED_EVENT,
                "agent",
                prepared.execution_id,
                {"error_code": error_code},
            )
            event.actor_id = prepared.execution_id
            event.source_reference = f"agent_executions:{prepared.execution_id}"
            session.add(event)
            await session.execute(
                update(AgentExecution)
                .where(AgentExecution.id == prepared.execution_id)
                .values(status="failed", finished_at=func.now())
            )
            await session.commit()
    log.warning(
        "case_assessment.failed",
        case_id=str(prepared.case_id),
        execution_id=str(prepared.execution_id),
        error_code=error_code,
    )


# ---------------------------------------------------------------- decision


async def record_decision(db: Database, params: DecisionInput) -> DecisionRecorded:
    """Persist a reviewer's decision. Idempotent for the same reviewer + decision."""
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

        reviewer = await session.get(User, params.reviewer_user_id)
        task = await session.get(AgentTask, approval.target_id)
        rules = await load_rule_set(session)
        refs = (task.result_refs or {}) if task else {}
        # Agent proposals: `agent_action.<action>`; lifecycle approval steps name their rule.
        action = refs.get("recommended_action") or refs.get("step")
        rule_key = refs.get("approval_rule") or (
            f"agent_action.{refs['recommended_action']}" if refs.get("recommended_action") else None
        )
        rule = rules.get(rule_key) if rule_key else None
        allowed_roles = set(rule.parameters.get("approver_roles", [])) if rule else set()
        if reviewer is None or reviewer.status != "active":
            raise PermissionDeniedError("Reviewer must be an active user")
        if not allowed_roles & set(reviewer.roles):
            raise PermissionDeniedError(
                f"Reviewer lacks a role allowed to decide {action} ({sorted(allowed_roles)})"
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
                _event(
                    approval.case_id,
                    f"approval.{status}",
                    "human",
                    approval.id,
                    {"approval_id": str(approval.id), "task_id": str(approval.target_id)},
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


# ---------------------------------------------------------------- execute / close


async def execute_action(db: Database, task_id: UUID, approval_id: UUID) -> ActionOutcome:
    """Re-check everything NOW, then carry out the approved action exactly once."""
    async with db.session() as session:
        task = await session.scalar(
            select(AgentTask).where(AgentTask.id == task_id).with_for_update()
        )
        approval = await session.get(Approval, approval_id)
        if task is None or approval is None or approval.target_id != task_id:
            raise NotFoundError("Task / approval mismatch")
        refs = dict(task.result_refs or {})
        if task.status in ("completed", "blocked"):  # repeated activity
            return ActionOutcome(
                outcome=refs.get("outcome", "executed"),
                detail=refs.get("detail", ""),
                created=refs.get("created", {}),
            )

        action = refs["recommended_action"]
        rule = (await load_rule_set(session)).get(f"agent_action.{action}")
        blocker = None
        if approval.status != "approved":
            blocker = f"Approval is {approval.status}, not approved."
        elif rule is None:
            blocker = "The rule allowing this action is no longer in force."
        else:
            active_holds = (
                await session.scalars(
                    select(CaseHold).where(
                        CaseHold.case_id == task.case_id, CaseHold.status == "active"
                    )
                )
            ).all()
            restricting = [h for h in active_holds if rule.capability in h.restricted_capabilities]
            if restricting:
                blocker = (
                    f"Blocked by active hold(s): {', '.join(h.hold_type for h in restricting)}."
                )

        created: dict[str, str] = {}
        if blocker is not None:
            outcome, detail, status = "blocked", blocker, "blocked"
        else:
            assert rule is not None
            if action == "place_on_hold":
                hold = CaseHold(
                    case_id=task.case_id,
                    hold_type="agent_proposed_hold",
                    reason=refs.get("hold_reason") or task.instructions,
                    restricted_capabilities=list(rule.parameters.get("hold_restricts", [])),
                )
                session.add(hold)
                await session.flush()
                created["case_holds"] = str(hold.id)
            elif action == "request_compliance_review":
                check = ComplianceCheck(
                    case_id=task.case_id,
                    check_type="agent_requested_review",
                    status="requested",
                    metadata_={"task_id": str(task.id), "approval_id": str(approval.id)},
                )
                session.add(check)
                await session.flush()
                created["compliance_checks"] = str(check.id)
            # request_human_review: the approval itself is the review - nothing else to create.
            outcome, detail, status = "executed", f"{action} carried out.", "completed"

        await session.execute(
            update(AgentTask)
            .where(AgentTask.id == task.id)
            .values(
                status=status,
                completed_at=func.now(),
                result_refs={**refs, "outcome": outcome, "detail": detail, "created": created},
            )
        )
        session.add(
            _event(
                task.case_id,
                f"agent_action.{outcome}",
                "system",
                approval.id,
                {"task_id": str(task.id), "action": action, "detail": detail, "created": created},
            )
        )
        await session.commit()
    log.info("agent_action.finished", task_id=str(task_id), action=action, outcome=outcome)
    return ActionOutcome(outcome=outcome, detail=detail, created=created)  # type: ignore[arg-type]


async def close_task(db: Database, task_id: UUID, approval_id: UUID) -> ActionOutcome:
    """Rejected or changes requested: end the task; the action is never executed."""
    async with db.session() as session:
        task = await session.get(AgentTask, task_id)
        approval = await session.get(Approval, approval_id)
        if task is None or approval is None:
            raise NotFoundError("Task / approval not found")
        outcome = "rejected" if approval.status == "rejected" else "revision_requested"
        if task.status != "cancelled":
            await session.execute(
                update(AgentTask)
                .where(AgentTask.id == task.id)
                .values(
                    status="cancelled",
                    completed_at=func.now(),
                    result_refs={**(task.result_refs or {}), "outcome": outcome},
                )
            )
            session.add(
                _event(
                    task.case_id,
                    f"agent_action.{outcome}",
                    "system",
                    approval.id,
                    {"task_id": str(task.id), "approval_id": str(approval.id)},
                )
            )
            await session.commit()
    return ActionOutcome(outcome="rejected", detail=outcome)


def usage_of(run: Any) -> dict[str, int]:
    return {
        "input_tokens": run.usage.input_tokens,
        "output_tokens": run.usage.output_tokens,
        "requests": run.usage.requests,
    }


# ---------------------------------------------------------------- direct (non-durable) path


async def assess_case(
    db: Database,
    case_id: UUID,
    *,
    llm: LlmSettings,
    model: Model | None = None,
) -> AssessmentResult:
    """Assess one case in-process (no Temporal) and record the proposal.

    Cannot wait for a human: use the durable CaseAssessmentWorkflow for approvals.
    """
    model = model or build_model(llm)  # fails fast on missing config, before any DB writes
    set_tool_database(db)
    prepared = await prepare_assessment(db, case_id, uuid4(), llm=llm, durable=False)
    try:
        run = await case_assessment_agent.run(
            build_user_prompt(case_id),
            deps=AssessmentDeps(case_id=case_id),
            model=model,
            instructions=build_instructions(prepared.system_prompt, None),
            model_settings=prepared.model_settings,  # type: ignore[arg-type]
        )
    except Exception as exc:
        error = _classify(exc)
        await record_failure(db, prepared, getattr(error, "error_code", "internal_error"))
        log.warning("case_assessment.error", error_type=type(exc).__name__)
        raise error from None
    usage = usage_of(run)
    proposal = await record_proposal(db, prepared, run.output, usage)
    return AssessmentResult(
        execution_id=prepared.execution_id,
        case_event_id=proposal.case_event_id,
        assessment=run.output,
        model=prepared.model,
        usage=usage,
        proposal=proposal,
    )
