"""A reviewer's decision on an approval, sent to the waiting workflow as a Temporal Update."""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

Decision = Literal["approve", "reject", "request_changes"]
APPROVAL_STATUS_FOR: dict[str, str] = {
    "approve": "approved",
    "reject": "rejected",
    "request_changes": "changes_requested",
}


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
