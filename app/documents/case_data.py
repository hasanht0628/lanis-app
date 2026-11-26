"""Build a template's case data (in case.schema.json's shape) from the database. Deterministic.

One builder per template the lifecycle can generate (`BUILDERS`; the lifecycle catalog lists the
same keys). A builder never guesses: if a value the document discloses is missing, or the numbers
do not reconcile, it returns problems instead of data and the step sends the case to a person.

L01 - validation notice (Regulation F model form B-1), from:
  * the placement file (accounts / consumers): current creditor, current balance, charge-off date,
    consumer name and address;
  * the intake notes facts (the `intake.decision` case event, each fact cited to a note line):
    charge-off amount, post-charge-off interest, payments after charge-off, original creditor and
    original account digits, sale date;
  * the case's plan: did an ATTORNEY approve the pre-demand review (`letter.attorney_reviewed`);
  * firm rule `lifecycle.notice.validation_period`: the validation period end date.
Itemization date = the charge-off date (one of the dates 12 CFR 1006.34(b)(3) allows). The amounts
must reconcile: charge-off amount + interest - payments = the current balance in the file (fees
are then $0.00 by arithmetic, never assumed).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.notes_extraction.contracts import NotesFacts
from app.core.errors import ConfigurationError, NotFoundError
from app.db.models import Account, AgentTask, Approval, Case, CaseEvent, Consumer, User
from app.documents.formatting import add_business_days, long_date, money, zip_code
from app.rules.repository import load_rule_set

INTAKE_DECISION_EVENT = "intake.decision"  # app/services/intake.py DECISION_EVENT
PRE_DEMAND_APPROVAL_RULE = "lifecycle.approval.pre_demand"
DEFAULT_VALIDATION_PERIOD_RULE = "lifecycle.notice.validation_period"
PRODUCT_TYPES = {
    "credit_card": "credit card",
    "retail_card": "retail credit card",
    "personal_loan": "personal loan",
    "auto_deficiency": "auto loan deficiency",
}


@dataclass(frozen=True)
class BuildRequest:
    case_id: UUID
    plan_id: UUID | None
    params: dict[str, Any]
    firm: dict[str, Any]  # firm settings (name ...) of the template set being used
    today: date


@dataclass
class BuiltData:
    data: dict[str, Any] | None
    problems: list[str] = field(default_factory=list)
    used: dict[str, str] = field(default_factory=dict)  # what each disclosed value came from

    @property
    def ok(self) -> bool:
        return self.data is not None and not self.problems


Builder = Callable[[AsyncSession, BuildRequest], Awaitable[BuiltData]]


async def build_case_data(
    session: AsyncSession, template_key: str, request: BuildRequest
) -> BuiltData:
    builder = BUILDERS.get(template_key)
    if builder is None:
        raise ConfigurationError(f"No case-data builder for template {template_key!r}")
    return await builder(session, request)


# ---------------------------------------------------------------- shared readers


async def _case_records(session: AsyncSession, case_id: UUID) -> tuple[Case, Account, Consumer]:
    case = await session.get(Case, case_id)
    if case is None:
        raise NotFoundError(f"Case {case_id} not found")
    account = await session.get(Account, case.account_id)
    consumer = await session.get(Consumer, account.consumer_id) if account else None
    if account is None or consumer is None:
        raise NotFoundError(f"Case {case_id} has no account / consumer")
    return case, account, consumer


async def intake_facts(session: AsyncSession, case_id: UUID) -> NotesFacts | None:
    """The notes facts recorded when intake decided this case (latest decision wins)."""
    payload = await session.scalar(
        select(CaseEvent.payload)
        .where(CaseEvent.case_id == case_id, CaseEvent.event_type == INTAKE_DECISION_EVENT)
        .order_by(CaseEvent.occurred_at.desc())
        .limit(1)
    )
    facts = (payload or {}).get("facts")
    return NotesFacts.model_validate(facts) if facts else None


async def attorney_approved(session: AsyncSession, plan_id: UUID | None, rule_key: str) -> bool:
    """Did an ATTORNEY approve the `rule_key` approval step in this plan?"""
    if plan_id is None:
        return False
    roles = await session.scalars(
        select(User.roles)
        .join(Approval, Approval.reviewer_user_id == User.id)
        .join(AgentTask, AgentTask.id == Approval.target_id)
        .where(
            AgentTask.plan_id == plan_id,
            AgentTask.result_refs["approval_rule"].astext == rule_key,
            Approval.status == "approved",
        )
    )
    return any("attorney" in (r or []) for r in roles)


def _mailing_address(consumer: Consumer) -> dict[str, str] | None:
    addresses = (consumer.contact_data or {}).get("addresses") or []
    first = addresses[0] if addresses and isinstance(addresses[0], dict) else None
    if not first or not all(first.get(k) for k in ("line1", "city", "state", "zip")):
        return None
    return {
        "address_1": str(first["line1"]).strip(),
        "address_2": str(first.get("line2") or "").strip(),
        "city_state_zip": (
            f"{str(first['city']).strip()}, {first['state']} {zip_code(str(first['zip']))}"
        ),
    }


# ---------------------------------------------------------------- L01 validation notice


async def _validation_notice(session: AsyncSession, request: BuildRequest) -> BuiltData:
    case, account, consumer = await _case_records(session, request.case_id)
    facts = await intake_facts(session, case.id)
    problems: list[str] = []

    address = _mailing_address(consumer)
    if address is None:
        problems.append("no complete mailing address on file")
    if not consumer.legal_name:
        problems.append("no consumer name on file")
    current_creditor = (account.creditor_name or "").strip()
    if not current_creditor:
        problems.append("no current creditor in the placement file")
    if account.current_balance is None or account.current_balance <= 0:
        problems.append("no positive current balance in the placement file")

    if facts is None:
        problems.append("no intake notes facts for this case")
        return BuiltData(data=None, problems=problems)

    # Itemization: the charge-off date, cross-checked between the file and the notes.
    charge_off = facts.charge_off
    if charge_off is None:
        problems.append("the notes do not state the charge-off date and amount")
    elif account.charge_off_date and account.charge_off_date != charge_off.charged_off_on:
        problems.append("charge-off date differs between the placement file and the notes")
    if facts.post_charge_off_interest is None:
        problems.append("the notes do not state the post-charge-off interest claimed")

    original = facts.original_creditor
    if original is None:
        problems.append("the notes do not name the original creditor")
    elif not original.account_ending or len(original.account_ending) < 4:
        problems.append("the notes do not give the original account's last 4 digits")

    if problems:
        return BuiltData(data=None, problems=problems)
    assert charge_off is not None and original is not None and original.account_ending
    assert facts.post_charge_off_interest is not None and account.current_balance is not None

    amount = charge_off.decimal
    interest = facts.post_charge_off_interest.decimal
    payments = sum((p.decimal for p in facts.payments_after_charge_off), Decimal("0"))
    current = Decimal(account.current_balance)
    if amount + interest - payments != current:
        problems.append(
            "the balance does not reconcile: charge-off amount + interest - payments after "
            "charge-off is not the current balance in the placement file"
        )
    if facts.current_balance is not None and facts.current_balance.decimal != current:
        problems.append("the current balance differs between the placement file and the notes")

    end_date, rule_ref = await _validation_end_date(session, request)
    attorney_reviewed = await attorney_approved(session, request.plan_id, PRE_DEMAND_APPROVAL_RULE)
    if problems:
        return BuiltData(data=None, problems=problems)

    debt_buyer = original.name.casefold() != current_creditor.casefold()
    sold_before_itemization = facts.sale is not None and (
        facts.sale.sold_on <= charge_off.charged_off_on
    )
    creditor_at_itemization = (
        current_creditor if (not debt_buyer or sold_before_itemization) else original.name
    )
    last4 = original.account_ending[-4:]
    name = consumer.legal_name
    assert address is not None
    used = {
        "itemization": f"charge-off (notes lines {charge_off.note_lines})",
        "original_creditor": f"notes lines {original.note_lines}",
        "current_balance": "placement file",
        "validation_end_date": rule_ref,
        "attorney_reviewed": f"{PRE_DEMAND_APPROVAL_RULE} approved by an attorney: "
        f"{attorney_reviewed}",
    }
    data: dict[str, Any] = {
        "consumer": {"name": name, **address},
        "recipient": {
            "name": name,
            "firm": "",
            **address,
            "is_attorney": False,
            "is_third_party": False,
        },
        "account": {
            "number_masked": f"xxxx-{last4}",
            "last4": last4,
            "previous_number": "",
            "previous_last4": "",
            "type": PRODUCT_TYPES.get(account.product_code or "", "account"),
            "ownership": "debt_buyer" if debt_buyer else "original",
            "is_judgment": False,
            "creditor_current": current_creditor,
            "creditor_at_itemization": creditor_at_itemization,
            "creditor_original": original.name,
            "original_creditor_address": "",
            "invoices": [],
        },
        "itemization": {
            "date": long_date(charge_off.charged_off_on),
            "amount": money(amount),
            "interest": money(interest),
            "fees": money(Decimal("0")),
            "payments": money(payments),
        },
        "balance": {"current": money(current)},
        "validation": {"end_date": long_date(end_date)},
        "letter": {
            "date": long_date(request.today),
            "reference": case.case_number,
            "attorney_reviewed": attorney_reviewed,
            "signer": str(request.firm.get("name", "")),
            "signer_title": "",
            "mini_miranda_full": False,
        },
        "case": {"number": ""},
        "court": {"name": ""},
        "defendants": [],
        "party_represented": "",
        "served_document": "",
    }
    return BuiltData(data=data, used=used)


async def validation_end_date(
    session: AsyncSession, notice_date: date, rule_key: str = DEFAULT_VALIDATION_PERIOD_RULE
) -> tuple[date, str]:
    """notice date + print lead (business days) = mailing; + assumed receipt (business days);
    + days after receipt (calendar days). All three numbers come from the firm rule."""
    rule = (await load_rule_set(session)).get(rule_key)
    if rule is None:
        raise ConfigurationError(f"No rule {rule_key!r} in force - run `make load-rules`")
    return validation_period_end(notice_date, rule.parameters), rule.ref


def validation_period_end(notice_date: date, parameters: dict[str, Any]) -> date:
    mailed = add_business_days(notice_date, int(parameters["print_lead_business_days"]))
    received = add_business_days(mailed, int(parameters["assumed_receipt_business_days"]))
    return received + timedelta(days=int(parameters["days_after_receipt"]))


async def _validation_end_date(session: AsyncSession, request: BuildRequest) -> tuple[date, str]:
    rule_key = str(request.params.get("validation_period_rule", DEFAULT_VALIDATION_PERIOD_RULE))
    return await validation_end_date(session, request.today, rule_key)


BUILDERS: dict[str, Builder] = {"L01": _validation_notice}
