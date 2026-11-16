"""Intake decision: data checks + extracted facts + firm rules -> one outcome. Deterministic.

The LLM never decides here. It only supplied `NotesFacts`; every outcome below comes from a
policy rule (`rule:<key>@v<n>`) or a data check (`check:<name>`), recorded with the decision.

Outcome precedence: REJECT > ROUTE > HOLD > FLAG > ACCEPT.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from app.agents.notes_extraction.contracts import NotesFacts
from app.intake.checks import Finding
from app.intake.ygc import Placement
from app.rules.repository import Rule, RuleSet

PRECEDENCE = ["REJECT", "ROUTE", "HOLD", "FLAG", "ACCEPT"]
TOLERANCE = Decimal("0.01")


@dataclass(frozen=True)
class Decision:
    outcome: str
    findings: tuple[Finding, ...]
    notes: tuple[str, ...] = field(default=())  # informational, never change the outcome

    @property
    def reason_codes(self) -> list[str]:
        return [f.code for f in self.findings]

    @property
    def holds(self) -> list[Finding]:
        """Findings that open a case hold (the hold type is a lifecycle hold type)."""
        return [f for f in self.findings if f.hold]


def _rule_finding(rule: Rule, detail: str, lines: list[int] | tuple[int, ...] = ()) -> Finding:
    return Finding(
        code=rule.reason,
        outcome=rule.outcome,
        detail=detail,
        source=f"rule:{rule.ref}",
        lines=tuple(lines),
        hold=rule.hold,
    )


def _add_years(start: date, years: int) -> date:
    try:
        return start.replace(year=start.year + years)
    except ValueError:  # 29 Feb -> 28 Feb
        return start.replace(year=start.year + years, day=28)


def _normalize_address(value: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", value.upper())


def decide(
    placement: Placement,
    data_findings: list[Finding],
    facts: NotesFacts | None,
    rules: RuleSet,
    *,
    placement_date: date,
    extraction_error: str | None = None,
) -> Decision:
    findings = list(data_findings)
    info: list[str] = []
    account, consumer = placement.account, placement.consumer
    state = consumer.state if consumer else None

    # ---------------------------------------------------- eligibility (structured data only)
    if (rule := rules.get("intake.footprint")) and state in rule.parameters.get(
        "excluded_states", []
    ):
        findings.append(_rule_finding(rule, f"Consumer is in {state}.", [consumer.line]))  # type: ignore[union-attr]

    if (rule := rules.get("intake.suit_minimum")) and account and account.debt_amount is not None:
        minimum = Decimal(str(rule.parameters["min_balance"]))
        if account.debt_amount < minimum:
            findings.append(
                _rule_finding(
                    rule, f"Balance {account.debt_amount} is below {minimum}.", [account.line]
                )
            )

    if facts is None:
        findings.append(
            Finding(
                "extraction_failed",
                "FLAG",
                f"Notes could not be analysed ({extraction_error or 'unknown error'}); "
                "legal-status checks were NOT performed - review the notes manually.",
                "check:extraction_failed",
            )
        )
        return _finish(findings, info)

    # ---------------------------------------------------- legal status of the consumer
    status_rules = [
        ("intake.bankruptcy", facts.bankruptcy, "Bankruptcy filing noted"),
        ("intake.deceased", facts.deceased, "Consumer reported deceased"),
        ("intake.scra_active_duty", facts.active_military_duty, "Active military duty (SCRA)"),
        ("intake.cease_communication", facts.cease_communication, "Written cease-communication"),
        ("intake.represented_by_counsel", facts.represented_by_counsel, "Represented by counsel"),
    ]
    for key, fact, label in status_rules:
        if fact is not None and (rule := rules.get(key)):
            findings.append(_rule_finding(rule, f"{label}.", fact.note_lines))

    open_disputes = [d for d in facts.disputes if d.status == "open"]
    if open_disputes and (rule := rules.get("intake.dispute_unverified")):
        lines = [n for d in open_disputes for n in d.note_lines]
        findings.append(_rule_finding(rule, "Open dispute, not yet verified.", lines))

    if (
        facts.media is not None
        and facts.media.status == "not_received"
        and (rule := rules.get("intake.media_required"))
    ):
        findings.append(
            _rule_finding(rule, "Account media not yet received.", facts.media.note_lines)
        )

    # ---------------------------------------------------- statute of limitations
    findings.extend(_sol_findings(facts, rules, state, placement_date, info))

    # ---------------------------------------------------- data consistency (facts vs file)
    if facts.last_payment and facts.last_payment.paid_on > placement_date:
        findings.append(
            Finding(
                "last_payment_after_placement",
                "FLAG",
                f"Last payment date {facts.last_payment.paid_on} is after the placement date "
                f"{placement_date}.",
                "check:last_payment_after_placement",
                tuple(facts.last_payment.note_lines),
            )
        )

    if account and account.debt_amount is not None and facts.charge_off is not None:
        interest = facts.post_charge_off_interest.decimal if facts.post_charge_off_interest else 0
        paid = sum((p.decimal for p in facts.payments_after_charge_off), Decimal(0))
        expected = facts.charge_off.decimal + interest - paid
        if abs(account.debt_amount - expected) > TOLERANCE:
            findings.append(
                Finding(
                    "balance_not_reconciled",
                    "FLAG",
                    f"Placed balance {account.debt_amount} vs charge-off {facts.charge_off.decimal}"
                    f" + interest {interest} - payments {paid} = {expected} "
                    f"(difference {account.debt_amount - expected}).",
                    "check:balance_not_reconciled",
                    (account.line, *facts.charge_off.note_lines),
                )
            )

    if consumer and facts.returned_mail and facts.new_addresses:
        current = _normalize_address(consumer.address)
        different = [a for a in facts.new_addresses if _normalize_address(a.address) != current]
        if different:
            lines = [n for f in (*facts.returned_mail, *different) for n in f.note_lines]
            findings.append(
                Finding(
                    "address_mismatch",
                    "FLAG",
                    f"Mail returned and notes report a different address ({different[-1].address}) "
                    "than the address of record.",
                    "check:address_mismatch",
                    tuple(lines),
                )
            )
    return _finish(findings, info)


def _sol_findings(
    facts: NotesFacts, rules: RuleSet, state: str | None, placement_date: date, info: list[str]
) -> list[Finding]:
    rule = rules.sol_rule(state)
    if rule is not None:
        params = rule.parameters
        candidates = {
            "first_delinquency_date": facts.first_delinquency_date.value
            if facts.first_delinquency_date
            else None,
            "last_payment_date": facts.last_payment.paid_on if facts.last_payment else None,
        }
        starts = [candidates[name] for name in params["starts_from"] if candidates.get(name)]
        if not starts:
            return [
                Finding(
                    "sol_not_evaluable",
                    "FLAG",
                    f"{state} limitations rule needs {params['starts_from']} but the notes "
                    "give none of these dates.",
                    f"rule:{rule.ref}",
                )
            ]
        start = max(starts) if params.get("combine", "latest") == "latest" else min(starts)
        end = _add_years(start, int(params["years"]))
        lines = [
            n
            for fact in (facts.first_delinquency_date, facts.last_payment)
            if fact
            for n in fact.note_lines
        ]
        if placement_date >= end:
            return [
                _rule_finding(
                    rule,
                    f"{state} limitations period ({params['years']} years from {start}) ended "
                    f"{end}, before placement on {placement_date}.",
                    lines,
                )
            ]
        info.append(f"{state} limitations period runs to {end} ({rule.ref}).")
        return []

    calc = facts.client_sol_calculation
    fallback = rules.get("intake.sol.client_calc_fallback")
    if calc is not None and fallback is not None:
        if placement_date > calc.end:
            return [
                _rule_finding(
                    fallback,
                    f"Client's SOL calculation ({calc.state}) ended {calc.end}, before placement "
                    f"on {placement_date}.",
                    calc.note_lines,
                )
            ]
        info.append(f"No firm SOL rule for {state}; client's calculation runs to {calc.end}.")
    else:
        info.append(f"No firm SOL rule for {state} and no client calculation - not evaluated.")
    return []


def _finish(findings: list[Finding], info: list[str]) -> Decision:
    outcomes = {f.outcome for f in findings}
    outcome = next((o for o in PRECEDENCE if o in outcomes), "ACCEPT")
    return Decision(outcome=outcome, findings=tuple(findings), notes=tuple(info))
