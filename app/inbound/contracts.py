"""Output contract of the inbound document agent (`InboundExtraction v1`).

The agent EXTRACTS: a type from the fixed list, the identifiers the document shows, the
fields its type needs, and any protective signal - every value with a citation (page + a quote
copied from that page). It never chooses a case, an event, a hold or what happens next; code
does (app/inbound/proposal.py), and a person verifies (D74).
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from app.inbound.types import DOCUMENT_TYPES, SIGNAL_KINDS

DocumentTypeName = Literal[tuple(DOCUMENT_TYPES)]  # type: ignore[valid-type]
SignalKind = Literal[SIGNAL_KINDS]  # type: ignore[valid-type]


class Citation(BaseModel):
    page: int = Field(ge=1, description="Page number (1 = first page).")
    quote: str = Field(
        min_length=1,
        max_length=300,
        description="Words copied exactly from that page that show the value.",
    )


class Identifier(BaseModel):
    kind: Literal["court_case_number", "our_reference", "account_number", "name", "address"]
    value: str = Field(description="As printed on the document.")
    citation: Citation


class FieldValue(BaseModel):
    name: str = Field(description="One of the field names listed for the document type.")
    value: str | list[str] | None = Field(
        description="The value; dates YYYY-MM-DD; amounts plain decimals; null if missing."
    )
    citation: Citation | None = None
    reason: str | None = Field(default=None, description="Why the value is missing or unsure.")


class Signal(BaseModel):
    kind: SignalKind
    citation: Citation


class InboundExtraction(BaseModel):
    document_type: DocumentTypeName
    type_citation: Citation | None = Field(description="Words that show it is that type.")
    confidence: Literal["high", "medium", "low"]
    unsure_reason: str | None = Field(
        default=None, description="Required when confidence is not high or the type is other."
    )
    protective_signals: list[Signal] = Field(
        default_factory=list,
        description="Every sign of a dispute, bankruptcy, death, cease request, attorney, fraud, "
        "complaint, hardship, answer or counterclaim anywhere in the document, whatever its type.",
    )
    identifiers: list[Identifier] = Field(default_factory=list)
    document_date: FieldValue | None = Field(
        default=None, description="name 'document_date': the date the document shows."
    )
    fields: list[FieldValue] = Field(default_factory=list)
