"""Records returned by the read-only case tools, and how agents cite them.

INPUT of a case agent: only the assigned case id (`CaseDeps`) - the tools' access boundary. The
tools return the records below, minimised: no SSN, account numbers and contact details only as
"on file / missing" flags or counts (states only, no street). Every record carries `table` + `id`
so an agent can cite it (`RecordRef`); citations are checked against what the tools returned.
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


@dataclass(frozen=True)
class CaseDeps:
    """Everything a case agent is given: the one case it may read (the tools' access boundary)."""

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


# ---------------------------------------------------------------- citations


class RecordRef(BaseModel):
    """A citation: must match a record one of the tools returned during this run."""

    table: CitableTable
    id: UUID
