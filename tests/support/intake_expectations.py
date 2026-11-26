"""The 22 NPF intake test cases (docs/case file/NPF_test_cases.csv) as checkable expectations.

The CSV is the source of truth for the OUTCOME; this file adds the reason code each case must
produce. `load_expectations()` fails loudly if the two ever disagree.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass

from app.core.config import PROJECT_ROOT

CASE_DIR = PROJECT_ROOT / "docs" / "case file"
PLACEMENT_FILE = CASE_DIR / "NPF_PLACEMENT_20261102.ygc"
TEST_CASES_CSV = CASE_DIR / "NPF_test_cases (1).csv"

REASON_FOR_CASE = {
    "004273887": "time_barred",
    "000263641": "bankruptcy_automatic_stay",
    "003375429": "deceased_route_probate",
    "004228115": "scra_active_duty",
    "003848386": "cease_communication",
    "000508218": "dispute_unverified",
    "004550699": None,
    "001697483": "represented_by_counsel",
    "003870460": "identity_data_missing",
    "004081987": "address_mismatch",
    "002714842": "media_not_received",
    "002087480": "below_suit_minimum",
    "001554433": "outside_footprint",
    "003945353": "name_may_be_truncated",
    "003643250": "balance_not_reconciled",
    "000505617": "po_box_only",
    "002561840": "zip_state_mismatch",
    "000640639": "last_payment_after_placement",
    "003480779": None,
    "004589922": "unknown_product_code",
    "001919532": "missing_account_date",
    "000160998": "duplicate_placement",
}


# Where the project owner decided differently from the client's CSV (memory.md rule 9 makes the
# CSV the source of truth otherwise). case id -> (outcome, decision).
OWNER_OVERRIDES = {
    # The name fills all 43 characters of the name field and is probably cut off: FLAG it at
    # intake so it never reaches a notice or a lawsuit (docs/case_data_decisions.md D12).
    "003945353": ("FLAG", "D12, 2026-11-25"),
}


@dataclass(frozen=True)
class Expectation:
    case_id: str  # normalised (zero-padded)
    scenario: str
    outcome: str
    reason: str | None
    raw_expected: str


def load_expectations() -> list[Expectation]:
    with TEST_CASES_CSV.open(newline="") as fh:
        rows = list(csv.DictReader(fh))
    expectations = []
    for row in rows:
        case_id = row["case_id"].strip().zfill(9)
        outcome = row["expected_intake_outcome"].split()[0].upper()
        if case_id in OWNER_OVERRIDES:
            outcome = OWNER_OVERRIDES[case_id][0]
        assert case_id in REASON_FOR_CASE, f"unmapped test case {case_id}"
        expectations.append(
            Expectation(
                case_id=case_id,
                scenario=row["scenario"],
                outcome=outcome,
                reason=REASON_FOR_CASE[case_id],
                raw_expected=row["expected_intake_outcome"],
            )
        )
    assert len(expectations) == len(REASON_FOR_CASE) == 22
    return expectations


def score(results: dict[str, tuple[str, list[str]]]) -> list[str]:
    """Mismatches between actual (outcome, reason_codes) and the expectations."""
    problems = []
    for e in load_expectations():
        if e.case_id not in results:
            problems.append(f"{e.case_id}: not processed")
            continue
        outcome, reasons = results[e.case_id]
        if outcome != e.outcome:
            problems.append(
                f"{e.case_id} ({e.scenario}): expected {e.outcome}, got {outcome} {reasons}"
            )
        elif e.reason and e.reason not in reasons:
            problems.append(f"{e.case_id}: outcome ok but reason {e.reason} missing ({reasons})")
    return problems
