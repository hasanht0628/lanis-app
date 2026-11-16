"""Payloads for the intake workflows and activities (Pydantic, serialised by Temporal).

Kept free of database / service imports so workflow code stays light (Temporal best practice).
"""

from __future__ import annotations

from datetime import date
from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field

from app.agents.notes_extraction.contracts import NotesFacts

PAGE_SIZE = 100  # placements per workflow run before continue-as-new (bounded history)
CONCURRENCY = 8  # placements processed in parallel


class IntakeInput(BaseModel):
    client_code: str
    file_path: str
    assess: bool = False  # also run the Case Assessment Agent on every case created
    lifecycle: bool = False  # also start the case lifecycle workflow for every case created
    page_size: int = PAGE_SIZE
    concurrency: int = CONCURRENCY
    # Carried across continue-as-new:
    batch_id: UUID | None = None
    placement_count: int = 0
    offset: int = 0
    outcomes: dict[str, int] = Field(default_factory=dict)
    usage: dict[str, int] = Field(default_factory=dict)
    failed_placements: list[str] = Field(default_factory=list)


class IntakeResult(BaseModel):
    batch_id: UUID
    placements: int
    outcomes: dict[str, int]
    usage: dict[str, int]
    failed_placements: list[str]


class IntakeProgress(BaseModel):
    batch_id: UUID | None
    processed: int
    total: int
    outcomes: dict[str, int]


class PlacementInput(BaseModel):
    batch_id: UUID
    case_id: str
    assess: bool = False
    lifecycle: bool = False


# ---------------------------------------------------------------- activity payloads


class RegisterBatchInput(BaseModel):
    client_code: str
    file_path: str
    batch_id: UUID


class BatchInfo(BaseModel):
    batch_id: UUID
    client_code: str
    placement_count: int
    placement_date: date
    file_sha256: str


class ListPlacementsInput(BaseModel):
    batch_id: UUID
    offset: int
    limit: int


class LoadNotesInput(BaseModel):
    batch_id: UUID
    case_id: str


class NoteRow(BaseModel):
    line: int
    date: date | None
    text: str


class CaseResult(BaseModel):
    external_case_id: str
    outcome: str
    reason_codes: list[str]
    case_id: UUID | None
    case_created: bool = False
    usage: dict[str, int] = Field(default_factory=dict)


class PlacementNotes(BaseModel):
    case_id: str
    anchor_record_id: UUID
    notes: list[NoteRow]
    decided: CaseResult | None = None  # already decided (step repeated) -> nothing to do


class StartExtractionInput(BaseModel):
    anchor_record_id: UUID
    execution_id: UUID


class PreparedExtraction(BaseModel):
    execution_id: UUID
    system_prompt: str
    model: dict[str, Any]
    model_settings: dict[str, Any]


class DecideInput(BaseModel):
    batch_id: UUID
    case_id: str
    facts: NotesFacts | None
    error_code: str | None
    execution_id: UUID | None
    usage: dict[str, int] = Field(default_factory=dict)


class CompleteBatchInput(BaseModel):
    batch_id: UUID
    usage: dict[str, int] = Field(default_factory=dict)


class BatchSummary(BaseModel):
    batch_id: UUID
    placements: int
    outcomes: dict[str, int]
    usage: dict[str, int] = Field(default_factory=dict)
