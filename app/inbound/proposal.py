"""Turn a checked extraction + a match into a proposal (pure, deterministic; code, not the agent).

A proposal is the event(s) the document would report, each with its date and structured
details, which of them are protective (they open their hold at once, unverified - D40, D73),
and how long it may wait for a person (`inbound.verification_wait`, D79). The agent's
protective signals add protective events even when its type is something else (signals win).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date
from typing import Any

from app.inbound.extraction import CheckedExtraction
from app.inbound.matching import MatchResult
from app.inbound.types import DOCUMENT_TYPES, events_for

# Which extracted field feeds which event detail (the playbook's `details` names).
DETAIL_FIELDS: dict[str, tuple[str, ...]] = {
    "dispute_received": ("channel", "disputes", "other"),
    "original_creditor_request": ("channel",),
    "service_perfected": ("method",),
    "service_refused": ("method", "ordinary_mail_on"),
    "answer_filed": ("answer_type",),
    "payment_received": ("amount",),
    "judgment_entered": ("amount", "interest_rate", "court_costs"),
    "complaint_filed": ("court_case_number", "judge"),
}


@dataclass
class ProposedEvent:
    event_type: str
    occurred_on: date | None
    details: dict[str, Any]
    protective: bool
    origin: str  # "type" | "signal"

    def as_dict(self) -> dict[str, Any]:
        out = asdict(self)
        out["occurred_on"] = self.occurred_on.isoformat() if self.occurred_on else None
        return out


@dataclass
class Proposal:
    document_type: str
    group: str
    confidence: str
    events: list[ProposedEvent] = field(default_factory=list)
    media_kind: str | None = None
    match_status: str = "unmatched"
    case_id: str | None = None
    candidate_case_ids: list[str] = field(default_factory=list)
    wait: str = "other"  # protective | court | other | unmatched_protective
    problems: list[str] = field(default_factory=list)

    @property
    def protective(self) -> bool:
        return any(e.protective for e in self.events)

    def hold_case_ids(self) -> list[str]:
        """Where protective holds open now: the matched case, or every candidate (D78)."""
        if not self.protective:
            return []
        return [self.case_id] if self.case_id else list(self.candidate_case_ids)

    def as_dict(self) -> dict[str, Any]:
        return {
            "document_type": self.document_type,
            "group": self.group,
            "confidence": self.confidence,
            "events": [e.as_dict() for e in self.events],
            "media_kind": self.media_kind,
            "match_status": self.match_status,
            "case_id": self.case_id,
            "candidate_case_ids": self.candidate_case_ids,
            "protective": self.protective,
            "wait": self.wait,
            "problems": self.problems,
        }


def build_proposal(
    checked: CheckedExtraction,
    match: MatchResult,
    *,
    protective: dict[str, Any],
    channel: str | None,
    received_on: date,
) -> Proposal:
    spec = DOCUMENT_TYPES[checked.document_type]
    proposal = Proposal(
        document_type=checked.document_type,
        group=spec.group,
        confidence=checked.confidence,
        match_status=match.status,
        case_id=str(match.case_id) if match.case_id else None,
        candidate_case_ids=[c["case_id"] for c in match.candidates],
        problems=list(checked.problems),
    )
    if match.status == "matched":
        proposal.candidate_case_ids = [str(match.case_id)]
    # D76: consumer mail counts from the day we received it; court notices from their own date.
    when = received_on if spec.group in ("consumer", "other") else checked.document_date
    if spec.group == "court" and checked.fields.get("served_on"):  # service counts from service
        when = date.fromisoformat(str(checked.fields["served_on"]))
    if spec.group == "court" and when is None:
        proposal.problems.append("the document's date is missing: a person gives it")
    values = dict(checked.fields)
    if channel:
        values["channel"] = channel
    court_numbers = [i["value"] for i in checked.identifiers if i["kind"] == "court_case_number"]
    if court_numbers:
        values["court_case_number"] = court_numbers[0]
    plan = events_for(checked.document_type, checked.fields)
    proposal.media_kind = plan.media_kind
    proposal.problems += list(plan.problems)
    type_protective = checked.document_type in set(protective.get("types") or [])
    for event_type in plan.events:
        proposal.events.append(
            ProposedEvent(event_type, when, _details(event_type, values), type_protective, "type")
        )
    signal_events = protective.get("signals") or {}
    for signal in checked.signals:  # signals win: a protective event even on another type
        event_type = signal_events.get(signal["kind"])
        if event_type and event_type not in {e.event_type for e in proposal.events}:
            proposal.events.append(
                ProposedEvent(
                    event_type, when or received_on, _details(event_type, values), True, "signal"
                )
            )
    if proposal.protective:
        proposal.wait = "unmatched_protective" if match.status == "unmatched" else "protective"
    elif spec.group == "court":
        proposal.wait = "court"
    if checked.confidence != "high":
        proposal.problems.append(f"agent confidence {checked.confidence}: check every field")
    return proposal


def _details(event_type: str, values: dict[str, Any]) -> dict[str, Any]:
    return {
        k: values[k] for k in DETAIL_FIELDS.get(event_type, ()) if values.get(k) not in (None, "")
    }
