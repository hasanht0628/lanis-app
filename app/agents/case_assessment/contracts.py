"""Data contracts for the Case Assessment Agent.

INPUT: only the assigned case id (`AssessmentDeps`). The agent reads the case through read-only
       tools (tools.py) that return the records below - minimised: no SSN, account numbers and
       contact details only as "on file / missing" flags or counts. Every record carries
       `table` + `id` so it can be cited.
OUTPUT (`CaseAssessment`): a cited assessment plus ONE `recommended_action` from a fixed list.
       A recommendation is a proposal only: firm rules (policy_rules `agent_action.*`) decide
       whether it needs approval and whether it may run. There are deliberately no fields for
       deadlines, compliance decisions or legal advice.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

CitableTable = Literal[
    "cases",
    "accounts",
    "consumers",
    "clients",
    "documents",
    "case_holds",
    "compliance_checks",
    "case_events",
]

RecommendedAction = Literal[
    "request_compliance_review",
    "request_human_review",
    "place_on_hold",
    "insufficient_information",
]
RECOMMENDED_ACTIONS: tuple[str, ...] = RecommendedAction.__args__  # type: ignore[attr-defined]


@dataclass(frozen=True)
class AssessmentDeps:
    """Everything the agent is given: the one case it may read (the tools' access boundary)."""

    case_id: UUID


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True)


# ---------------------------------------------------------------- tool results (records)


class ClientRecord(_Frozen):
    table: Literal["clients"] = "clients"
    id: UUID
    name: str
    client_type: str


class ConsumerRecord(_Frozen):
    table: Literal["consumers"] = "consumers"
    id: UUID
    legal_name: str
    date_of_birth: date | None
    ssn_on_file: bool
    email_count: int
    phone_count: int
    address_count: int
    address_states: list[str] = Field(default_factory=list)  # state codes only, no street
    identity_review_status: str


class AccountRecord(_Frozen):
    table: Literal["accounts"] = "accounts"
    id: UUID
    external_account_id_on_file: bool
    original_ygc_case_id_on_file: bool
    product_code: str | None
    creditor_name: str | None
    charge_off_date: date | None
    opening_balance: str | None  # decimal as text: exact, no float rounding
    current_balance: str | None
    currency: str
    balance_verified_at: datetime | None
    data_quality_status: str


class CaseRecord(_Frozen):
    table: Literal["cases"] = "cases"
    id: UUID
    case_number: str
    lifecycle_stage: str
    status: str
    opened_at: datetime
    closed_at: datetime | None
    closure_reason: str | None


class DocumentRecord(_Frozen):
    table: Literal["documents"] = "documents"
    id: UUID
    document_type: str
    title: str
    version: int
    status: str


class HoldRecord(_Frozen):
    table: Literal["case_holds"] = "case_holds"
    id: UUID
    hold_type: str
    status: str
    reason: str | None
    restricted_capabilities: list[str]


class ComplianceCheckRecord(_Frozen):
    table: Literal["compliance_checks"] = "compliance_checks"
    id: UUID
    check_type: str
    status: str
    result: str | None
    completed_at: datetime | None


class EventRecord(_Frozen):
    table: Literal["case_events"] = "case_events"
    id: UUID
    event_type: str
    actor_type: str
    occurred_at: datetime


# ---------------------------------------------------------------- output


class RecordRef(BaseModel):
    """A citation: must match a record one of the tools returned during this run."""

    table: CitableTable
    id: UUID


class CitedFact(BaseModel):
    statement: str = Field(description="One factual statement taken from the records.")
    sources: list[RecordRef] = Field(min_length=1, description="Records this fact comes from.")


class MissingInformation(BaseModel):
    item: str = Field(description="What is missing.")
    why_it_matters: str = Field(description="Why it matters for working this case.")


class DataQualityIssue(BaseModel):
    description: str = Field(description="The inconsistency or quality problem.")
    sources: list[RecordRef] = Field(min_length=1, description="Records showing the issue.")


class CaseAssessment(BaseModel):
    summary: str = Field(description="A short factual overview of the case.")
    key_facts: list[CitedFact]
    missing_information: list[MissingInformation]
    data_quality_issues: list[DataQualityIssue]
    open_questions: list[str] = Field(
        description="Questions for the attorney, including anything outside the agent's scope."
    )
    confidence: Literal["low", "medium", "high"] = Field(
        description="How complete and consistent the records are."
    )
    recommended_action: RecommendedAction = Field(description="The ONE next action you propose.")
    action_reasoning: str = Field(description="Why this action, citing the records in words.")
    hold_reason: str | None = Field(
        description="Only for place_on_hold: why the case should not proceed for now."
    )

    def cited_refs(self) -> set[tuple[str, UUID]]:
        refs = [s for fact in self.key_facts for s in fact.sources]
        refs += [s for issue in self.data_quality_issues for s in issue.sources]
        return {(r.table, r.id) for r in refs}
