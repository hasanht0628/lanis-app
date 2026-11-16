"""Payloads for the case assessment workflow and activities (Pydantic, serialised by Temporal)."""

from __future__ import annotations

from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel

from app.agents.case_assessment.contracts import CaseAssessment, CaseContext


class AssessCaseInput(BaseModel):
    case_id: UUID


class AssessCaseResult(BaseModel):
    case_id: UUID
    status: Literal["completed", "failed"]
    execution_id: UUID
    case_event_id: UUID | None = None
    error_code: str | None = None
    usage: dict[str, int] = {}


class PrepareAssessmentInput(BaseModel):
    case_id: UUID
    execution_id: UUID


class PreparedAssessment(BaseModel):
    """Everything an assessment run needs (also the prepare activity's result)."""

    execution_id: UUID
    case_id: UUID
    definition_id: UUID
    stable_name: str
    version: int
    system_prompt: str
    context: CaseContext
    model: dict[str, Any]
    model_settings: dict[str, Any]
    completed_event_id: UUID | None = None  # set if this run already succeeded


class RecordSuccessInput(BaseModel):
    prepared: PreparedAssessment
    assessment: CaseAssessment
    usage: dict[str, int]


class RecordFailureInput(BaseModel):
    prepared: PreparedAssessment
    error_code: str
