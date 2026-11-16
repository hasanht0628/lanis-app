"""Data contracts for the Pre-demand Checklist Agent.

INPUT: the case id (the read-only tools' access boundary) + the checklist items from the
       workflow definition (`ChecklistDeps`).
OUTPUT (`ChecklistResult`): one entry per checklist item - whether the records the agent read
       SUPPORT it, CONTRADICT it, or do not show it (`unknown`), with citations. The agent never
       decides legal questions; the attorney reviews every item and signs off.
The step's outcome (`all_supported` / `issues_found`) is computed by code from the statuses.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, Field

from app.agents.case_assessment.contracts import AssessmentDeps, RecordRef

ItemStatus = Literal["supported", "contradicted", "unknown"]


@dataclass(frozen=True)
class ChecklistDeps(AssessmentDeps):
    item_keys: tuple[str, ...] = ()


class ChecklistItemResult(BaseModel):
    key: str = Field(description="The checklist item's key, exactly as given.")
    status: ItemStatus = Field(
        description="supported / contradicted by the records, or unknown if they do not show it."
    )
    note: str = Field(description="One or two sentences: what the records show.")
    sources: list[RecordRef] = Field(
        description="Records supporting the status (required unless the status is unknown)."
    )


class ChecklistResult(BaseModel):
    items: list[ChecklistItemResult]
    mismatches: list[str] = Field(
        description="Inconsistencies between records the attorney should look at (may be empty)."
    )
    summary: str = Field(description="A short overview for the attorney.")

    def cited_refs(self) -> set[tuple[str, object]]:
        return {(s.table, s.id) for item in self.items for s in item.sources}

    def outcome(self) -> str:
        """Deterministic: every item supported -> all_supported, anything else -> issues_found."""
        if self.items and all(item.status == "supported" for item in self.items):
            return "all_supported"
        return "issues_found"
