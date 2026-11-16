"""Intake parsing, checks and decisions on the real NPF file - no database, no LLM."""

from __future__ import annotations

import json
import re
from datetime import date

import pytest

from app.agents.notes_extraction.contracts import (
    ExtractionOutput,
    FactError,
    NotesFacts,
    to_notes_facts,
)
from app.intake.checks import check_placement
from app.intake.decision import decide
from app.intake.ygc import Placement, parse_name, parse_ygc
from app.intake.zip_states import states_for_zip
from tests.support.fake_extractor import extract
from tests.support.intake_expectations import PLACEMENT_FILE, load_expectations, score
from tests.support.intake_fixtures import baseline_rules, npf_layout

LAYOUT = npf_layout()
PARSED = parse_ygc(PLACEMENT_FILE.read_text(), LAYOUT, filename=PLACEMENT_FILE.name)
PLACEMENT_DATE = date(2026, 11, 2)


def facts_for(placement: Placement) -> NotesFacts:
    notes = [
        {"line": n.line, "date": n.date.isoformat() if n.date else None, "text": n.text}
        for n in placement.notes
    ]
    return NotesFacts.model_validate(extract(notes))


def decide_all(rules=None):  # type: ignore[no-untyped-def]
    rules = rules or baseline_rules()
    return {
        cid: decide(
            p, check_placement(p, LAYOUT), facts_for(p), rules, placement_date=PLACEMENT_DATE
        )
        for cid, p in PARSED.placements.items()
    }


# ---------------------------------------------------------------- parsing


def test_file_parses_into_placements() -> None:
    assert len(PARSED.placements) == 159
    assert PARSED.unparsed_lines == []
    assert PARSED.placement_date == PLACEMENT_DATE


def test_space_padded_case_id_is_normalised() -> None:
    placement = PARSED.placements["003480779"]
    assert placement.raw_case_ids == {"  3480779"}


def test_names_with_apostrophe_hyphen_suffix_and_truncation() -> None:
    p = PARSED.placements["003945353"].consumer
    assert p is not None
    assert (p.last_name, p.first_name, p.middle) == (
        "O'SULLIVAN-VANDERHOEVEN", "CHRISTOPHER", "JONATHA",  # truncated at 43 chars: kept as-is
    )  # fmt: skip
    assert parse_name("SMITH JR/JOHN A") == ("SMITH", "JOHN", "A", "JR")
    assert parse_name("DE LA CRUZ/MARIA III") == ("DE LA CRUZ", "MARIA", "", "III")


def test_ssns_never_reach_stored_json() -> None:
    ssn = re.compile(r"\d{3}-\d{2}-\d{4}")
    dumped = json.dumps([line.parsed for line in PARSED.lines])
    assert not ssn.search(dumped)
    assert '"ssn_present": true' in dumped


def test_zip_prefix_validation() -> None:
    assert "NY" in states_for_zip("10456")
    assert "OH" in states_for_zip("44154")  # not a real ZIP, but a real Ohio prefix
    assert states_for_zip("") == frozenset()


# ---------------------------------------------------------------- the 22 test cases


def test_all_22_expected_outcomes() -> None:
    decisions = decide_all()
    results = {cid: (d.outcome, d.reason_codes) for cid, d in decisions.items()}
    assert score(results) == []


def test_no_false_alarms_on_the_other_137_placements() -> None:
    test_ids = {e.case_id for e in load_expectations()}
    others = {cid: d for cid, d in decide_all().items() if cid not in test_ids}
    assert len(others) == 137
    assert {cid: d.reason_codes for cid, d in others.items() if d.outcome != "ACCEPT"} == {}


# ---------------------------------------------------------------- rules drive the outcome


def test_rule_parameters_change_the_outcome() -> None:
    p = PARSED.placements["002087480"]  # balance 187.44
    lowered = baseline_rules({"intake.suit_minimum": {"min_balance": "100.00"}})
    decision = decide(
        p, check_placement(p, LAYOUT), facts_for(p), lowered, placement_date=PLACEMENT_DATE
    )
    assert decision.outcome == "ACCEPT"
    ny_sol = baseline_rules({"intake.sol.NY": {"years": 6}})
    p = PARSED.placements["004273887"]  # time-barred under 3 years
    decision = decide(
        p, check_placement(p, LAYOUT), facts_for(p), ny_sol, placement_date=PLACEMENT_DATE
    )
    assert "time_barred" not in decision.reason_codes


def test_decisions_record_the_rule_version() -> None:
    decision = decide_all()["000263641"]
    finding = next(f for f in decision.findings if f.code == "bankruptcy_automatic_stay")
    assert finding.source == "rule:intake.bankruptcy@v1"
    assert finding.lines  # cites the note line(s)


def test_failed_extraction_never_accepts() -> None:
    p = PARSED.placements["004550699"]  # a clean ACCEPT case
    decision = decide(
        p, check_placement(p, LAYOUT), None, baseline_rules(), placement_date=PLACEMENT_DATE,
        extraction_error="model_refusal",
    )  # fmt: skip
    assert decision.outcome == "FLAG"
    assert decision.reason_codes == ["extraction_failed"]


@pytest.mark.parametrize(
    ("case_id", "hold"),
    [
        ("003848386", "cease_and_desist"),
        ("004228115", "active_duty"),
        ("001697483", "represented_by_attorney"),
        ("003375429", "deceased"),
        ("000508218", "dispute"),
        ("002714842", "media_missing"),
    ],
)
def test_holds_come_from_rules_as_lifecycle_hold_types(case_id: str, hold: str) -> None:
    decision = decide_all()[case_id]
    assert [f.hold for f in decision.holds] == [hold]


# ---------------------------------------------------------------- flat model output -> facts


def fact(kind: str, lines: list[int], **values: str | None) -> dict[str, object]:
    base = {
        "on": None,
        "end_date": None,
        "amount": None,
        "state": None,
        "status": None,
        "text": None,
    }
    return {"kind": kind, "note_lines": lines, **base, **values}


def test_flat_facts_convert_and_latest_note_wins() -> None:
    output = ExtractionOutput.model_validate(
        {
            "facts": [
                fact("media", [10], status="not_received"),
                fact("media", [12], status="on_file"),  # later note supersedes
                fact("charge_off", [3], on="2023-08-04", amount="$1,566.17"),
                fact("dispute", [5], on="2026-06-02", status="verified"),
            ]
        }
    )
    facts = to_notes_facts(output)
    assert facts.media is not None and facts.media.status == "on_file"
    assert facts.charge_off is not None and facts.charge_off.amount == "1566.17"
    assert facts.disputes[0].status == "verified"


@pytest.mark.parametrize(
    "bad",
    [
        fact("charge_off", [3], on="2023-08-04"),  # missing amount
        fact("last_payment", [4], on="04/08/2023", amount="10.00"),  # wrong date format
        fact("dispute", [5], on="2026-06-02", status="maybe"),  # invalid status
        fact("new_address", [6]),  # missing address
    ],
)
def test_invalid_facts_are_rejected(bad: dict[str, object]) -> None:
    with pytest.raises(FactError):
        to_notes_facts(ExtractionOutput.model_validate({"facts": [bad]}))
