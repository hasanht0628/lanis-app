"""Payloads for the case lifecycle workflow, its activities and its updates (IDs, no PII)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field

# Outcome used internally when a step is cut short by a hold that routes the case elsewhere.
INTERRUPTED = "__interrupted__"

LifecycleState = Literal[
    "starting",
    "running",
    "blocked",  # a hold restricts what the current step needs: waiting for its release
    "awaiting_approval",
    "waiting",  # a timer (e.g. the pre-suit period)
    "escalated",  # off the map: waiting for a person to choose where the case continues
    "ended",
]


class LifecycleInput(BaseModel):
    case_id: UUID
    workflow_key: str | None = None  # None: the client's configured workflow (or the default)
    # Carried across continue-as-new:
    plan_id: UUID | None = None
    definition_id: UUID | None = None
    stage: str | None = None
    step: str | None = None
    visits: dict[str, int] = Field(default_factory=dict)
    feedback: str | None = None
    last_reviewer_id: UUID | None = None
    steps_run: int = 0


class LifecycleResult(BaseModel):
    case_id: UUID
    plan_id: UUID
    ending: str
    final_stage: str | None
    steps_run: int


class LifecycleProgress(BaseModel):
    workflow_key: str | None
    version: int | None
    plan_id: UUID | None
    state: LifecycleState
    stage: str | None
    step: str | None
    pending_approval_id: UUID | None = None
    waiting_until: datetime | None = None
    blocked_by: list[str] = Field(default_factory=list)
    escalation_reason: str | None = None
    ending: str | None = None
    steps_run: int = 0


# ---------------------------------------------------------------- plan and steps


class StartPlanInput(BaseModel):
    case_id: UUID
    plan_id: UUID
    workflow_key: str | None
    definition_id: UUID | None  # set on continue-as-new: keep the pinned version


class PlanStarted(BaseModel):
    plan_id: UUID
    definition_id: UUID
    workflow_key: str
    version: int
    definition: dict[str, Any]


class BeginStepInput(BaseModel):
    case_id: UUID
    plan_id: UUID
    task_id: UUID
    stage: str
    step: str
    kind: str
    title: str
    visit: int
    stage_changed: bool


class FinishStepInput(BaseModel):
    case_id: UUID
    task_id: UUID
    status: Literal["completed", "failed", "cancelled"]
    outcome: str
    detail: str = ""
    transition: str = ""
    refs: dict[str, str] = Field(default_factory=dict)


class StepResult(BaseModel):
    outcome: str
    detail: str = ""
    refs: dict[str, str] = Field(default_factory=dict)


class GateInput(BaseModel):
    case_id: UUID
    plan_id: UUID
    capabilities: list[str]


class HoldRef(BaseModel):
    id: UUID
    hold_type: str


class GateResult(BaseModel):
    allowed: bool
    blocking_holds: list[HoldRef] = Field(default_factory=list)
    missing_signoffs: list[str] = Field(default_factory=list)


class StepInput(BaseModel):
    """Input of a check / integration / document / action step."""

    case_id: UUID
    plan_id: UUID
    task_id: UUID
    name: str  # check name / operation / template / action
    provider: str | None = None
    params: dict[str, Any] = Field(default_factory=dict)
    actor_user_id: UUID | None = None  # actions done on a person's decision
    as_of: datetime | None = None  # workflow time when the step ran (document data, mail date)


class DeadlineInput(BaseModel):
    case_id: UUID
    task_id: UUID
    rule_key: str


class DeadlineInfo(BaseModel):
    deadline_id: UUID
    due_at: datetime
    rule_ref: str


class RequestApprovalInput(BaseModel):
    case_id: UUID
    plan_id: UUID
    task_id: UUID
    rule_key: str
    title: str
    context_task_id: UUID | None = None  # e.g. the checklist the attorney reviews


class DocumentApprovalInput(BaseModel):
    """A document_approval step: approve the document an earlier step generated."""

    case_id: UUID
    plan_id: UUID
    task_id: UUID
    document_step: str
    title: str


class DocumentApprovalRequest(BaseModel):
    """Either the approval to wait for, or `not_required` (approved_once: covered already)."""

    approval_id: UUID | None = None
    not_required: bool = False
    detail: str = ""
    refs: dict[str, str] = Field(default_factory=dict)


class OpenHoldInput(BaseModel):
    case_id: UUID
    request_id: UUID  # idempotency key (becomes the case event's id)
    hold_type: str
    title: str
    restricts: list[str]
    source: Literal["step", "event"]
    source_task_id: UUID | None = None
    event_type: str | None = None
    reported_by_user_id: UUID | None = None
    note: str | None = Field(default=None, max_length=2000)


class EscalateInput(BaseModel):
    case_id: UUID
    plan_id: UUID
    task_id: UUID
    reason: str
    stage: str | None


class FinishPlanInput(BaseModel):
    case_id: UUID
    plan_id: UUID
    ending: str
    title: str
    case_status: str
    closure_reason: str | None


# ---------------------------------------------------------------- agent steps


class PrepareAgentInput(BaseModel):
    case_id: UUID
    task_id: UUID
    agent: str
    execution_id: UUID


class PreparedAgent(BaseModel):
    execution_id: UUID
    definition_id: UUID
    version: int
    system_prompt: str
    model: dict[str, Any]
    model_settings: dict[str, Any]


class RecordAgentResultInput(BaseModel):
    case_id: UUID
    task_id: UUID
    prepared: PreparedAgent
    output: dict[str, Any]
    usage: dict[str, int] = Field(default_factory=dict)


class RecordAgentFailureInput(BaseModel):
    case_id: UUID
    task_id: UUID
    prepared: PreparedAgent
    error_code: str
    usage: dict[str, int] = Field(default_factory=dict)  # tokens spent before it failed


# ---------------------------------------------------------------- updates (from people)


class ReportEventInput(BaseModel):
    event_type: str
    reported_by_user_id: UUID
    note: str | None = Field(default=None, max_length=2000)


class EventReported(BaseModel):
    event_type: str
    hold: HoldRef


class ReleaseHoldInput(BaseModel):
    hold_id: UUID
    user_id: UUID
    notes: str | None = Field(default=None, max_length=2000)


class ReleaseHoldRequest(BaseModel):
    """Activity input: the update plus who may release each hold type (from the definition)."""

    case_id: UUID
    hold_id: UUID
    user_id: UUID
    notes: str | None
    release_roles: dict[str, list[str]]
    default_release_roles: list[str]


class HoldReleased(BaseModel):
    hold_id: UUID
    hold_type: str


class ResumeInput(BaseModel):
    target: str  # stage:<key> | step:<id> | end:<ending>
    user_id: UUID
    notes: str | None = Field(default=None, max_length=2000)


class RecordResumeInput(BaseModel):
    case_id: UUID
    task_id: UUID
    target: str
    user_id: UUID
    notes: str | None


class ResumeRecorded(BaseModel):
    target: str
    user_id: UUID
