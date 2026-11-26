"""Deterministic data-quality checks on a parsed placement (no LLM, no legal judgement).

Each check yields a Finding with outcome FLAG: the placement can proceed, but a person must look
at the data problem. Legal/eligibility outcomes come from firm rules (decision.py), not from here.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.intake.ygc import Layout, Placement
from app.intake.zip_states import states_for_zip

_PO_BOX = re.compile(r"^\s*(P\.?\s*O\.?\s*BOX|POST\s+OFFICE\s+BOX|BOX)\b", re.IGNORECASE)


@dataclass(frozen=True)
class Finding:
    code: str
    outcome: str  # ACCEPT | FLAG | HOLD | ROUTE | REJECT
    detail: str
    source: str  # "check:<name>" or "rule:<rule_key>@v<n>"
    lines: tuple[int, ...] = field(default=())
    hold: str | None = None  # lifecycle hold type to open (rules only)


def check_placement(placement: Placement, layout: Layout) -> list[Finding]:
    findings: list[Finding] = []

    def flag(code: str, detail: str, lines: list[int]) -> None:
        findings.append(Finding(code, "FLAG", detail, f"check:{code}", tuple(lines)))

    account, consumer = placement.account, placement.consumer
    if account is None:
        flag("missing_account_record", "No 01 account record for this case id.", [])
    if consumer is None:
        flag("missing_consumer_record", "No 02 consumer record for this case id.", [])

    if len(placement.accounts) > 1:
        amounts = ", ".join(a.debt_amount_raw or "blank" for a in placement.accounts)
        flag(
            "duplicate_placement",
            f"Case id placed {len(placement.accounts)} times in this file (balances {amounts}).",
            [a.line for a in placement.accounts],
        )

    if account is not None:
        if account.account_date is None:
            detail = (
                "Account (charge-off) date is blank."
                if not account.account_date_raw
                else (f"Account date {account.account_date_raw!r} is not a valid date.")
            )
            flag("missing_account_date", detail, [account.line])
        if account.debt_amount is None:
            flag("invalid_debt_amount", "Debt amount is blank or not a number.", [account.line])
        if account.product_code not in layout.product_codes:
            flag(
                "unknown_product_code",
                f"Product code {account.product_code!r} is not in the client's mapping.",
                [account.line],
            )

    if consumer is not None:
        missing = [n for n, v in (("SSN", consumer.ssn), ("date of birth", consumer.dob)) if not v]
        if missing:
            flag("identity_data_missing", f"Missing {' and '.join(missing)}.", [consumer.line])
        if consumer.name_fills_field:  # owner decision D12 (docs/case_data_decisions.md)
            flag(
                "name_may_be_truncated",
                f"The name fills all {layout.width('02', 'name')} characters of the file's name "
                "field and may be cut off; confirm the full legal name.",
                [consumer.line],
            )
        if _PO_BOX.match(consumer.address):
            flag(
                "po_box_only",
                "Only a PO Box is on file; a physical address is needed for service.",
                [consumer.line],
            )
        zip_states = states_for_zip(consumer.zip)
        if consumer.state and zip_states and consumer.state not in zip_states:
            flag(
                "zip_state_mismatch",
                f"City/state says {consumer.state} but ZIP {consumer.zip[:5]} belongs to "
                f"{'/'.join(sorted(zip_states))}.",
                [consumer.line],
            )
    return findings
