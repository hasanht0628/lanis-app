"""Build the case data a template needs, from the database, deterministically. No AI.

    build_case_data(db, case_id, template_key, as_of=...) -> BuiltCaseData(data, parts, ...)

Two halves, so the mapping can be tested without a database:

* `load_case_facts` (async, the only database reads) collects raw facts into `CaseFacts`.
* `build_from_facts` (pure) turns facts into the case-data shape of
  `document_templates/schema/case.schema.json`: amounts as "$4,662.07", dates as
  "November 16, 2026" in the case's jurisdiction time zone.

Only the fields the template actually reads are built (`fields.template_fields`, owner decision
D8). Every field either has a value, a stated "not applicable" value ('' / false / []), or is
reported as a problem: the build fails naming EVERY missing field at once, never a value.
A section with no builder yet fails with "section <name> not supported yet".

Legal values come only from firm rules (`policy_rules`, rules in force at `as_of`):
`documents.jurisdiction_timezone`, `lifecycle.validation.itemization`,
`lifecycle.validation.period_end`, and for court documents `courts.directory`,
`litigation.service.method`, `litigation.certificate_of_service`, `litigation.judgment_interest`
(docs/litigation.md d). See docs/case_data_field_map.md and docs/case_data_decisions.md for where
each field comes from and why.

Same facts + same `as_of` -> same data, every time: nothing here reads the clock.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from functools import cached_property
from itertools import pairwise
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import func, select

from app.core.errors import ConfigurationError, NotFoundError, PermanentBusinessError
from app.db.models import (
    Account,
    AccountTransaction,
    AgentPlan,
    AgentTask,
    Approval,
    Case,
    CaseEvent,
    CaseHold,
    Client,
    ComplianceCheck,
    Consumer,
    CourtActivity,
    Document,
    IntakeRecord,
    Lawsuit,
    PaymentRecord,
    User,
)
from app.db.session import Database
from app.documents.fields import template_fields
from app.documents.render import TemplateSet
from app.documents.repository import client_document_settings, current_template_set
from app.lifecycle.calendar import Calendar, CountingError, CountingRule, due_date
from app.rules.repository import RefusedParameters, load_rule_set

TIMEZONE_RULE = "documents.jurisdiction_timezone"
ITEMIZATION_RULE = "lifecycle.validation.itemization"
PERIOD_END_RULE = "lifecycle.validation.period_end"
SIGNER_RULE = "documents.letter.signer"  # P7 (D50)
MINI_MIRANDA_RULE = "documents.letter.mini_miranda"  # P8 (D50)
COURTS_RULE = "courts.directory"  # D57 (placeholder: synthetic courts)
SERVICE_RULE = "litigation.service.method"  # P14
CERTIFICATE_RULE = "litigation.certificate_of_service"  # P18
JUDGMENT_INTEREST_RULE = "litigation.judgment_interest"  # P16
SCRA_REVIEW_RULE = "litigation.approval.scra_review"  # D22 / D56: C05's signer
RULE_KEYS = (
    TIMEZONE_RULE,
    ITEMIZATION_RULE,
    PERIOD_END_RULE,
    SIGNER_RULE,
    MINI_MIRANDA_RULE,
    COURTS_RULE,
    SERVICE_RULE,
    CERTIFICATE_RULE,
    JUDGMENT_INTEREST_RULE,
)
SERVICE_EVENTS = (
    "service_perfected",
    "certified_mail_unclaimed",
    "service_refused",
    "service_failed",
)
SERVICE_METHOD_LABELS = {
    "certified_mail": "certified mail",
    "ordinary_mail": "ordinary U.S. mail",
    "personal": "personal service",
    "residence": "residence service",
}
ANSWERED_WITH_FULL_VERIFICATION = ("L02", "L04")
PRE_DEMAND_APPROVAL_RULE = "lifecycle.approval.pre_demand"
REPRESENTED_HOLD = "represented_by_attorney"
SCRA_CHECK = "scrub.scra"
OWNERSHIP = {"original_creditor": "original", "debt_buyer": "debt_buyer"}
MILITARY_STATUS = {"clear": "not on active duty"}
INVOICE_CLIENT_SETTINGS = {"amc"}
# account_transactions types that move the itemization buckets (D2)
ACTIVITY_BUCKET = {
    "interest": "interest",
    "fee": "fees",
    "payment": "payments",
    "credit": "payments",
}
CENT = Decimal("0.01")


class CaseDataError(PermanentBusinessError):
    """The case data cannot be built. `problems` name fields and reasons, never values."""

    def __init__(self, template_key: str, case_number: str, problems: list[str]) -> None:
        self.template_key = template_key
        self.problems = problems
        super().__init__(
            f"{template_key} for case {case_number}: {len(problems)} field(s) cannot be built:\n"
            + "\n".join(f"  - {p}" for p in problems)
        )


class Missing(Exception):
    """One field has no value (the message is the reason; never contains the data)."""


class NotSupported(Missing):
    """The builder does not supply this field or section yet."""


# ---------------------------------------------------------------- formatters


def money(value: Decimal | str | None, what: str = "amount") -> str:
    """$4,662.07 - two decimals, thousands separators, half-up to the cent. Negative fails."""
    if value is None or value == "":
        raise Missing(f"{what} is not stored")
    try:
        amount = Decimal(str(value)).quantize(CENT, rounding=ROUND_HALF_UP)
    except InvalidOperation:
        raise Missing(f"{what} is not a number") from None
    if amount < 0:
        raise Missing(f"{what} is negative")
    return f"${amount:,.2f}"


def long_date(value: date | None, what: str = "date") -> str:
    """November 16, 2026."""
    if value is None:
        raise Missing(f"{what} is not stored")
    return f"{value:%B} {value.day}, {value.year}"


def local_date(moment: datetime, zone: str) -> date:
    """The calendar date of a moment in a time zone (never UTC by accident)."""
    if moment.tzinfo is None:
        raise ConfigurationError("timestamps must be timezone-aware")
    return moment.astimezone(ZoneInfo(zone)).date()


def city_state_zip(city: str | None, state: str | None, zip_code: str | None) -> str:
    """Dayton, OH 45402 (or 45402-1234)."""
    if not city or not state or not zip_code:
        raise Missing("city, state or ZIP is not stored")
    digits = "".join(ch for ch in zip_code if ch.isdigit())
    if len(digits) == 5:
        formatted = digits
    elif len(digits) == 9:
        formatted = f"{digits[:5]}-{digits[5:]}"
    else:
        raise Missing("ZIP is not 5 or 9 digits")
    return f"{city}, {state} {formatted}"


def name_text(value: str | None, what: str = "name") -> str:
    """Names print exactly as stored, whitespace collapsed, no case change (D12)."""
    text = " ".join((value or "").split())
    if not text:
        raise Missing(f"{what} is not stored")
    return text


# ---------------------------------------------------------------- facts (database -> raw values)


@dataclass(frozen=True)
class Address:
    line1: str | None
    line2: str | None
    city: str | None
    state: str | None
    zip: str | None


@dataclass(frozen=True)
class Transaction:
    kind: str
    amount: Decimal
    effective_date: date


@dataclass(frozen=True)
class RuleFacts:
    ref: str  # e.g. lifecycle.validation.period_end@v1
    parameters: Mapping[str, Any]


@dataclass(frozen=True)
class CaseFacts:
    template_key: str
    template_state: str | None  # the package's jurisdiction, e.g. OH
    client_settings_id: str
    client_settings: Mapping[str, Any]
    case_number: str
    client_type: str
    consumer_name: str | None
    consumer_name_may_be_truncated: bool
    addresses: tuple[Address, ...]
    external_account_id: str | None
    product_code: str | None
    creditor_name: str | None
    charge_off_date: date | None
    current_balance: Decimal | None
    account_extra: Mapping[str, Any]
    transactions: tuple[Transaction, ...]
    represented_by_attorney: bool
    pre_demand_approval_id: UUID | None
    lawsuit: LawsuitFacts | None
    scra_result: str | None
    scra_completed_at: datetime | None
    rules: Mapping[str, RuleFacts]
    as_of: datetime
    firm_name: str | None = None  # the firm settings' name (letters the firm signs, P7)
    dispute: DisputeFacts | None = None  # the dispute a response letter answers
    choices: Mapping[str, Any] = field(default_factory=dict)  # the attorney's choices (D45)
    client_config: Mapping[str, Any] = field(default_factory=dict)  # address, affiant (G11, G15)
    firm_settings: Mapping[str, Any] = field(default_factory=dict)  # attorneys, staff (D13)
    exhibits: tuple[Exhibit, ...] = ()  # the case's account documents, in attach order (D47)
    scra_identifiers: str | None = None  # what the latest DMDC search used (labels, G14)
    scra_reviewer: Person | None = None  # who approved scra_reviewed in this plan (D56)


@dataclass(frozen=True)
class Person:
    user_id: UUID
    name: str | None
    email: str


@dataclass(frozen=True)
class Exhibit:
    title: str
    kind: str  # agreement / statement / bill_of_sale ...


@dataclass(frozen=True)
class CourtEvent:
    kind: str  # the court event (service_perfected, certified_mail_unclaimed ...)
    occurred_at: datetime
    details: Mapping[str, Any]


@dataclass(frozen=True)
class LawsuitFacts:
    """The case's lawsuit (lawsuits row) and the court facts on it (docs/litigation.md f)."""

    court_identifier: str | None
    court_case_number: str | None
    filed_at: datetime | None
    plaintiff: str | None
    metadata: Mapping[str, Any]
    attorney: Person | None
    service: tuple[CourtEvent, ...] = ()  # verified service results, oldest first
    defendant_contact: bool = False  # a verified defendant_contact event since the suit began
    post_filing_payments: Decimal = Decimal("0.00")  # settled payment_records after filing (Q10)

    def latest(self, *kinds: str) -> CourtEvent | None:
        found = [e for e in self.service if e.kind in kinds]
        return found[-1] if found else None


@dataclass(frozen=True)
class DisputeFacts:
    received_at: datetime  # the dispute event's occurred_at (when we received it, D38)
    previous_received_at: datetime | None = None  # an earlier dispute already fully answered
    previous_response_at: datetime | None = None  # when that answer was mailed


@dataclass(frozen=True)
class BuiltCaseData:
    data: dict[str, Any]
    parts: TemplateSet
    rules_used: list[str]  # rule refs the values came from
    approval_id: UUID | None  # the approved attorney pre-demand review, if any
    letter_date: date | None  # the date printed on a letter (local), if the template has one
    validation_end_date: date | None = None  # L01: the end date printed, stored on its build
    signer_user_id: UUID | None = None  # the attorney a court document names (they approve it)


async def build_case_data(
    db: Database,
    case_id: UUID,
    template_key: str,
    *,
    as_of: datetime,
    plan_id: UUID | None = None,
    subject_event_id: UUID | None = None,
    choices: Mapping[str, Any] | None = None,
) -> BuiltCaseData:
    """Facts from the database -> case data for `template_key`, as of `as_of` (D9).
    `subject_event_id`: the case event a response letter answers (a dispute); `choices`: the
    attorney's structured choices for it (enclosures, answer)."""
    async with db.session() as session:
        case = await session.get(Case, case_id)
        if case is None:
            raise NotFoundError(f"Case {case_id} not found")
        client = await session.get(Client, case.client_id)
        assert client is not None
        parts = await current_template_set(session, template_key, client_document_settings(client))
        facts = await load_case_facts(
            session, case, client, parts, as_of=as_of, plan_id=plan_id,
            subject_event_id=subject_event_id, choices=choices,
        )  # fmt: skip
    extras: dict[str, Any] = {}
    fields = template_fields(parts.template)
    data, rules_used, letter = build_from_facts(facts, fields, extras)
    signs = (
        facts.lawsuit is not None
        and facts.lawsuit.attorney is not None
        and any(f.startswith("attorney.") for f in fields)
    )
    return BuiltCaseData(
        data, parts, rules_used, facts.pre_demand_approval_id, letter,
        validation_end_date=extras.get("validation_end_date"),
        signer_user_id=facts.lawsuit.attorney.user_id if signs else None,  # type: ignore[union-attr]
    )  # fmt: skip


async def load_case_facts(
    session: Any,
    case: Case,
    client: Client,
    parts: TemplateSet,
    *,
    as_of: datetime,
    plan_id: UUID | None = None,
    subject_event_id: UUID | None = None,
    choices: Mapping[str, Any] | None = None,
) -> CaseFacts:
    """Every database read the builder needs, as raw facts (no formatting, no decisions)."""
    if as_of.tzinfo is None:
        raise ConfigurationError("as_of must be timezone-aware")
    account = await session.get(Account, case.account_id)
    assert account is not None
    consumer = await session.get(Consumer, account.consumer_id)
    assert consumer is not None
    addresses = tuple(
        Address(a.get("line1"), a.get("line2"), a.get("city"), a.get("state"), a.get("zip"))
        for a in (consumer.contact_data or {}).get("addresses") or []
        if isinstance(a, dict)
    )
    consumer_record = await session.scalar(
        select(IntakeRecord)
        .where(IntakeRecord.matched_case_id == case.id, IntakeRecord.record_type == "02")
        .order_by(IntakeRecord.created_at.desc(), IntakeRecord.line_number.desc())
        .limit(1)
    )
    transactions = tuple(
        Transaction(t.transaction_type, t.amount, t.effective_date)
        for t in await session.scalars(
            select(AccountTransaction)
            .where(AccountTransaction.account_id == account.id)
            .order_by(AccountTransaction.effective_date, AccountTransaction.id)
        )
    )
    represented = await session.scalar(
        select(CaseHold.id).where(
            CaseHold.case_id == case.id,
            CaseHold.status == "active",
            CaseHold.hold_type == REPRESENTED_HOLD,
        )
    )
    if plan_id is None:
        plan_id = await session.scalar(
            select(AgentPlan.id)
            .where(AgentPlan.case_id == case.id)
            .order_by(AgentPlan.created_at.desc())
            .limit(1)
        )
    approval_id = None
    if plan_id is not None:  # same query as the sign-off gate (services/lifecycle.can_act)
        approval_id = await session.scalar(
            select(Approval.id)
            .join(AgentTask, AgentTask.id == Approval.target_id)
            .where(
                Approval.case_id == case.id,
                Approval.status == "approved",
                AgentTask.plan_id == plan_id,
                AgentTask.result_refs["approval_rule"].astext == PRE_DEMAND_APPROVAL_RULE,
            )
            .order_by(Approval.decided_at.desc())
            .limit(1)
        )
    lawsuit = await _lawsuit_facts(session, case.id)
    scra = await session.scalar(
        select(ComplianceCheck)
        .where(
            ComplianceCheck.case_id == case.id,
            ComplianceCheck.check_type == SCRA_CHECK,
            ComplianceCheck.status == "completed",
        )
        .order_by(ComplianceCheck.completed_at.desc())
        .limit(1)
    )
    rule_set = await load_rule_set(session, at=as_of)
    rules = {
        key: RuleFacts(rule.ref, rule.parameters)
        for key in RULE_KEYS
        if (rule := rule_set.get(key)) is not None
    }
    for found in list(rules.values()):  # the holiday calendars those rules count with
        if isinstance(found.parameters, RefusedParameters):
            continue  # refused (D52): a field that reads it fails then, not every document now
        calendar_key = found.parameters.get("calendar")
        if calendar_key and (calendar_rule := rule_set.get(calendar_key)) is not None:
            rules[calendar_key] = RuleFacts(calendar_rule.ref, calendar_rule.parameters)
    return CaseFacts(
        template_key=parts.template.key,
        template_state=parts.template.jurisdiction,
        client_settings_id=parts.client_settings,
        client_settings=parts.client.settings(),
        case_number=case.case_number,
        client_type=client.client_type,
        consumer_name=consumer.legal_name,
        consumer_name_may_be_truncated=_name_still_as_parsed(consumer_record, consumer.legal_name),
        addresses=addresses,
        external_account_id=account.external_account_id,
        product_code=account.product_code,
        creditor_name=account.creditor_name,
        charge_off_date=account.charge_off_date,
        current_balance=account.current_balance,
        account_extra=account.extra_data or {},
        transactions=transactions,
        represented_by_attorney=represented is not None,
        pre_demand_approval_id=approval_id,
        lawsuit=lawsuit,
        scra_result=scra.result if scra else None,
        scra_completed_at=scra.completed_at if scra else None,
        rules=rules,
        as_of=as_of,
        firm_name=parts.firm.settings().get("name"),
        dispute=await _dispute_facts(session, case.id, subject_event_id),
        choices=dict(choices or {}),
        client_config=dict(client.config or {}),
        firm_settings=parts.firm.settings(),
        exhibits=tuple(
            Exhibit(d.title, (d.source_type or "").removeprefix("upload:"))
            for d in await session.scalars(
                select(Document)
                .where(
                    Document.case_id == case.id,
                    Document.document_type == "account_media",
                    Document.status == "final",
                )
                .order_by(Document.created_at, Document.id)
            )
        ),
        scra_identifiers=((scra.metadata_ or {}).get("identifiers_used") if scra else None),
        scra_reviewer=await _approver(session, plan_id, SCRA_REVIEW_RULE),
    )


async def _person(session: Any, user_id: UUID | None) -> Person | None:
    user = await session.get(User, user_id) if user_id else None
    return Person(user.id, user.display_name, user.email) if user else None


async def _approver(session: Any, plan_id: UUID | None, approval_rule: str) -> Person | None:
    """Who approved the latest `approval_rule` approval in this plan."""
    if plan_id is None:
        return None
    reviewer = await session.scalar(
        select(Approval.reviewer_user_id)
        .join(AgentTask, AgentTask.id == Approval.target_id)
        .where(
            AgentTask.plan_id == plan_id,
            Approval.status == "approved",
            AgentTask.result_refs["approval_rule"].astext == approval_rule,
        )
        .order_by(Approval.decided_at.desc())
        .limit(1)
    )
    return await _person(session, reviewer)


async def _lawsuit_facts(session: Any, case_id: UUID) -> LawsuitFacts | None:
    lawsuit = await session.scalar(
        select(Lawsuit)
        .where(Lawsuit.case_id == case_id)
        .order_by(Lawsuit.created_at.desc())
        .limit(1)
    )
    if lawsuit is None:
        return None
    service = tuple(
        CourtEvent(a.activity_type, a.event_at, (a.metadata_ or {}).get("details") or {})
        for a in await session.scalars(
            select(CourtActivity)
            .where(
                CourtActivity.lawsuit_id == lawsuit.id,
                CourtActivity.activity_type.in_(SERVICE_EVENTS),
                CourtActivity.verification_status == "verified",
            )
            .order_by(CourtActivity.event_at, CourtActivity.created_at)
        )
    )
    contact = await session.scalar(  # verified or not: serving notice is the safer side (D40)
        select(CaseEvent.id).where(
            CaseEvent.case_id == case_id,
            CaseEvent.event_type == "defendant_contact",
            CaseEvent.occurred_at >= lawsuit.created_at,
        )
    )
    paid = Decimal("0.00")
    if lawsuit.filed_at is not None:
        paid = await session.scalar(
            select(func.coalesce(func.sum(PaymentRecord.amount), 0)).where(
                PaymentRecord.case_id == case_id,
                PaymentRecord.status == "settled",
                PaymentRecord.settled_at > lawsuit.filed_at,
            )
        )
    return LawsuitFacts(
        court_identifier=lawsuit.court_identifier,
        court_case_number=lawsuit.court_case_number,
        filed_at=lawsuit.filed_at,
        plaintiff=lawsuit.plaintiff_snapshot,
        metadata=dict(lawsuit.metadata_ or {}),
        attorney=await _person(session, lawsuit.assigned_attorney_id),
        service=service,
        defendant_contact=contact is not None,
        post_filing_payments=Decimal(paid),
    )


async def _dispute_facts(
    session: Any, case_id: UUID, subject_event_id: UUID | None
) -> DisputeFacts | None:
    """The dispute a response answers, and the latest earlier dispute we already answered with
    a full verification (L02 / L04) - what L18 refers back to."""
    if subject_event_id is None:
        return None
    subject = await session.get(CaseEvent, subject_event_id)
    if subject is None or subject.case_id != case_id:
        raise NotFoundError(f"Event {subject_event_id} is not on this case")
    mailed = (
        await session.scalars(
            select(CaseEvent)
            .where(CaseEvent.case_id == case_id, CaseEvent.event_type == "dispute_response.mailed")
            .order_by(CaseEvent.occurred_at.desc())
        )
    ).all()
    for response in mailed:
        payload = response.payload or {}
        answered = payload.get("answers_event_id")
        if (
            payload.get("template") in ANSWERED_WITH_FULL_VERIFICATION
            and answered
            and (answered != str(subject.id))
        ):
            earlier = await session.get(CaseEvent, UUID(answered))
            if earlier is not None:
                return DisputeFacts(subject.occurred_at, earlier.occurred_at, response.occurred_at)
    return DisputeFacts(subject.occurred_at)


async def case_timezone(session: Any, case_id: UUID, *, at: datetime | None = None) -> str:
    """The case's jurisdiction time zone (rule documents.jurisdiction_timezone, by the consumer's
    mailing state) - the same one the builder prints dates in."""
    case = await session.get(Case, case_id)
    if case is None:
        raise NotFoundError(f"Case {case_id} not found")
    account = await session.get(Account, case.account_id)
    consumer = await session.get(Consumer, account.consumer_id) if account else None
    addresses = (consumer.contact_data or {}).get("addresses") if consumer else None
    state = addresses[0].get("state") if addresses and isinstance(addresses[0], dict) else None
    rule = (await load_rule_set(session, at=at)).get(TIMEZONE_RULE)
    zone = ((rule.parameters.get("by_state") or {}) if rule else {}).get(state or "")
    if not zone:
        raise PermanentBusinessError(
            f"Case {case.case_number}: no time zone for the consumer's mailing state "
            f"({TIMEZONE_RULE})"
        )
    return str(zone)


def _name_still_as_parsed(record: IntakeRecord | None, legal_name: str | None) -> bool:
    """D12: the placement's name filled its whole field AND nobody has changed the consumer's
    name since (a corrected / confirmed name lifts the refusal)."""
    parsed = (record.parsed_data or {}) if record else {}
    if not parsed.get("name_fills_field"):
        return False
    parts = parsed.get("name") or {}
    as_parsed = " ".join(
        p for p in (parts.get(k) for k in ("first", "middle", "last", "suffix")) if p
    )
    return " ".join((legal_name or "").split()) == as_parsed


# ---------------------------------------------------------------- mapping (pure)


@dataclass
class _Itemization:
    date: date
    amount: Decimal
    interest: Decimal
    fees: Decimal
    payments: Decimal


@dataclass
class _Context:
    facts: CaseFacts
    rules_used: set[str] = field(default_factory=set)

    @cached_property
    def suit(self) -> _Court:
        return _Court(self)

    # ---- rules
    def rule(self, key: str) -> Mapping[str, Any]:
        found = self.facts.rules.get(key)
        if found is None:
            raise Missing(f"no firm rule {key} in force")
        self.rules_used.add(found.ref)
        return found.parameters

    # ---- letters (P7) and disputes
    def signer(self) -> tuple[str, str]:
        params = self.rule(SIGNER_RULE)
        if params.get("signer") != "firm":
            raise Missing(f"{SIGNER_RULE}: only signer firm is supported")
        return name_text(self.facts.firm_name, "firm name"), ""

    def dispute_date(self, which: str) -> date:
        dispute = self.facts.dispute
        if dispute is None:
            raise Missing("no dispute is being answered")
        moment = getattr(dispute, which)
        if moment is None:
            raise Missing("no earlier dispute was answered with a full verification")
        return local_date(moment, self.timezone)

    def enclosure_titles(self) -> list[str]:
        if self.facts.dispute is None:
            raise Missing("no dispute is being answered")
        titles = [name_text(e.get("title"), "enclosure title")
                  for e in self.facts.choices.get("enclosures") or []]  # fmt: skip
        if not titles:
            raise Missing("no enclosures were chosen (D47)")
        return titles

    # ---- consumer / address
    @cached_property
    def address(self) -> Address:
        if not self.facts.addresses:
            raise Missing("the consumer has no mailing address")
        return self.facts.addresses[0]

    @cached_property
    def state(self) -> str:
        if not self.address.state:
            raise Missing("the consumer's mailing state is not stored")
        return self.address.state

    @cached_property
    def timezone(self) -> str:
        zones = self.rule(TIMEZONE_RULE).get("by_state") or {}
        zone = zones.get(self.state)
        if not zone:
            raise Missing(f"{TIMEZONE_RULE} has no time zone for state {self.state}")
        try:
            ZoneInfo(zone)
        except ZoneInfoNotFoundError:
            raise Missing(f"{TIMEZONE_RULE}: unknown time zone for state {self.state}") from None
        return str(zone)

    @cached_property
    def letter_date(self) -> date:
        return local_date(self.facts.as_of, self.timezone)

    def consumer_name(self) -> str:
        if self.facts.consumer_name_may_be_truncated:
            raise Missing("the name fills the placement file's name field and may be cut off (D12)")
        return name_text(self.facts.consumer_name, "consumer name")

    def require_not_represented(self) -> None:
        if self.facts.represented_by_attorney:
            raise Missing(
                "the consumer is represented by an attorney; counsel's details are not "
                "stored yet (decision O8)"
            )

    # ---- account
    @property
    def ownership(self) -> str:
        found = OWNERSHIP.get(self.facts.client_type)
        if found is None:
            raise Missing("client type is neither original_creditor nor debt_buyer")
        return found

    @cached_property
    def display(self) -> tuple[int, str]:
        setting = self.facts.client_settings.get("account_number_display")
        if not isinstance(setting, Mapping) or not setting.get("last_digits"):
            raise Missing(
                f"client settings {self.facts.client_settings_id} have no account_number_display"
            )
        return int(setting["last_digits"]), str(setting.get("mask", ""))

    def original_creditor(self) -> Mapping[str, Any]:
        found = self.facts.account_extra.get("original_creditor")
        if not isinstance(found, Mapping):
            raise Missing(
                "original creditor is not stored (accounts.extra_data.original_creditor, "
                "from the client's placement file - decision O1)"
            )
        return found

    def last_digits(self) -> str:
        digits, _ = self.display
        if self.ownership == "original":
            number = self.facts.external_account_id or ""
            source = "accounts.external_account_id"
        else:
            number = str(self.original_creditor().get("account_last_digits") or "")
            source = "accounts.extra_data.original_creditor.account_last_digits"
        tail = number[-digits:]
        if len(tail) < digits or not tail.isdigit():
            raise Missing(f"the account number does not end in {digits} digits ({source})")
        return tail

    def creditor_current(self) -> str:
        return name_text(self.facts.creditor_name, "creditor name")

    def creditor_original(self) -> str:
        if self.ownership == "original":
            return self.creditor_current()
        return name_text(self.original_creditor().get("name"), "original creditor name")

    def creditor_on(self, day: date) -> str:
        """Owner of the debt on a date: the last recorded transfer on or before it, else the
        original creditor (rule lifecycle.validation.itemization `creditor_on_date`)."""
        if self.ownership == "original":
            return self.creditor_current()
        owner = self.creditor_original()
        transfers: list[tuple[date, str]] = []
        for transfer in self.facts.account_extra.get("chain_of_title") or []:
            when = _iso_date(transfer.get("date"))
            if when is None:
                raise Missing("a chain-of-title entry has no valid date")
            transfers.append((when, name_text(transfer.get("name"), "chain-of-title name")))
        transfers.sort(key=lambda t: t[0])  # by date, whatever order they were stored in
        for (when, name), later in pairwise(transfers):
            if when == later[0] and name != later[1]:
                raise Missing("two chain-of-title transfers on the same date name different owners")
        for when, name in transfers:
            if when <= day:
                owner = name
        return owner

    # ---- itemization (D1, D2)
    @cached_property
    def itemization(self) -> _Itemization:
        params = self.rule(ITEMIZATION_RULE)
        if params.get("reference_date") != "charge_off":
            raise Missing(f"{ITEMIZATION_RULE}: only reference_date charge_off is supported")
        if self.facts.charge_off_date is None:
            raise Missing("charge-off date is not stored (accounts.charge_off_date)")
        reported = self.facts.account_extra.get("itemization")
        if not isinstance(reported, Mapping):
            raise Missing(
                "the client's itemization figures are not stored (accounts.extra_data."
                "itemization); rule says fail when not reported"
            )
        missing = [k for k in ("amount", "interest", "fees", "payments", "as_of")
                   if reported.get(k) in (None, "")]  # fmt: skip
        if missing:
            raise Missing(f"itemization figures missing {', '.join(missing)}")
        through = _iso_date(reported["as_of"])
        if through is None:
            raise Missing("itemization as_of is not a valid date")
        try:
            buckets = {k: Decimal(str(reported[k])) for k in ("interest", "fees", "payments")}
            amount = Decimal(str(reported["amount"]))
        except InvalidOperation:
            raise Missing("an itemization figure is not a number") from None
        for t in self.facts.transactions:
            if t.effective_date <= through:
                continue
            bucket = ACTIVITY_BUCKET.get(t.kind)
            if bucket is None:
                raise Missing(f"account transaction type {t.kind!r} is not mapped to itemization")
            buckets[bucket] += t.amount
        if params.get("reconcile_with_current_balance", True):
            if self.facts.current_balance is None:
                raise Missing("current balance is not stored")
            total = amount + buckets["interest"] + buckets["fees"] - buckets["payments"]
            if total != self.facts.current_balance:
                raise Missing(
                    "itemization does not reconcile with accounts.current_balance "
                    "(amount + interest + fees - payments)"
                )
        return _Itemization(self.facts.charge_off_date, amount, **buckets)

    # ---- validation period (D3)
    @cached_property
    def validation_end(self) -> date:
        """Counted by the shared deadline math (app/lifecycle/calendar.py) from the letter date."""
        params = self.rule(PERIOD_END_RULE)
        if "count" not in params and "assumed_receipt_business_days" in params:
            # Rule versions pinned by as_of still use the shape from before the shared calendar.
            return _legacy_validation_end(self.letter_date, params)
        try:
            rule = CountingRule.from_parameters(PERIOD_END_RULE, params)
            calendar = None
            if rule.calendar:
                found = self.facts.rules.get(rule.calendar)
                if found is None:
                    raise Missing(f"no calendar {rule.calendar} in force")
                self.rules_used.add(found.ref)
                calendar = Calendar.from_parameters(rule.calendar, found.ref, found.parameters)
            return due_date(self.facts.as_of, rule, self.timezone, calendar).due_date
        except CountingError as exc:
            raise Missing(str(exc)) from None


def _legacy_validation_end(letter: date, params: Mapping[str, Any]) -> date:
    """The pre-calendar period end: letter date + N business days + the period, no roll-forward.

    Holidays lived on the rule itself (`legal_public_holidays`), not in a named calendar.
    """
    lists = params.get("legal_public_holidays") or {}
    if not isinstance(lists, dict):
        raise Missing(f"{PERIOD_END_RULE}: legal_public_holidays must be a year map")
    holidays: set[date] = set()
    try:
        for days in lists.values():
            holidays.update(date.fromisoformat(str(raw)) for raw in days)
        receipt_days = int(params["assumed_receipt_business_days"])
        period = int(params["period_days"]) + int(params.get("extra_days", 0))
    except (KeyError, TypeError, ValueError) as exc:
        raise Missing(f"{PERIOD_END_RULE}: {exc}") from None
    received = _add_business_days(letter, receipt_days, holidays)
    for year in range(letter.year, received.year + 1):
        if str(year) not in lists:
            raise Missing(f"{PERIOD_END_RULE} has no legal public holiday list for {year}")
    if params.get("roll_forward"):
        raise Missing(f"{PERIOD_END_RULE}: roll_forward is not supported")
    return received + timedelta(days=period)


def _add_business_days(start: date, days: int, holidays: set[date]) -> date:
    current, counted = start, 0
    while counted < days:
        current += timedelta(days=1)
        if current.weekday() < 5 and current not in holidays:
            counted += 1
    return current


class _Court:
    """Court-document helpers (docs/litigation.md d), on the case's lawsuit."""

    def __init__(self, c: _Context) -> None:
        self.c = c

    @property
    def lawsuit(self) -> LawsuitFacts:
        if self.c.facts.lawsuit is None:
            raise Missing("the case has no lawsuit yet")
        return self.c.facts.lawsuit

    def court(self) -> Mapping[str, Any]:
        key = self.lawsuit.court_identifier or ""
        found = (self.c.rule(COURTS_RULE).get("courts") or {}).get(key)
        if not isinstance(found, Mapping):
            raise Missing(f"the lawsuit's court is not in {COURTS_RULE}")
        return found

    def claim(self, name: str) -> Any:
        return (self.lawsuit.metadata.get("claim") or {}).get(name)

    def attorney(self) -> Person:
        if self.lawsuit.attorney is None:
            raise Missing("the lawsuit has no assigned attorney")
        return self.lawsuit.attorney

    def attorney_setting(self, name: str) -> str:
        email = self.attorney().email
        entry = (self.c.facts.firm_settings.get("attorneys") or {}).get(email)
        value = entry.get(name) if isinstance(entry, Mapping) else None
        if not value:
            raise Missing(f"firm settings have no attorneys.<the attorney>.{name} (D13)")
        return str(value)

    def filed_date(self) -> date:
        """The clerk's filing date; before it, the documents filed with the complaint carry the
        filing day (D58: one envelope)."""
        filed = self.lawsuit.filed_at
        return local_date(filed, self.c.timezone) if filed else self.c.letter_date

    def _service_snapshot(self, name: str) -> Any:
        """The method frozen when the suit opened. Missing keys fall back to the live rule,
        which is also what a document sees before any suit exists."""
        stored = self.lawsuit.metadata.get("service") or {}
        if isinstance(stored, Mapping) and stored.get(name) not in (None, ""):
            return stored[name]
        rule_name = "first_method" if name == "method" else name
        return self.c.rule(SERVICE_RULE).get(rule_name)

    def service_method(self) -> str:
        perfected = self.lawsuit.latest("service_perfected")
        if perfected is not None:
            label = SERVICE_METHOD_LABELS.get(str(perfected.details.get("method")))
            if not label:
                raise Missing("the service_perfected report has no known method")
            return label
        return name_text(self._service_snapshot("method"), "first service method")

    def ordinary_mail_waiver(self) -> bool:
        stored = self.lawsuit.metadata.get("service") or {}
        if isinstance(stored, Mapping) and "ordinary_mail_waiver" in stored:
            return bool(stored["ordinary_mail_waiver"])
        return bool(self.c.rule(SERVICE_RULE).get("ordinary_mail_waiver"))

    def planned_service_method(self) -> str:
        """The method the suit was opened with: the reissue method once certified mail failed."""
        if self.reissue():
            return name_text(self._service_snapshot("reissue_method"), "reissue service method")
        return name_text(self._service_snapshot("method"), "first service method")

    def reissue(self) -> CourtEvent | None:
        """The certified-mail failure that service is re-issued after (unclaimed), if latest."""
        latest = self.lawsuit.latest(*SERVICE_EVENTS)
        return latest if latest is not None and latest.kind == "certified_mail_unclaimed" else None

    def transfers(self) -> list[tuple[date, str]]:
        if self.c.ownership == "original":
            return []
        found: list[tuple[date, str]] = []
        for transfer in self.c.facts.account_extra.get("chain_of_title") or []:
            when = _iso_date(transfer.get("date"))
            if when is None:
                raise Missing("a chain-of-title entry has no valid date")
            found.append((when, name_text(transfer.get("name"), "chain-of-title name")))
        if not found:
            raise Missing("the chain of title is not stored (accounts.extra_data.chain_of_title)")
        return sorted(found, key=lambda t: t[0])

    def exhibits(self) -> list[dict[str, str]]:
        if not self.c.facts.exhibits:
            raise Missing("no account documents are attached to the case (D47)")
        return [
            {"label": _exhibit_label(i), "description": name_text(e.title, "exhibit title")}
            for i, e in enumerate(self.c.facts.exhibits)
        ]

    def affiant(self, name: str) -> str:
        found = self.c.facts.client_config.get("affiant")
        value = found.get(name) if isinstance(found, Mapping) else None
        if not value:
            raise Missing(
                f"the client's affiant {name} is not stored (clients.config.affiant, G15)"
            )
        return name_text(str(value), f"affiant {name}")


def _exhibit_label(index: int) -> str:
    if index >= 26:
        raise Missing("more than 26 exhibits")
    return chr(ord("A") + index)


def _iso_date(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        return None


Resolver = Callable[[_Context], Any]


def _address_line1(c: _Context) -> str:
    return name_text(c.address.line1, "street address")


def _address_line2(c: _Context) -> str:
    return " ".join((c.address.line2 or "").split())


def _csz(c: _Context) -> str:
    a = c.address
    return city_state_zip(a.city, a.state, a.zip)


def _recipient(fn: Resolver) -> Resolver:
    def resolve(c: _Context) -> Any:
        c.require_not_represented()
        return fn(c)

    return resolve


def _pre_suit(before: Resolver, after: Resolver) -> Resolver:
    """Fields a letter may show before suit (`before`) and a court document after (`after`)."""

    def resolve(c: _Context) -> Any:
        return after(c) if c.facts.lawsuit is not None else before(c)

    return resolve


def _service_date(c: _Context) -> str:
    perfected = c.suit.lawsuit.latest("service_perfected")
    if perfected is None:
        raise Missing("service is not perfected")
    return long_date(local_date(perfected.occurred_at, c.timezone))


def _chain(c: _Context) -> list[dict[str, str]]:
    return [{"name": n, "date": long_date(d)} for d, n in c.suit.transfers()]


def _seller(c: _Context) -> str:
    """Debt buyers: who sold the account to the plaintiff (the owner before the last transfer)."""
    transfers = c.suit.transfers()
    if not transfers:
        return ""
    if len(transfers) == 1:
        return c.creditor_original()
    return transfers[-2][1]


def _purchase_date(c: _Context) -> str:
    transfers = c.suit.transfers()
    return long_date(transfers[-1][0]) if transfers else ""


def _bill_of_sale_exhibit(c: _Context) -> str:
    if c.ownership == "original":
        return ""
    for i, exhibit in enumerate(c.facts.exhibits):
        if exhibit.kind == "bill_of_sale":
            return _exhibit_label(i)
    raise Missing("no bill of sale is attached (debt buyer, D47)")


def _post_statement_payments(c: _Context) -> bool:
    through = _iso_date((c.facts.account_extra.get("itemization") or {}).get("as_of"))
    if through is None:
        raise Missing("the statement (itemization) date is not stored")
    return any(
        t.kind in ("payment", "credit") and t.effective_date > through for t in c.facts.transactions
    )


def _service_reason(c: _Context) -> str:
    failed = c.suit.reissue()
    if failed is None:
        return ""
    on = long_date(local_date(failed.occurred_at, c.timezone))
    return f"Certified mail service was returned unclaimed on {on}."


def _ordinary_mail_date(c: _Context) -> str:
    refused = c.suit.lawsuit.latest("service_refused")
    when = _iso_date(refused.details.get("ordinary_mail_on")) if refused else None
    if when is None:
        raise Missing("no service_refused report gives ordinary_mail_on (the clerk's mailing)")
    return long_date(when)


def _certified_result(c: _Context) -> str:
    failed = c.suit.lawsuit.latest("service_refused", "certified_mail_unclaimed")
    if failed is None:
        raise Missing("no certified-mail service came back refused or unclaimed")
    return "refused" if failed.kind == "service_refused" else "unclaimed"


def _scra_affiant(c: _Context) -> Person:
    if c.facts.scra_reviewer is None:
        raise Missing(f"no approved {SCRA_REVIEW_RULE} in this plan (the DMDC reviewer, D22)")
    return c.facts.scra_reviewer


def _scra_affiant_title(c: _Context) -> str:
    email = _scra_affiant(c).email
    entry = (c.facts.firm_settings.get("staff") or {}).get(email)
    title = entry.get("title") if isinstance(entry, Mapping) else None
    if not title:
        raise Missing("firm settings have no staff.<the reviewer>.title (G13)")
    return str(title)


def _defendants(c: _Context) -> list[dict[str, str]]:
    c.require_not_represented()
    line1 = _address_line1(c)
    line2 = _address_line2(c)
    return [
        {
            "name": c.consumer_name(),
            "address_1": f"{line1}, {line2}" if line2 else line1,
            "city_state_zip": _csz(c),
            "attorney_name": "",
            "attorney_address": "",
        }
    ]


def _number_masked(c: _Context) -> str:
    _, mask = c.display
    return f"{mask}{c.last_digits()}"


def _previous(masked: bool) -> Resolver:
    def resolve(c: _Context) -> str:
        if not c.facts.client_settings.get("show_previous_account_number"):
            return ""
        digits, mask = c.display
        tail = str(c.facts.account_extra.get("previous_account_last_digits") or "")[-digits:]
        if len(tail) < digits or not tail.isdigit():
            raise Missing(
                "previous account number is not stored "
                "(accounts.extra_data.previous_account_last_digits)"
            )
        return f"{mask}{tail}" if masked else tail

    return resolve


def _account_type(c: _Context) -> str:
    labels = c.facts.client_settings.get("account_type_labels") or {}
    label = labels.get(c.facts.product_code or "")
    if not label:
        raise Missing(
            f"client settings {c.facts.client_settings_id} have no account_type_labels entry "
            "for this product code"
        )
    return str(label)


def _is_judgment(c: _Context) -> bool:
    if c.facts.product_code == "judgment":
        raise NotSupported("judgment placements are not built yet (gap G4)")
    return False


def _invoices(c: _Context) -> list[Any]:
    if c.facts.client_settings_id in INVOICE_CLIENT_SETTINGS:
        raise Missing("invoice lines are not stored (gap G5)")
    return []


def _attorney_reviewed(c: _Context) -> bool:
    return c.facts.pre_demand_approval_id is not None


def _military_status(c: _Context) -> str:
    if c.facts.scra_result is None:
        raise Missing("no completed SCRA check")
    status = MILITARY_STATUS.get(c.facts.scra_result)
    if status is None:
        raise Missing("the latest SCRA check is not clear")
    return status


def _military_date(c: _Context) -> str:
    if c.facts.scra_completed_at is None:
        raise Missing("no completed SCRA check")
    return long_date(local_date(c.facts.scra_completed_at, c.timezone))


def _gap(reason: str) -> Resolver:
    def resolve(c: _Context) -> Any:
        raise Missing(reason)

    resolve.unsourced = reason  # type: ignore[attr-defined]
    return resolve


def _rule_needed(rule: str) -> Resolver:
    reason = f"needs firm rule {rule} (docs/case_data_field_map.md)"

    def resolve(c: _Context) -> Any:
        raise NotSupported(reason)

    resolve.unsourced = reason  # type: ignore[attr-defined]
    return resolve


# Every field the builder can supply, by schema path (lists: the list path; its items are built
# whole). Sections present here are "supported"; any other section fails as not supported yet.
RESOLVERS: dict[str, Resolver] = {
    # letter
    "letter.date": lambda c: long_date(c.letter_date),
    "letter.reference": lambda c: name_text(c.facts.case_number, "case number"),
    "letter.attorney_reviewed": _attorney_reviewed,
    "letter.signer": lambda c: c.signer()[0],
    "letter.signer_title": lambda c: c.signer()[1],
    "letter.mini_miranda_full": lambda c: bool(c.rule(MINI_MIRANDA_RULE).get("full_statement")),
    # dispute responses (docs/disputes.md f)
    "dispute.received_date": lambda c: long_date(c.dispute_date("received_at")),
    "dispute.previous_received_date": lambda c: long_date(c.dispute_date("previous_received_at")),
    "dispute.previous_response_date": lambda c: long_date(c.dispute_date("previous_response_at")),
    "dispute.enclosures": lambda c: c.enclosure_titles(),
    "dispute.response": lambda c: " ".join(str(c.facts.choices.get("answer") or "").split()),
    # recipient = the consumer (letters to counsel are refused until O8)
    "recipient.name": _recipient(lambda c: c.consumer_name()),
    "recipient.firm": _recipient(lambda c: ""),
    "recipient.address_1": _recipient(_address_line1),
    "recipient.address_2": _recipient(_address_line2),
    "recipient.city_state_zip": _recipient(_csz),
    "recipient.is_attorney": lambda c: c.facts.represented_by_attorney,
    "recipient.is_third_party": _gap("authorized third parties are not stored (gap G3)"),
    # consumer
    "consumer.name": lambda c: c.consumer_name(),
    "consumer.address_1": _address_line1,
    "consumer.address_2": _address_line2,
    "consumer.city_state_zip": _csz,
    # account
    "account.number_masked": _number_masked,
    "account.last4": lambda c: c.last_digits(),
    "account.previous_number": _previous(masked=True),
    "account.previous_last4": _previous(masked=False),
    "account.type": _account_type,
    "account.ownership": lambda c: c.ownership,
    "account.is_judgment": _is_judgment,
    "account.creditor_current": lambda c: c.creditor_current(),
    "account.creditor_original": lambda c: c.creditor_original(),
    "account.creditor_at_itemization": lambda c: c.creditor_on(c.itemization.date),
    "account.original_creditor_address": lambda c: name_text(
        c.original_creditor().get("address"), "original creditor address"
    ),
    "account.invoices": _invoices,
    # itemization / balance / validation
    "itemization.date": lambda c: long_date(c.itemization.date),
    "itemization.amount": lambda c: money(c.itemization.amount, "itemization amount"),
    "itemization.interest": lambda c: money(c.itemization.interest, "interest"),
    "itemization.fees": lambda c: money(c.itemization.fees, "fees"),
    "itemization.payments": lambda c: money(c.itemization.payments, "payments"),
    "balance.current": lambda c: money(c.facts.current_balance, "current balance"),
    "validation.end_date": lambda c: long_date(c.validation_end),
    # the lawsuit (docs/litigation.md d); before suit a letter sees '' / the creditor
    "case.number": _pre_suit(lambda c: "", lambda c: c.suit.lawsuit.court_case_number or ""),
    "case.judge": lambda c: str(c.suit.lawsuit.metadata.get("judge") or ""),
    "case.filed_date": lambda c: long_date(c.suit.filed_date()),
    "case.service_date": _service_date,
    "case.service_method": lambda c: c.suit.service_method(),
    "case.ordinary_mail_waiver": lambda c: c.suit.ordinary_mail_waiver(),
    "case.defendant_contact": lambda c: c.suit.lawsuit.defendant_contact,
    "court.name": _pre_suit(
        lambda c: "", lambda c: name_text(c.suit.court().get("name"), "court name")
    ),
    "court.county": lambda c: name_text(c.suit.court().get("county"), "court county"),
    "court.division": lambda c: name_text(c.suit.court().get("division"), "court division"),
    "court.address": lambda c: name_text(c.suit.court().get("address"), "court address"),
    "plaintiff.name": _pre_suit(
        lambda c: c.creditor_current(),
        lambda c: name_text(c.suit.lawsuit.plaintiff, "plaintiff name"),
    ),
    "plaintiff.address": lambda c: name_text(
        c.facts.client_config.get("address"), "the client's address (clients.config.address, G11)"
    ),
    "defendant.name": lambda c: c.consumer_name(),
    "defendants": _defendants,
    "party_represented": lambda c: "Plaintiff",
    "attorney.name": lambda c: name_text(c.suit.attorney().name, "attorney name"),
    "attorney.email": lambda c: c.suit.attorney().email,
    "attorney.bar_no": lambda c: c.suit.attorney_setting("bar_no"),
    "attorney.phone": lambda c: c.suit.attorney_setting("phone"),
    # the claim (rule litigation.claim, frozen on the lawsuit; the attorney's choices)
    "claim.principal": lambda c: money(c.suit.claim("principal"), "claim principal"),
    "claim.interest_rate": lambda c: str(c.suit.claim("interest_rate") or "0%"),
    "claim.interest_from": lambda c: (
        long_date(_iso_date(c.suit.claim("interest_from"))) if c.suit.claim("interest_from") else ""
    ),
    "claim.judgment_interest_rate": lambda c: name_text(
        c.rule(JUDGMENT_INTEREST_RULE).get("wording"), "judgment interest wording"
    ),
    "claim.charge_off_date": lambda c: long_date(c.facts.charge_off_date, "charge-off date"),
    "claim.last_payment_date": lambda c: long_date(
        _iso_date(c.facts.account_extra.get("last_payment_date")),
        "last payment date (accounts.extra_data.last_payment_date)",
    ),
    "claim.venue_basis": lambda c: " ".join(str(c.suit.claim("venue_basis") or "").split()),
    "claim.exhibits": lambda c: c.suit.exhibits(),
    "claim.bill_of_sale_exhibit": _bill_of_sale_exhibit,
    "claim.chain_of_title": _chain,
    "claim.seller": _seller,
    "claim.purchase_date": _purchase_date,
    "claim.post_filing_payments": lambda c: money(
        c.suit.lawsuit.post_filing_payments, "post-filing payments"
    ),
    "claim.statement_source": lambda c: name_text(
        c.suit.claim("statement_source"), "statement source (the attorney's choice)"
    ),
    "claim.post_statement_payments": _post_statement_payments,
    # the client's records custodian (C04, C05)
    "affiant.name": lambda c: c.suit.affiant("name"),
    "affiant.employer": lambda c: c.suit.affiant("employer"),
    "affiant.title": lambda c: c.suit.affiant("title"),
    "affiant.state": lambda c: c.suit.affiant("state"),
    "affiant.county": lambda c: c.suit.affiant("county"),
    # service (C02, C03) and certificates of service (rule litigation.certificate_of_service)
    "service.reissue": lambda c: c.suit.reissue() is not None,
    "service.document": lambda c: "",  # the template's default: the summons and complaint
    "service.document_filed_date": lambda c: "",  # the template falls back to case.filed_date
    "service.party_name": lambda c: c.consumer_name(),
    "service.method": lambda c: c.suit.planned_service_method(),
    "service.address_1": _recipient(_address_line1),
    "service.city_state_zip": _recipient(_csz),
    "service.reason": _service_reason,
    "service.ordinary_mail_date": _ordinary_mail_date,
    "service.certified_result": _certified_result,
    "service_cert.date": lambda c: long_date(c.letter_date),
    "service_cert.method": lambda c: name_text(
        c.rule(CERTIFICATE_RULE).get("method"), "certificate of service method"
    ),
    "served_document": lambda c: name_text(
        c.facts.choices.get("served_document"), "the served document (C18 is not used yet)"
    ),
    # SCRA
    "military.search_date": _military_date,
    "military.status": _military_status,
    "military.identifiers_used": lambda c: name_text(
        c.facts.scra_identifiers, "identifiers the DMDC search used (G14)"
    ),
    "scra_affiant.name": lambda c: name_text(_scra_affiant(c).name, "SCRA affiant name"),
    "scra_affiant.title": _scra_affiant_title,
    "jdx.debtor_name": lambda c: c.consumer_name(),
}


def section_of(path: str) -> str:
    return path.split("[", 1)[0].split(".", 1)[0]


def resolver_path(path: str) -> str:
    """`account.invoices[].amount` -> `account.invoices`; `defendants[].name` -> `defendants`."""
    return path.split("[", 1)[0]


SUPPORTED_SECTIONS = frozenset(section_of(p) for p in RESOLVERS)


def coverage(fields: frozenset[str]) -> tuple[list[str], list[str]]:
    """(sections not supported yet, fields in supported sections with no source yet)."""
    sections = sorted({section_of(f) for f in fields} - SUPPORTED_SECTIONS)
    unsourced = sorted(
        path
        for path in {resolver_path(f) for f in fields if section_of(f) in SUPPORTED_SECTIONS}
        if path not in RESOLVERS or hasattr(RESOLVERS[path], "unsourced")
    )
    return sections, unsourced


def build_from_facts(
    facts: CaseFacts, fields: frozenset[str], extras: dict[str, Any] | None = None
) -> tuple[dict[str, Any], list[str], date | None]:
    """(case data, rule refs used, letter date). Raises CaseDataError naming every problem.
    `extras` (optional) receives raw values worth keeping on the build (validation_end_date)."""
    context = _Context(facts)
    problems: list[str] = []
    # D7: a template package covers one state.
    if facts.template_state:
        if not facts.addresses or not facts.addresses[0].state:
            problems.append("consumer: mailing state is not stored")
        elif facts.addresses[0].state != facts.template_state:
            problems.append(
                f"consumer: mailing state {facts.addresses[0].state} is not covered by this "
                f"template package ({facts.template_state}) - decision D7"
            )
    for name in sorted({section_of(f) for f in fields} - SUPPORTED_SECTIONS):
        problems.append(f"section {name} not supported yet")
    data: dict[str, Any] = {}
    for path in sorted({resolver_path(f) for f in fields if section_of(f) in SUPPORTED_SECTIONS}):
        resolve = RESOLVERS.get(path)
        try:
            if resolve is None:
                raise NotSupported("not supported yet")
            value = resolve(context)
        except Missing as exc:
            problems.append(f"{path}: {exc}")
            continue
        _put(data, path, value)
    if problems:
        raise CaseDataError(facts.template_key, facts.case_number, problems)
    letter = context.letter_date if "letter.date" in fields else None
    if extras is not None and "validation.end_date" in fields:
        extras["validation_end_date"] = context.validation_end
    return data, sorted(context.rules_used), letter


def _put(data: dict[str, Any], path: str, value: Any) -> None:
    head, _, rest = path.partition(".")
    if not rest:
        data[head] = value
    else:
        data.setdefault(head, {})[rest] = value
