"""Litigation, part 1 (docs/litigation.md): suit readiness, the lawsuit, court events, the
default-judgment amount check and the judgment. Deterministic, no AI.

Every legal value comes from a firm rule (`litigation.*`, `courts.directory`); today they are
best guesses marked `needs_attorney_confirmation` (D52), refused outside local/test.

* `suit_readiness` (check): C01's conditions, each a rule; a failure names the condition.
* `open_lawsuit` (action): the `lawsuits` row from the attorney's suit-readiness decision.
* court events (`court: true` in the playbook) become `court_activities` rows; a verified one
  also updates the lawsuit (case number, service, answer, judgment). An unverified report is
  recorded as unverified and changes nothing (D40).
* `default_judgment_amounts` (check): C04, C05 and C06 state the same claim.
* `record_judgment` (action): the `judgments` row from the verified judgment_entered event.

Messages name conditions, fields, ids and rule refs, never a consumer's data.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ConfigurationError, ConflictError, NotFoundError, PermanentBusinessError
from app.db.models import (
    Account,
    AgentTask,
    Approval,
    Case,
    CaseDeadline,
    CaseEvent,
    CaseHold,
    Client,
    ComplianceCheck,
    Consumer,
    CourtActivity,
    Document,
    Judgment,
    Lawsuit,
)
from app.documents.repository import client_document_settings, client_key, current_part
from app.lifecycle.calendar import Calendar, CountingError
from app.rules.repository import Rule, RuleSet, load_rule_set
from app.services.lifecycle import _event
from app.workflows.contracts.lifecycle import StepInput, StepResult

NOTICE_RULE = "litigation.readiness.notice"
HOLDS_RULE = "litigation.readiness.holds"
LIMITATIONS_RULE = "litigation.readiness.limitations"
MEDIA_RULE = "litigation.readiness.media"
SCRA_RULE = "litigation.scra_freshness"
VENUE_RULE = "litigation.venue"
CLAIM_RULE = "litigation.claim"
SERVICE_RULE = "litigation.service.method"
COURTS_RULE = "courts.directory"
NOTICE_IF_APPEARED_RULE = "litigation.default.notice_if_appeared"
SUIT_APPROVAL_RULE = "litigation.approval.suit_readiness"
SCRA_REVIEW_RULE = "litigation.approval.scra_review"
SCRA_CHECK = "scrub.scra"
ACCOUNT_MEDIA = "account_media"
MIDLAND_SETTINGS = "midland"
# A lawsuit that is still being prepared (not yet sent to the court) can be prepared again.
PREPARING = "preparing"
# How a verified court event moves the lawsuit (None: the status stays).
STATUS_AFTER_EVENT: dict[str, str | None] = {
    "complaint_filed": "filed",
    "service_perfected": "served",
    "certified_mail_unclaimed": None,
    "service_refused": None,
    "service_failed": None,
    "answer_filed": "answered",
    "counterclaim_filed": "answered",
    "counterclaim_reply_filed": None,
    "judgment_entered": "judgment",
    "judgment_denied": "default_denied",
}
# A later report never moves the suit backwards. answered and a requested default are different
# branches after service: a default request follows an answer, an answer does not undo one.
_STATUS_RANK = {
    "preparing": 0,
    "submitted": 1,
    "filed": 2,
    "served": 3,
    "answered": 4,
    "default_requested": 5,
    "default_denied": 6,
    "judgment": 7,
}
# Which filing moves the lawsuit to which status (by the templates in the envelope).
STATUS_AFTER_FILING = {"C01": "submitted", "MID01": "submitted", "C04": "default_requested"}
RATE = re.compile(r"^\d{1,2}(\.\d{1,4})?%$")
CONTESTED_PATHS = ("judgment_on_pleadings", "discovery", "settle", "dismiss", "other")
STATEMENT_SOURCES = ("statement", "plaintiff_records")


# ---------------------------------------------------------------- pure helpers


@dataclass(frozen=True)
class Condition:
    name: str
    ok: bool
    detail: str
    rule: str

    def line(self) -> str:
        return f"{'OK  ' if self.ok else 'FAIL'} {self.name}: {self.detail} ({self.rule})"


def years_later(day: date, years: int) -> date:
    """The same day `years` later (28 February for 29 February in a common year)."""
    try:
        return day.replace(year=day.year + years)
    except ValueError:
        return day.replace(year=day.year + years, day=28)


def limitations(
    params: Mapping[str, Any], state: str | None, dates: Mapping[str, date | None], today: date
) -> tuple[bool, str]:
    """Within the limitations period? Counted from the LATEST of the rule's `starts_from` dates."""
    by_state = params.get("by_state") or {}
    if not state or state not in by_state:
        action = params.get("other_states") or "escalate"
        return False, f"no limitations period for state {state or 'unknown'} (rule: {action})"
    spec = by_state[state]
    found = [(dates.get(name), name) for name in spec.get("starts_from") or []]
    known = [(d, name) for d, name in found if d is not None]
    if not known:
        names = " / ".join(spec.get("starts_from") or [])
        return False, f"none of {names} is stored"
    start, name = max(known)
    end = years_later(start, int(spec["years"]))
    if today >= end:
        return False, f"{spec['years']} years from {name} ran out on {end.isoformat()}"
    return True, f"{spec['years']} years from {name}: until {end.isoformat()}"


def freshness_limit(
    params: Mapping[str, Any], settings_id: str, settings: Mapping[str, Any]
) -> tuple[int, str]:
    """(days, unit) a SCRA check may be old: the client's setting, in the client's unit."""
    name = params.get("client_setting")
    value = settings.get(name) if name else None
    if not isinstance(value, int) or value < 0:
        raise PermanentBusinessError(
            f"client settings {settings_id} have no whole-number {name} (rule {SCRA_RULE})"
        )
    unit = (params.get("unit_by_client") or {}).get(settings_id) or params.get("unit")
    if unit not in ("calendar_days", "business_days"):
        raise ConfigurationError(f"{SCRA_RULE}: unit must be calendar_days or business_days")
    return value, str(unit)


def age_in(unit: str, done: date, today: date, calendar: Calendar | None) -> int:
    """How old a check done on `done` is on `today`: calendar days, or open business days after
    `done` up to and including `today`."""
    if unit == "calendar_days":
        return (today - done).days
    if calendar is None:
        raise ConfigurationError("business days need a calendar")
    days, current = 0, done
    while current < today:
        current += timedelta(days=1)
        try:
            days += calendar.is_open(current)
        except CountingError as exc:
            raise ConfigurationError(str(exc)) from None
    return days


def court_for(directory: Mapping[str, Any], zip_code: str | None) -> tuple[str, Mapping[str, Any]]:
    """The directory court whose venue covers the consumer's ZIP (exactly one)."""
    digits = "".join(ch for ch in zip_code or "" if ch.isdigit())
    if len(digits) < 5:
        raise LookupError("the consumer's ZIP is not stored")
    found = [
        (key, court)
        for key, court in sorted((directory.get("courts") or {}).items())
        if any(digits.startswith(str(p)) for p in court.get("venue_zip_prefixes") or [])
    ]
    if len(found) != 1:
        raise LookupError(
            "no court in the directory covers the consumer's ZIP"
            if not found
            else "more than one court covers the consumer's ZIP"
        )
    return found[0]


def decimal_amount(text: Any, what: str) -> Decimal:
    """'$1,234.56' or '1234.56' -> Decimal; problems name the field only."""
    try:
        value = Decimal(str(text).replace("$", "").replace(",", "").strip())
    except InvalidOperation:
        raise PermanentBusinessError(f"{what} is not an amount") from None
    if value < 0:
        raise PermanentBusinessError(f"{what} is negative")
    return value


def rate_fraction(text: Any, what: str) -> Decimal | None:
    """'3%' -> 0.03 (judgments.interest_rate is a fraction); '' -> None."""
    if text in (None, ""):
        return None
    raw = str(text).strip().replace(" ", "")
    if not RATE.match(raw):
        raise PermanentBusinessError(f"{what} must look like 3% or 3.25%")
    return Decimal(raw[:-1]) / 100


def judgment_interest(text: Any) -> Decimal | None:
    """The entry's rate as a fraction. Words ('the statutory rate') are kept as text, not an error:
    the event is already recorded, and a raise here would stick the case."""
    if text in (None, ""):
        return None
    raw = str(text).strip().replace(" ", "")
    if not RATE.match(raw):
        return None
    return Decimal(raw[:-1]) / 100


def status_advances(current: str | None, new: str) -> bool:
    """True when `new` is further along than the lawsuit's current status."""
    rank = _STATUS_RANK.get(new)
    if rank is None:
        return False
    return rank > _STATUS_RANK.get(current or "", -1)


def pre_suit_covers_notice(
    status: str | None, source_at: datetime | None, mailed_at: datetime
) -> bool:
    """The completed pre-suit deadline was counted from this mailing, or from something later."""
    return status == "completed" and source_at is not None and source_at >= mailed_at


def venue_outcome(
    court_key: str, court: Mapping[str, Any], balance: Decimal | None
) -> tuple[bool, str]:
    """Whether the claim is within the court's limit. A missing limit is a failed condition."""
    try:
        limit = decimal_amount(court.get("claim_limit"), "the court's claim limit")
    except PermanentBusinessError as exc:
        return False, str(exc)
    if balance is None or balance > limit:
        return False, f"the balance is above {court_key}'s claim limit"
    return True, f"court {court_key} ({court.get('county')} County)"


def amount_problems(claims: Mapping[str, Mapping[str, Any]]) -> list[str]:
    """D60/rule 18: every document states the same claim. `claims`: template -> its claim data."""
    problems: list[str] = []
    for name in ("principal", "interest_rate", "interest_from"):
        stated = {t: c[name] for t, c in claims.items() if name in c}
        if not stated:
            continue
        if name == "principal" and len(stated) != len(claims):
            missing = sorted(set(claims) - set(stated))
            problems.append(f"principal is not stated in {', '.join(missing)}")
        if len(set(stated.values())) > 1:
            problems.append(f"{name} differs between {', '.join(sorted(stated))}")
    return problems


# ---------------------------------------------------------------- shared reads


async def _rule(rules: RuleSet, key: str) -> Rule:
    rule = rules.get(key)
    if rule is None:
        raise ConfigurationError(f"No firm rule {key} in force")
    return rule


async def _calendar(rules: RuleSet, key: str | None) -> Calendar | None:
    if not key:
        return None
    found = await _rule(rules, key)
    try:
        return Calendar.from_parameters(found.rule_key, found.ref, found.parameters)
    except CountingError as exc:
        raise ConfigurationError(str(exc)) from None


async def client_settings(session: AsyncSession, client: Client) -> tuple[str, dict[str, Any]]:
    settings_id = client_document_settings(client)
    return settings_id, (await current_part(session, client_key(settings_id))).settings()


async def case_parts(
    session: AsyncSession, case_id: UUID
) -> tuple[Case, Account, Consumer, Client]:
    case = await session.get(Case, case_id)
    if case is None:
        raise NotFoundError(f"Case {case_id} not found")
    account = await session.get(Account, case.account_id)
    consumer = await session.get(Consumer, account.consumer_id) if account else None
    client = await session.get(Client, case.client_id)
    assert account is not None and consumer is not None and client is not None
    return case, account, consumer, client


def _address(consumer: Consumer) -> Mapping[str, Any]:
    addresses = (consumer.contact_data or {}).get("addresses") or []
    return addresses[0] if addresses and isinstance(addresses[0], dict) else {}


def _today(now: datetime, zone: str) -> date:
    return now.astimezone(ZoneInfo(zone)).date()


async def scra_fresh(
    session: AsyncSession, case: Case, client: Client, rules: RuleSet, rule_key: str, now: datetime
) -> tuple[str, str, Rule, ComplianceCheck | None]:
    """('fresh' | 'stale' | 'missing', detail, rule, the latest check) by the client's rule."""
    from app.documents.case_data import case_timezone

    rule = await _rule(rules, rule_key)
    latest = await session.scalar(
        select(ComplianceCheck)
        .where(
            ComplianceCheck.case_id == case.id,
            ComplianceCheck.check_type == SCRA_CHECK,
            ComplianceCheck.status == "completed",
        )
        .order_by(ComplianceCheck.completed_at.desc())
        .limit(1)
    )
    if latest is None or latest.completed_at is None:
        return "missing", f"no completed {SCRA_CHECK}", rule, None
    settings_id, settings = await client_settings(session, client)
    days, unit = freshness_limit(rule.parameters, settings_id, settings)
    zone = await case_timezone(session, case.id)
    calendar = await _calendar(rules, rule.parameters.get("calendar"))
    age = age_in(unit, _today(latest.completed_at, zone), _today(now, zone), calendar)
    label = unit.replace("_", " ")
    outcome = "fresh" if age <= days else "stale"
    return (
        outcome,
        f"{SCRA_CHECK} is {age} {label} old (max {days}, client {settings_id})",
        rule,
        latest,
    )


# ---------------------------------------------------------------- suit readiness (check)


async def suit_readiness(session: AsyncSession, params: StepInput) -> StepResult:
    from app.documents.case_data import case_timezone

    case, account, consumer, client = await case_parts(session, params.case_id)
    rules = await load_rule_set(session)
    now = await session.scalar(select(func.now()))
    zone = await case_timezone(session, case.id)
    conditions: list[Condition] = []
    court_key = ""

    # 1. the notice: mailed, the pre-suit period has run, nothing came back since
    rule = await _rule(rules, NOTICE_RULE)
    mailed = await session.scalar(
        select(CaseEvent)
        .where(
            CaseEvent.case_id == case.id, CaseEvent.event_type == rule.parameters["notice_event"]
        )
        .order_by(CaseEvent.occurred_at.desc())
        .limit(1)
    )
    if mailed is None:
        conditions.append(Condition("notice", False, "no validation notice was mailed", rule.ref))
    else:
        pre_suit = await session.scalar(
            select(CaseDeadline)
            .where(
                CaseDeadline.case_id == case.id,
                CaseDeadline.approved_rule_ref.startswith(f"{rule.parameters['pre_suit_rule']}@"),
            )
            .order_by(CaseDeadline.created_at.desc())
            .limit(1)
        )
        mailing_day = datetime.combine(_today(mailed.occurred_at, zone), time.min, ZoneInfo(zone))
        source_at = None
        if pre_suit is not None and pre_suit.source_event_id is not None:
            source = await session.get(CaseEvent, pre_suit.source_event_id)
            source_at = source.occurred_at if source is not None else None
        # Any report counts, verified or not: an unverified one can only make the case safer (D40).
        returned = await session.scalar(
            select(CaseEvent.id).where(
                CaseEvent.case_id == case.id,
                CaseEvent.event_type == rule.parameters["returned_event"],
                CaseEvent.occurred_at >= mailing_day,
            )
        )
        covers = pre_suit_covers_notice(
            pre_suit.status if pre_suit is not None else None, source_at, mailed.occurred_at
        )
        if pre_suit is None or not covers:
            detail = "the pre-suit period has not run since the notice"
            conditions.append(Condition("notice", False, detail, rule.ref))
        elif returned is not None:
            detail = "mail came back undeliverable since the notice was mailed"
            conditions.append(Condition("notice", False, detail, rule.ref))
        else:
            detail = "notice mailed, pre-suit period run, nothing returned"
            conditions.append(Condition("notice", True, detail, rule.ref))

    # 2. no hold restricts filing
    rule = await _rule(rules, HOLDS_RULE)
    capability = rule.parameters.get("capability") or "file_lawsuit"
    holds = (
        await session.scalars(
            select(CaseHold.hold_type).where(
                CaseHold.case_id == case.id,
                CaseHold.status == "active",
                CaseHold.restricted_capabilities.contains([capability]),
            )
        )
    ).all()
    detail = f"active hold(s): {', '.join(sorted(set(holds)))}" if holds else "no hold"
    conditions.append(Condition("holds", not holds, detail, rule.ref))

    # 3. within limitations
    rule = await _rule(rules, LIMITATIONS_RULE)
    dates = {
        "last_payment_date": _iso((account.extra_data or {}).get("last_payment_date")),
        "charge_off_date": account.charge_off_date,
    }
    ok, detail = limitations(
        rule.parameters, _address(consumer).get("state"), dates, _today(now, zone)
    )
    conditions.append(Condition("limitations", ok, detail, rule.ref))

    # 4. SCRA fresh by the client's rule, and clear
    outcome, detail, scra_rule, latest = await scra_fresh(
        session, case, client, rules, SCRA_RULE, now
    )
    if latest is not None and latest.result != "clear":
        outcome, detail = "not clear", f"the latest {SCRA_CHECK} is not clear"
    conditions.append(Condition("scra", outcome == "fresh", detail, scra_rule.ref))

    # 5. account documents on file
    rule = await _rule(rules, MEDIA_RULE)
    kinds = {
        (source or "").removeprefix("upload:")
        for source in (
            await session.scalars(
                select(Document.source_type).where(
                    Document.case_id == case.id,
                    Document.document_type == ACCOUNT_MEDIA,
                    Document.status == "final",
                )
            )
        ).all()
    }
    wanted_any = list(rule.parameters.get("any_of") or [])
    missing = [] if kinds & set(wanted_any) else [" or ".join(wanted_any)]
    if client.client_type == "debt_buyer":
        missing += [k for k in rule.parameters.get("debt_buyer_also") or [] if k not in kinds]
    detail = f"missing: {', '.join(missing)}" if missing else "account documents on file"
    conditions.append(Condition("media", not missing, detail, rule.ref))

    # 6. a court whose venue covers the consumer, and the claim within its limit
    rule = await _rule(rules, VENUE_RULE)
    directory = await _rule(rules, rule.parameters.get("directory") or COURTS_RULE)
    try:
        court_key, court = court_for(directory.parameters, _address(consumer).get("zip"))
        ok, detail = venue_outcome(court_key, court, account.current_balance)
    except LookupError as exc:
        ok, detail = False, str(exc)
    conditions.append(Condition("venue", ok, detail, f"{rule.ref}, {directory.ref}"))

    failed = [c for c in conditions if not c.ok]
    summary = "\n".join(c.line() for c in conditions)
    refs = {
        "summary": f"Suit readiness:\n{summary}",
        "conditions": json.dumps([c.__dict__ for c in conditions]),
        **({"court": court_key} if court_key else {}),
    }
    if failed:
        return StepResult(
            outcome="not_ready",
            detail="not ready: " + "; ".join(f"{c.name} ({c.detail})" for c in failed),
            refs=refs,
        )
    return StepResult(outcome="ready", detail="all suit-readiness conditions met", refs=refs)


def _iso(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value)) if value else None
    except ValueError:
        return None


# ---------------------------------------------------------------- complaint template (check)


async def complaint_template(session: AsyncSession, params: StepInput) -> StepResult:
    _, _, _, client = await case_parts(session, params.case_id)
    template = "MID01" if client_document_settings(client) == MIDLAND_SETTINGS else "C01"
    return StepResult(outcome="chosen", detail=template, refs={"template": template})


# ---------------------------------------------------------------- the attorney's choices (D45)


async def check_suit_choices(
    session: AsyncSession, settings: Any, task: AgentTask, choices: dict[str, Any] | None
) -> dict[str, Any]:
    """The suit-readiness decision: interest claimed (rule litigation.claim default), venue
    basis, and for Midland the statement source. Stored on the approval task."""
    choices = dict(choices or {})
    unknown = set(choices) - {"interest_rate", "interest_from", "venue_basis", "statement_source"}
    if unknown:
        raise ConflictError(f"Unknown choices {sorted(unknown)}")
    rules = await load_rule_set(session)
    claim = (await _rule(rules, CLAIM_RULE)).parameters
    rate = str(choices.get("interest_rate") or claim.get("interest_rate") or "0%").strip()
    if not RATE.match(rate):
        raise ConflictError("interest_rate must look like 0% or 3.25%")
    interest_from = str(choices.get("interest_from") or "").strip()
    if interest_from and _iso(interest_from) is None:
        raise ConflictError("interest_from must be a date (YYYY-MM-DD)")
    if Decimal(rate[:-1]) > 0 and not interest_from:
        raise ConflictError("interest_from is required when interest is claimed")
    venue_basis = " ".join(str(choices.get("venue_basis") or "").split())
    if len(venue_basis) > 500:
        raise ConflictError("venue_basis must be at most 500 characters")
    _, _, _, client = await case_parts(session, task.case_id)
    stored: dict[str, Any] = {
        "interest_rate": rate,
        "interest_from": interest_from if Decimal(rate[:-1]) > 0 else "",
        "venue_basis": venue_basis,
    }
    source = choices.get("statement_source")
    if client_document_settings(client) == MIDLAND_SETTINGS:
        source = source or "statement"
        if source not in STATEMENT_SOURCES:
            raise ConflictError(f"statement_source must be one of {list(STATEMENT_SOURCES)}")
        stored["statement_source"] = source
    elif source:
        raise ConflictError("statement_source is only for Midland complaints")
    return stored


async def check_contested_choices(
    session: AsyncSession, settings: Any, task: AgentTask, choices: dict[str, Any] | None
) -> dict[str, Any]:
    """The attorney's contested-case path (the flows themselves are not built yet)."""
    choices = dict(choices or {})
    unknown = set(choices) - {"path", "note"}
    if unknown:
        raise ConflictError(f"Unknown choices {sorted(unknown)}")
    if choices.get("path") not in CONTESTED_PATHS:
        raise ConflictError(f"path must be one of {list(CONTESTED_PATHS)}")
    note = choices.get("note") or ""
    if not isinstance(note, str) or len(note) > 2000:
        raise ConflictError("note must be text of at most 2000 characters")
    return {"path": choices["path"], "note": note}


# ---------------------------------------------------------------- the lawsuit (action)


async def approved_in_plan(
    session: AsyncSession, plan_id: UUID, approval_rule: str
) -> tuple[Approval, AgentTask] | None:
    """The latest approved approval of `approval_rule` in this plan, with its task."""
    row = (
        await session.execute(
            select(Approval, AgentTask)
            .join(AgentTask, AgentTask.id == Approval.target_id)
            .where(
                AgentTask.plan_id == plan_id,
                Approval.status == "approved",
                AgentTask.result_refs["approval_rule"].astext == approval_rule,
            )
            .order_by(Approval.decided_at.desc())
            .limit(1)
        )
    ).first()
    return (row[0], row[1]) if row else None


async def current_lawsuit(session: AsyncSession, case_id: UUID) -> Lawsuit | None:
    return await session.scalar(
        select(Lawsuit)
        .where(Lawsuit.case_id == case_id)
        .order_by(Lawsuit.created_at.desc())
        .limit(1)
    )


async def open_lawsuit(session: AsyncSession, params: StepInput) -> StepResult:
    case, account, consumer, client = await case_parts(session, params.case_id)
    existing = await current_lawsuit(session, case.id)
    if existing is not None and (existing.metadata_ or {}).get("task_id") == str(params.task_id):
        return StepResult(
            outcome="opened", detail="lawsuit opened", refs={"lawsuit_id": str(existing.id)}
        )
    if existing is not None and existing.status != PREPARING:
        raise PermanentBusinessError(
            f"Case {case.case_number} already has a lawsuit ({existing.status})"
        )
    decided = await approved_in_plan(session, params.plan_id, SUIT_APPROVAL_RULE)
    if decided is None:
        raise PermanentBusinessError(
            "open_lawsuit needs an approved suit-readiness review in this plan"
        )
    approval, task = decided
    refs = task.result_refs or {}
    choices = refs.get("choices") or await check_suit_choices(session, None, task, None)
    context = (
        await session.get(AgentTask, UUID(refs["context_task_id"]))
        if refs.get("context_task_id")
        else None
    )
    court_key = (context.result_refs or {}).get("court") if context else None
    rules = await load_rule_set(session)
    directory = await _rule(rules, COURTS_RULE)
    court = (directory.parameters.get("courts") or {}).get(court_key or "")
    if not court:
        raise PermanentBusinessError("The suit-readiness check named no court from the directory")
    claim_rule = await _rule(rules, CLAIM_RULE)
    service_rule = await _rule(rules, SERVICE_RULE)
    if claim_rule.parameters.get("principal") != "current_balance":
        raise ConfigurationError(f"{claim_rule.ref}: only principal current_balance is supported")
    if account.current_balance is None or account.current_balance <= 0:
        raise PermanentBusinessError("The account has no balance to sue for")
    _, settings = await client_settings(session, client)
    values: dict[str, Any] = {
        "court_name": court["name"],
        "court_identifier": court_key,
        "jurisdiction": _address(consumer).get("state") or "",
        "status": PREPARING,
        "plaintiff_snapshot": settings.get("plaintiff_caption_name") or account.creditor_name,
        "defendant_snapshot": consumer.legal_name,
        "assigned_attorney_id": approval.reviewer_user_id,
        "metadata_": {
            "task_id": str(params.task_id),
            "approval_id": str(approval.id),
            "claim": {"principal": str(account.current_balance), **choices},
            "service": {
                "method": service_rule.parameters["first_method"],
                "reissue_method": service_rule.parameters.get("reissue_method") or "",
                "ordinary_mail_waiver": bool(service_rule.parameters.get("ordinary_mail_waiver")),
            },
            "venue": {"county": court.get("county"), "rule": directory.ref},
            "rules": [claim_rule.ref, service_rule.ref, directory.ref],
        },
    }
    if existing is not None:  # still preparing: prepared again from the newer decision
        await session.execute(update(Lawsuit).where(Lawsuit.id == existing.id).values(**values))
        lawsuit_id = existing.id
    else:
        lawsuit = Lawsuit(case_id=case.id, **values)
        session.add(lawsuit)
        await session.flush()
        lawsuit_id = lawsuit.id
    session.add(
        _event(
            case.id,
            "lawsuit.opened",
            {"lawsuit_id": str(lawsuit_id), "court": court_key, "approval_id": str(approval.id)},
            correlation=params.task_id,
        )
    )
    await session.commit()
    return StepResult(
        outcome="opened", detail=f"lawsuit in {court_key}", refs={"lawsuit_id": str(lawsuit_id)}
    )


# ---------------------------------------------------------------- filings and court events


async def record_filing(
    session: AsyncSession,
    params: StepInput,
    documents: list[Document],
    *,
    outcome: str,
    envelope: str,
) -> Lawsuit:
    """One e-filing envelope: a court_activities row per document; the lawsuit's status by
    what was filed. Called inside the integration's transaction."""
    lawsuit = await current_lawsuit(session, params.case_id)
    if lawsuit is None:
        raise PermanentBusinessError("Nothing can be filed before the lawsuit is opened")
    now = await session.scalar(select(func.now()))
    for document in documents:
        session.add(
            CourtActivity(
                lawsuit_id=lawsuit.id,
                activity_type="filing",
                description=document.title,
                status="submitted" if outcome == "filed" else "rejected",
                event_at=now,
                document_id=document.id,
                external_reference=envelope,
                verification_status="verified",  # our own filing
                metadata_={"template": document.document_type, "task_id": str(params.task_id)},
                actor_type="system",
            )
        )
    if outcome == "filed":
        for document in documents:
            status = STATUS_AFTER_FILING.get(document.document_type)
            if status and status_advances(lawsuit.status, status):
                lawsuit.status = status
                await session.execute(
                    update(Lawsuit).where(Lawsuit.id == lawsuit.id).values(status=status)
                )
    return lawsuit


async def record_court_event(
    session: AsyncSession,
    case_id: UUID,
    event: CaseEvent,
    *,
    verified: bool,
    details: Mapping[str, Any],
    actor_type: str,
    actor_id: UUID | None,
    source_reference: str | None,
) -> None:
    """A court event: a court_activities row; a verified one also moves the lawsuit (D40)."""
    lawsuit = await current_lawsuit(session, case_id)
    if lawsuit is None:
        raise PermanentBusinessError(f"{event.event_type}: the case has no lawsuit")
    session.add(
        CourtActivity(
            lawsuit_id=lawsuit.id,
            activity_type=event.event_type,
            description=(event.payload or {}).get("title"),
            status="reported",
            event_at=event.occurred_at,
            external_reference=source_reference,
            verification_status="verified" if verified else "unverified",
            metadata_={"case_event_id": str(event.id), "details": dict(details)},
            actor_type=actor_type,
            actor_id=actor_id,
        )
    )
    if not verified:
        return  # recorded; moves nothing until verified
    values: dict[str, Any] = {}
    metadata = dict(lawsuit.metadata_ or {})
    if event.event_type == "complaint_filed":
        number = details.get("court_case_number")
        if number and not lawsuit.court_case_number:
            values["court_case_number"] = number
        if lawsuit.filed_at is None:
            values["filed_at"] = event.occurred_at
        if details.get("judge") and not metadata.get("judge"):
            metadata["judge"] = details.get("judge")
    if event.event_type == "service_perfected" and "served" not in metadata:
        metadata["served"] = {"method": details.get("method"), "on": event.occurred_at.isoformat()}
    status = STATUS_AFTER_EVENT.get(event.event_type)
    if status and status_advances(lawsuit.status, status):
        values["status"] = status
    await session.execute(
        update(Lawsuit).where(Lawsuit.id == lawsuit.id).values(**values, metadata_=metadata)
    )


# ---------------------------------------------------------------- default judgment


async def default_notice(session: AsyncSession, params: StepInput) -> StepResult:
    rule = await _rule(await load_rule_set(session), NOTICE_IF_APPEARED_RULE)
    lawsuit = await current_lawsuit(session, params.case_id)
    if lawsuit is None:
        raise PermanentBusinessError("No lawsuit to ask a default judgment in")
    contact = await session.scalar(  # verified or not: a report only makes it safer (D40)
        select(CaseEvent.id).where(
            CaseEvent.case_id == params.case_id,
            CaseEvent.event_type == rule.parameters["contact_event"],
            CaseEvent.occurred_at >= lawsuit.created_at,
        )
    )
    if contact is not None:
        days = rule.parameters.get("notice_days")
        return StepResult(
            outcome="contact",
            detail=f"defendant contact reported: {days} days' notice may be needed ({rule.ref})",
            refs={"rule": rule.ref, "event_id": str(contact)},
        )
    return StepResult(outcome="none", detail=f"no defendant contact ({rule.ref})")


async def default_judgment_amounts(
    session: AsyncSession, params: StepInput, documents: list[Document]
) -> StepResult:
    claims: dict[str, dict[str, Any]] = {}
    for document in documents:
        generated = await session.scalar(
            select(CaseEvent).where(
                CaseEvent.case_id == document.case_id,
                CaseEvent.event_type == "document.generated",
                CaseEvent.payload["document_id"].astext == str(document.id),
            )
        )
        claim = ((generated.payload or {}) if generated else {}).get("claim")
        if not isinstance(claim, dict):
            raise PermanentBusinessError(f"{document.document_type}: its claim was not recorded")
        claims[document.document_type] = claim
    problems = amount_problems(claims)
    if problems:
        return StepResult(outcome="mismatch", detail="; ".join(problems))
    return StepResult(
        outcome="match", detail=f"{', '.join(sorted(claims))} state the same principal and interest"
    )


async def record_judgment(session: AsyncSession, params: StepInput) -> StepResult:
    lawsuit = await current_lawsuit(session, params.case_id)
    if lawsuit is None:
        raise PermanentBusinessError("No lawsuit to record a judgment on")
    entered = await session.scalar(
        select(CaseEvent)
        .where(
            CaseEvent.case_id == params.case_id,
            CaseEvent.event_type == "judgment_entered",
            CaseEvent.payload["verified"].astext == "true",
        )
        .order_by(CaseEvent.occurred_at.desc(), CaseEvent.recorded_at.desc())
        .limit(1)
    )
    if entered is None:
        raise PermanentBusinessError("No verified judgment_entered event")
    existing = await session.scalar(
        select(Judgment).where(
            Judgment.lawsuit_id == lawsuit.id,
            Judgment.metadata_["event_id"].astext == str(entered.id),
        )
    )
    if existing is not None:
        return StepResult(
            outcome="recorded", detail="judgment recorded", refs={"judgment_id": str(existing.id)}
        )
    from app.documents.case_data import case_timezone

    details = (entered.payload or {}).get("details") or {}
    amount = decimal_amount(details.get("amount"), "judgment amount")
    entry = await session.scalar(
        select(Document.id)
        .where(
            Document.case_id == params.case_id,
            Document.document_type == "C06",
            Document.status == "final",
        )
        .order_by(Document.created_at.desc())
        .limit(1)
    )
    zone = await case_timezone(session, params.case_id)
    judgment = Judgment(
        lawsuit_id=lawsuit.id,
        judgment_date=_today(entered.occurred_at, zone),
        amount=amount,
        remaining_balance=amount,
        interest_rate=judgment_interest(details.get("interest_rate")),
        status="active",
        evidence_document_id=entry,
        metadata_={
            "event_id": str(entered.id),
            "court_costs": details.get("court_costs") or "",
            "interest_rate_as_reported": details.get("interest_rate") or "",
        },
    )
    session.add(judgment)
    await session.flush()
    session.add(
        _event(
            params.case_id,
            "judgment.recorded",
            {
                "judgment_id": str(judgment.id),
                "lawsuit_id": str(lawsuit.id),
                "event_id": str(entered.id),
            },
            correlation=params.task_id,
        )
    )
    await session.commit()
    return StepResult(
        outcome="recorded", detail="judgment recorded", refs={"judgment_id": str(judgment.id)}
    )
