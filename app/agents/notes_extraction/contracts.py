"""Output contract for the Notes Extraction Agent.

The agent only EXTRACTS what the notes say; it decides nothing. It returns a flat
`ExtractionOutput` (list of facts), which `to_notes_facts` validates and converts into
`NotesFacts`. Every fact cites the note line number(s) it came from (checked in code). Amounts are
strings ("1566.17") so they stay exact. Firm rules (app/intake/decision.py) then decide.
"""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field

_AMOUNT = r"^\d+(\.\d{1,2})?$"
re_amount = re.compile(_AMOUNT)


class Cited(BaseModel):
    note_lines: list[int] = Field(min_length=1, description="Line numbers of the source notes.")


class DateFact(Cited):
    value: date


class AmountFact(Cited):
    amount: str = Field(pattern=_AMOUNT, description="Plain decimal, e.g. 1566.17")

    @property
    def decimal(self) -> Decimal:
        return Decimal(self.amount)


class PaymentFact(AmountFact):
    paid_on: date


class ChargeOffFact(AmountFact):
    charged_off_on: date


class ClientSolCalculation(Cited):
    state: str = Field(description="Two-letter state code as written in the note.")
    start: date
    end: date


class PlacementFact(Cited):
    placed_on: date | None
    venue_county: str | None
    venue_state: str | None


class BankruptcyFact(Cited):
    chapter: str | None = Field(description="e.g. '7' or '13', if stated.")
    filed_date: date | None


class DeceasedFact(Cited):
    date_of_death: str | None = Field(description="As written, e.g. '06/2026'.")


class ActiveDutyFact(Cited):
    as_of: date | None


class CeaseCommunicationFact(Cited):
    received_date: date | None


class DisputeFact(Cited):
    received_date: date | None
    status: Literal["open", "verified", "withdrawn"] = Field(
        description="Current status: 'verified' only if a later note says it was verified/closed."
    )


class CounselFact(Cited):
    attorney: str | None = Field(description="Attorney / firm name as written.")


class AddressFact(Cited):
    address: str = Field(description="The address as written in the note.")
    found_date: date | None


class MediaFact(Cited):
    status: Literal["on_file", "not_received"]


class OriginalCreditorFact(Cited):
    name: str = Field(description="The original creditor as written.")
    account_ending: str | None = Field(
        description="Last digits of the account number with the original creditor, as written."
    )


class SaleFact(Cited):
    sold_on: date = Field(description="Date the account was sold to / acquired by the client.")


class NotesFacts(BaseModel):
    first_delinquency_date: DateFact | None
    charge_off: ChargeOffFact | None
    last_payment: PaymentFact | None = Field(
        description="The last payment as stated in the account summary note."
    )
    payments_after_charge_off: list[PaymentFact] = Field(
        description="Individual payments received after the charge-off date."
    )
    post_charge_off_interest: AmountFact | None
    current_balance: AmountFact | None
    client_sol_calculation: ClientSolCalculation | None
    placement: PlacementFact | None
    bankruptcy: BankruptcyFact | None
    deceased: DeceasedFact | None
    active_military_duty: ActiveDutyFact | None
    cease_communication: CeaseCommunicationFact | None
    disputes: list[DisputeFact]
    represented_by_counsel: CounselFact | None
    returned_mail: list[DateFact] = Field(description="Mail returned as undeliverable (dates).")
    new_addresses: list[AddressFact] = Field(
        description="New/different addresses reported in the notes (e.g. from a skip trace)."
    )
    media: MediaFact | None
    original_creditor: OriginalCreditorFact | None = None
    sale: SaleFact | None = None

    def cited_lines(self) -> set[int]:
        lines: set[int] = set()
        for value in self.__dict__.values():
            items = value if isinstance(value, list) else [value]
            for item in items:
                if isinstance(item, Cited):
                    lines.update(item.note_lines)
        return lines


# ---------------------------------------------------------------- what the model returns
# A flat list of facts with one simple shape keeps Claude's strict-output grammar small
# (a nested schema with 17 optional objects is rejected as too large). `to_notes_facts`
# converts it - deterministically, with validation - into NotesFacts for the rules engine.

FactKind = Literal[
    "first_delinquency",
    "charge_off",
    "last_payment",
    "payment_after_charge_off",
    "post_charge_off_interest",
    "current_balance",
    "client_sol_calculation",
    "placement",
    "bankruptcy",
    "deceased",
    "active_military_duty",
    "cease_communication",
    "dispute",
    "represented_by_counsel",
    "returned_mail",
    "new_address",
    "media",
    "original_creditor",
    "sale",
]


class ExtractedFact(BaseModel):
    kind: FactKind
    note_lines: list[int] = Field(description="Line numbers of the source notes.")
    on: str | None = Field(description="Main date, YYYY-MM-DD (see instructions per kind).")
    end_date: str | None = Field(description="client_sol_calculation only: END date, YYYY-MM-DD.")
    amount: str | None = Field(description="Plain decimal without $ or commas, e.g. 1566.17.")
    state: str | None = Field(description="Two-letter state code, where the kind has one.")
    status: str | None = Field(
        description="dispute: open|verified|withdrawn. media: on_file|not_received."
    )
    text: str | None = Field(
        description="bankruptcy: chapter; deceased: date of death as written; "
        "represented_by_counsel: attorney; new_address: the address; placement: venue county; "
        "original_creditor: the creditor's name."
    )
    account_ending: str | None = Field(
        default=None,
        description="original_creditor only: the original account's last digits as written.",
    )


class ExtractionOutput(BaseModel):
    facts: list[ExtractedFact]


class FactError(ValueError):
    """A fact is missing a required value or has an invalid one (message has no PII)."""


def _date(fact: ExtractedFact, value: str | None, field_name: str, required: bool) -> date | None:
    if not value:
        if required:
            raise FactError(f"{fact.kind} (lines {fact.note_lines}) needs '{field_name}'")
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise FactError(f"{fact.kind}: '{field_name}' must be YYYY-MM-DD") from None


def _amount(fact: ExtractedFact) -> str:
    value = (fact.amount or "").replace("$", "").replace(",", "").strip()
    if not value or not re_amount.fullmatch(value):
        raise FactError(f"{fact.kind} (lines {fact.note_lines}) needs a plain decimal 'amount'")
    return value


def _choice(fact: ExtractedFact, allowed: tuple[str, ...]) -> str:
    if fact.status not in allowed:
        raise FactError(f"{fact.kind}: 'status' must be one of {list(allowed)}")
    return fact.status


def to_notes_facts(output: ExtractionOutput) -> NotesFacts:
    """Validate and convert. Single-valued kinds: the LATEST note wins (it supersedes)."""
    values: dict[str, object] = {}
    lists: dict[str, list[object]] = {
        "payments_after_charge_off": [],
        "disputes": [],
        "returned_mail": [],
        "new_addresses": [],
    }
    for fact in sorted(output.facts, key=lambda f: max(f.note_lines, default=0)):
        if not fact.note_lines:
            raise FactError(f"{fact.kind} has no note_lines")
        cite = {"note_lines": fact.note_lines}
        k = fact.kind
        if k == "first_delinquency":
            values["first_delinquency_date"] = DateFact(
                **cite, value=_date(fact, fact.on, "on", True)
            )
        elif k == "charge_off":
            values["charge_off"] = ChargeOffFact(
                **cite, charged_off_on=_date(fact, fact.on, "on", True), amount=_amount(fact)
            )
        elif k == "last_payment":
            values["last_payment"] = PaymentFact(
                **cite, paid_on=_date(fact, fact.on, "on", True), amount=_amount(fact)
            )
        elif k == "payment_after_charge_off":
            lists["payments_after_charge_off"].append(
                PaymentFact(**cite, paid_on=_date(fact, fact.on, "on", True), amount=_amount(fact))
            )
        elif k == "post_charge_off_interest":
            values["post_charge_off_interest"] = AmountFact(**cite, amount=_amount(fact))
        elif k == "current_balance":
            values["current_balance"] = AmountFact(**cite, amount=_amount(fact))
        elif k == "client_sol_calculation":
            if not fact.state:
                raise FactError("client_sol_calculation needs 'state'")
            values["client_sol_calculation"] = ClientSolCalculation(
                **cite,
                state=fact.state.upper(),
                start=_date(fact, fact.on, "on", True),
                end=_date(fact, fact.end_date, "end_date", True),
            )
        elif k == "placement":
            values["placement"] = PlacementFact(
                **cite,
                placed_on=_date(fact, fact.on, "on", False),
                venue_county=fact.text,
                venue_state=fact.state,
            )
        elif k == "bankruptcy":
            values["bankruptcy"] = BankruptcyFact(
                **cite, chapter=fact.text, filed_date=_date(fact, fact.on, "on", False)
            )
        elif k == "deceased":
            values["deceased"] = DeceasedFact(**cite, date_of_death=fact.text)
        elif k == "active_military_duty":
            values["active_military_duty"] = ActiveDutyFact(
                **cite, as_of=_date(fact, fact.on, "on", False)
            )
        elif k == "cease_communication":
            values["cease_communication"] = CeaseCommunicationFact(
                **cite, received_date=_date(fact, fact.on, "on", False)
            )
        elif k == "dispute":
            lists["disputes"].append(
                DisputeFact(
                    **cite,
                    received_date=_date(fact, fact.on, "on", False),
                    status=_choice(fact, ("open", "verified", "withdrawn")),  # type: ignore[arg-type]
                )
            )
        elif k == "represented_by_counsel":
            values["represented_by_counsel"] = CounselFact(**cite, attorney=fact.text)
        elif k == "returned_mail":
            lists["returned_mail"].append(DateFact(**cite, value=_date(fact, fact.on, "on", True)))
        elif k == "new_address":
            if not fact.text:
                raise FactError("new_address needs the address in 'text'")
            lists["new_addresses"].append(
                AddressFact(**cite, address=fact.text, found_date=_date(fact, fact.on, "on", False))
            )
        elif k == "media":
            values["media"] = MediaFact(**cite, status=_choice(fact, ("on_file", "not_received")))  # type: ignore[arg-type]
        elif k == "original_creditor":
            if not fact.text:
                raise FactError("original_creditor needs the creditor's name in 'text'")
            ending = (fact.account_ending or "").strip() or None
            if ending is not None and not ending.isdigit():
                raise FactError("original_creditor: 'account_ending' must be digits")
            values["original_creditor"] = OriginalCreditorFact(
                **cite, name=fact.text.strip(), account_ending=ending
            )
        elif k == "sale":
            values["sale"] = SaleFact(**cite, sold_on=_date(fact, fact.on, "on", True))

    single = {
        "first_delinquency_date", "charge_off", "last_payment", "post_charge_off_interest",
        "current_balance", "client_sol_calculation", "placement", "bankruptcy", "deceased",
        "active_military_duty", "cease_communication", "represented_by_counsel", "media",
        "original_creditor", "sale",
    }  # fmt: skip
    return NotesFacts(**{name: values.get(name) for name in single}, **lists)  # type: ignore[arg-type]
