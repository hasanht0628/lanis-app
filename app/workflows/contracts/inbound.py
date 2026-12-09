"""Payloads for the inbound document workflow (ids and types; the page texts travel only inside
the agent's own encrypted payloads, as the intake notes do)."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field


class InboundInput(BaseModel):
    item_id: UUID


class PrepareInboundInput(BaseModel):
    item_id: UUID
    execution_id: UUID


class PreparedInbound(BaseModel):
    execution_id: UUID
    system_prompt: str
    model: dict[str, Any]
    model_settings: dict[str, Any]
    pages: list[str]


class ProcessInput(BaseModel):
    item_id: UUID
    execution_id: UUID | None = None
    output: dict[str, Any] | None = None  # the agent's InboundExtraction (None: not read)
    error_code: str | None = None
    usage: dict[str, int] = Field(default_factory=dict)


class ProcessedItem(BaseModel):
    proposal: dict[str, Any]
    due_at: datetime
    task_id: UUID


class InboundDecisionInput(BaseModel):
    action: Literal["confirm", "correct", "reject", "media"]
    user_id: UUID
    document_type: str | None = None
    case_number: str | None = Field(default=None, max_length=40)
    fields: dict[str, Any] | None = None
    events: list[str] | None = None
    occurred_on: date | None = None
    kind: str | None = None
    reason: str | None = Field(default=None, max_length=2000)


class DecideActivityInput(BaseModel):
    item_id: UUID
    decision: InboundDecisionInput


class InboundProgress(BaseModel):
    item_id: UUID | None
    state: Literal["starting", "reading", "waiting", "deciding", "decided"]
    due_at: datetime | None = None
    escalated: bool = False
    decision: str | None = None


class InboundResult(BaseModel):
    item_id: UUID
    decision: str
