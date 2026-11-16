"""Payloads for the case assessment workflow, its activities and its approval update."""

from __future__ import annotations

from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field

from app.agents.case_assessment.contracts import CaseAssessment

MAX_REVISIONS = 2  # "request changes" rounds before the workflow stops

Decision = Literal["approve", "reject", "request_changes"]
APPROVAL_STATUS_FOR: dict[str, str] = {
    "approve": "approved",
    "reject": "rejected",
    "request_changes": "changes_requested",
}

WorkflowOutcome = Literal[
    "executed",  # approved, re-checked and carried out
    "blocked",  # approved, but a hold / rule now forbids it - not carried out
    "rejected",  # reviewer rejected - nothing done
    "no_action",  # insufficient_information - nothing to approve
    "denied",  # no firm rule allows this action - nothing done
    "failed",  # the agent could not produce an assessment
    "revision_limit",  # too many "request changes" rounds
]


class AssessCaseInput(BaseModel):
    case_id: UUID
    max_revisions: int = MAX_REVISIONS


class PrepareAssessmentInput(BaseModel):
    case_id: UUID
    execution_id: UUID


class PreparedAssessment(BaseModel):
    """What a run needs (the prepare activity's result). No case data: the agent uses tools."""

    execution_id: UUID
    case_id: UUID
    definition_id: UUID
    stable_name: str
    version: int
    system_prompt: str
    model: dict[str, Any]
    model_settings: dict[str, Any]


class RecordProposalInput(BaseModel):
    prepared: PreparedAssessment
    assessment: CaseAssessment
    usage: dict[str, int]
    revision_of_task_id: UUID | None = None


class ProposalResult(BaseModel):
    case_event_id: UUID
    task_id: UUID
    action: str
    approval_id: UUID | None  # None: nothing to approve (no_action / denied)
    outcome_if_no_approval: WorkflowOutcome | None = None


class RecordFailureInput(BaseModel):
    prepared: PreparedAssessment
    error_code: str


class DecisionInput(BaseModel):
    """Sent to the waiting workflow (Temporal Update). Phase 5 adds the authenticated API."""

    approval_id: UUID
    reviewer_user_id: UUID
    decision: Decision
    notes: str | None = Field(default=None, max_length=4000)


class DecisionRecorded(BaseModel):
    approval_id: UUID
    status: str
    reviewer_user_id: UUID


class TaskInput(BaseModel):
    task_id: UUID
    approval_id: UUID


class ActionOutcome(BaseModel):
    outcome: WorkflowOutcome
    detail: str
    created: dict[str, str] = Field(default_factory=dict)  # e.g. {"case_holds": "<id>"}


class AssessCaseResult(BaseModel):
    case_id: UUID
    outcome: WorkflowOutcome
    rounds: int
    task_id: UUID | None = None
    approval_id: UUID | None = None
    case_event_id: UUID | None = None
    detail: str = ""
    usage: dict[str, int] = Field(default_factory=dict)


class AssessmentProgress(BaseModel):
    stage: Literal["assessing", "awaiting_approval", "executing", "done"]
    round: int
    pending_approval_id: UUID | None
    task_id: UUID | None
