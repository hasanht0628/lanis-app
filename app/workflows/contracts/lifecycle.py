"""Payloads for the case lifecycle workflow, its activities and its updates (IDs, no PII)."""

from __future__ import annotations

from datetime import date, datetime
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


class BackgroundClock(BaseModel):
    """An open background deadline the workflow is timing (carried across continue-as-new)."""

    deadline_id: UUID
    due_at: datetime
    rule_ref: str
    opening: bool = False  # placeholder while open_background is in flight; not a real clock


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
    return_stage: str | None = None  # where a returning side stage goes back to (D43)
    return_step: str | None = None
    background: dict[str, BackgroundClock] = Field(default_factory=dict)  # open ones, by name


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
    background: dict[str, datetime] = Field(default_factory=dict)  # open ones: name -> due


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
    due_date: date | None = None
    explanation: list[str] = Field(default_factory=list)


class AwaitInput(BaseModel):
    """An await step: open its deadline and look for a matching event that already happened."""

    case_id: UUID
    task_id: UUID
    rule_key: str
    events: list[str]


class SeenEvent(BaseModel):
    event_id: UUID
    event_type: str
    occurred_on: date | None = None  # dated events: the day it happened


class AwaitOpened(BaseModel):
    deadline: DeadlineInfo
    # Verified, and dated from start_on through the deadline's due date.
    already: SeenEvent | None = None
    start_on: date  # counting start's calendar day in the case time zone
    # Events that already resolved an earlier run of this same deadline.
    consumed: list[UUID] = Field(default_factory=list)


class CloseDeadlineInput(BaseModel):
    deadline_id: UUID
    status: Literal["completed", "cancelled"]
    reason: str  # elapsed | event | interrupted
    event: SeenEvent | None = None


class RecordEventInput(BaseModel):
    """A reported event, written as a case event named after it (decision D38)."""

    case_id: UUID
    request_id: UUID  # idempotency key = the case event's id
    event_type: str
    title: str
    reported_by_roles: list[str]
    needs_verification: bool
    dated: bool
    source: Literal["person", "agent", "vendor"] = "person"
    reported_by_user_id: UUID | None = None
    source_reference: str | None = None
    occurred_on: date | None = None
    note: str | None = None
    details: dict[str, Any] = Field(default_factory=dict)
    court: bool = False  # also a court_activities row for the case's lawsuit
    confirms_event_id: UUID | None = None  # the unverified proposal this report confirms


class EventRecorded(BaseModel):
    event_id: UUID
    verified: bool
    occurred_at: datetime
    # D33: the event happened on or before an elapsed deadline that was waiting for it
    late_for_deadline: str | None = None


class BackgroundInput(BaseModel):
    """Open a background deadline (docs/litigation.md c), started by a verified event."""

    case_id: UUID
    request_id: UUID  # idempotency key
    name: str
    rule_key: str
    started_by_event_id: UUID
    closed_by: list[str]


class BackgroundElapsedInput(BaseModel):
    case_id: UUID
    deadline_id: UUID
    name: str


class RequestApprovalInput(BaseModel):
    case_id: UUID
    plan_id: UUID
    task_id: UUID
    rule_key: str
    title: str
    context_task_id: UUID | None = None  # e.g. the checklist the attorney reviews
    choices: str | None = None  # the step's choice spec (D45), checked when it is decided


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
    # Roles the event itself allows. Empty: the fixed reporter list (step-opened holds).
    reported_by_roles: list[str] = Field(default_factory=list)
    note: str | None = Field(default=None, max_length=2000)
    reported_event_id: UUID | None = None  # the report that opened it (named on hold.opened)
    reuse_for_event_id: UUID | None = None  # confirming: reuse the hold that report opened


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
    reported_by_user_id: UUID | None = None  # required when source = person
    note: str | None = Field(default=None, max_length=2000)
    occurred_on: date | None = None  # when it really happened (required for dated events)
    source: Literal["person", "agent", "vendor"] = "person"
    source_reference: str | None = Field(default=None, max_length=200)  # agent run / feed item
    details: dict[str, Any] = Field(default_factory=dict)  # the event's structured fields
    # A person confirming an inbound proposal (docs/inbound_documents.md): the proposal's
    # unverified event, whose hold the confirmation reuses instead of opening a second one.
    confirms_event_id: UUID | None = None


class EventReported(BaseModel):
    event_type: str
    hold: HoldRef | None = None  # events without a hold open none
    event_id: UUID | None = None
    verified: bool = True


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
