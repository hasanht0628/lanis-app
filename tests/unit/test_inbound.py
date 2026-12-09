# ruff: noqa: E501 - test tables
"""Inbound documents at unit level (docs/inbound_documents.md): the citation check, matching
rules, proposal building, the protective-hold mapping, verify / correct, and timing."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
import yaml

from app.core.errors import PermissionDeniedError
from app.inbound.contracts import InboundExtraction
from app.inbound.extraction import CheckedExtraction, check_extraction, text_pages
from app.inbound.matching import (
    CaseKey,
    MatchResult,
    address_key,
    match_case,
    reference_keys,
    same_name,
)
from app.inbound.proposal import build_proposal
from app.inbound.types import DOCUMENT_TYPES, events_for
from app.lifecycle.definition import WorkflowSpec
from app.lifecycle.repository import DEFINITIONS_DIR
from app.rules.repository import Rule, RuleSet, read_rule_files
from app.services.inbound import _final_events, _require_event_roles, wait_due
from tests.support.intake_fixtures import RULES_DIR

SPECS = {r["rule_key"]: r for r in read_rule_files(RULES_DIR)}
RULES = RuleSet({k: Rule(k, 1, s["description"], s["parameters"]) for k, s in SPECS.items()})
PROTECTIVE = SPECS["inbound.protective"]["parameters"]
MATCHING = SPECS["inbound.matching"]["parameters"]
PLAYBOOK = WorkflowSpec.model_validate(
    yaml.safe_load((DEFINITIONS_DIR / "collections_lifecycle.yaml").read_text())
)
PAGE = (
    "Jordan Testcase\n102 Example Street\nColumbus, OH 43004\nNovember 14, 2026\n"
    "Re: Account ending in 0002 / Your reference SYN-00002\n"
    "I am writing to dispute this debt. Please send verification.\n"
    "Please do not call me anymore."
)


def cite(quote: str, page: int = 1) -> dict[str, Any]:
    return {"page": page, "quote": quote}


def output(**changes: Any) -> InboundExtraction:
    base: dict[str, Any] = {
        "document_type": "dispute_or_validation_request",
        "type_citation": cite("I am writing to dispute this debt."),
        "confidence": "high",
        "protective_signals": [],
        "identifiers": [
            {"kind": "our_reference", "value": "SYN-00002", "citation": cite("SYN-00002")},
            {"kind": "account_number", "value": "0002", "citation": cite("ending in 0002")},
            {"kind": "name", "value": "Jordan Testcase", "citation": cite("Jordan Testcase")},
        ],
        "fields": [
            {"name": "disputes", "value": ["whole_debt"], "citation": cite("dispute this debt")}
        ],
    }
    return InboundExtraction.model_validate({**base, **changes})


# ---------------------------------------------------------------- the citation check


def test_every_value_needs_a_quote_that_is_on_its_page() -> None:
    checked = check_extraction(output(), [PAGE])
    assert checked.document_type == "dispute_or_validation_request" and not checked.problems
    assert checked.fields == {"disputes": ["whole_debt"]}
    assert {i["kind"] for i in checked.identifiers} == {"our_reference", "account_number", "name"}
    invented = output(fields=[{"name": "disputes", "value": ["amount"],
                               "citation": cite("the amount is wrong")}])  # fmt: skip
    assert check_extraction(invented, [PAGE]).missing["disputes"] == "citation not found"
    wrong_page = output(type_citation=cite("I am writing to dispute this debt.", page=2))
    checked = check_extraction(wrong_page, [PAGE])
    assert checked.document_type == "other_or_unreadable" and checked.confidence == "low"


def test_values_must_be_from_the_fixed_lists() -> None:
    bad = output(
        document_type="court_answer",
        type_citation=cite("dispute this debt"),
        fields=[{"name": "answer_type", "value": "maybe", "citation": cite("dispute this debt")}],
    )
    assert check_extraction(bad, [PAGE]).missing["answer_type"].startswith("must be one of")
    not_its_field = output(fields=[{"name": "amount", "value": "5", "citation": cite("debt")}])
    assert (
        "field amount is not one of the type's fields"
        in check_extraction(not_its_field, [PAGE]).problems
    )


def test_low_confidence_needs_a_reason() -> None:
    checked = check_extraction(output(confidence="low"), [PAGE])
    assert checked.unsure_reason == "the agent gave no reason"


def test_a_blank_page_is_left_out_and_the_rest_keeps_its_page_number() -> None:
    pages = [PAGE, "", "x" * 19, PAGE]
    assert [i for i, _ in text_pages(pages)] == [1, 4]
    assert text_pages(["", "short"]) == []
    from app.agents.inbound_document.agent import build_document_prompt

    prompt = build_document_prompt(pages)
    assert '"page": 1' in prompt and '"page": 4' in prompt
    assert '"page": 2' not in prompt and '"page": 3' not in prompt


def test_the_last_attempt_keeps_a_bad_citation_for_the_checker() -> None:
    from pydantic_ai import ModelRetry

    from app.agents.inbound_document.agent import quotes_must_be_on_their_pages

    bad = output(fields=[{"name": "disputes", "value": ["amount"],
                          "citation": cite("not on the page")}])  # fmt: skip
    ctx = SimpleNamespace(deps=SimpleNamespace(pages=(PAGE,)), last_attempt=False)
    with pytest.raises(ModelRetry):
        quotes_must_be_on_their_pages(ctx, bad)  # type: ignore[arg-type]
    ctx.last_attempt = True
    assert quotes_must_be_on_their_pages(ctx, bad) is bad  # type: ignore[arg-type]


# ---------------------------------------------------------------- matching (D78)

JORDAN = CaseKey(uuid4(), "SYN-00002", "active", ("2026 CVF 000123",), ("SYN-NORTHWIND-0002",),
                 "Jordan Testcase", ("102 Example Street, Columbus, OH 43004",))  # fmt: skip
JORDAN_2 = CaseKey(uuid4(), "SYN-00007", "active", (), ("SYN-NORTHWIND-0007",),
                   "Jordan Testcase", ("102 Example Street, Columbus, OH 43004",))  # fmt: skip
MORGAN = CaseKey(uuid4(), "SYN-00004", "active", (), ("SYN-BLUEBIRD-0004", "4404"),
                 "Morgan Fakename", ("104 Example Street, Columbus, OH 43004",))  # fmt: skip
MEDIA = CaseKey(uuid4(), "SYN-M01", "active", (), ("CL-55014",), "Marcus Li", ())
KEYS = [JORDAN, JORDAN_2, MORGAN, MEDIA]


def ids(*pairs: tuple[str, str]) -> list[dict[str, Any]]:
    return [{"kind": k, "value": v, "citation": cite(v)} for k, v in pairs]


def test_matching_rules_in_order() -> None:
    by = lambda *pairs: match_case(ids(*pairs), KEYS, MATCHING)  # noqa: E731
    assert by(("court_case_number", "2026-CVF-000123")).case_id == JORDAN.case_id
    assert by(("our_reference", "syn-00002")).rule == "our_reference"
    assert by(("account_number", "Account: CL-55014")).case_id == MEDIA.case_id
    found = by(("account_number", "XXXX-0002"), ("name", "TESTCASE, JORDAN"))
    assert (found.status, found.case_id, found.rule) == (
        "matched", JORDAN.case_id, "account_digits_and_name",
    )  # fmt: skip
    assert by(("account_number", "0002"), ("name", "Someone Else")).status == "unmatched"
    found = by(("name", "Morgan Fakename"), ("address", "104 Example St., Columbus OH 43004"))
    assert (found.case_id, found.rule) == (MORGAN.case_id, "name_and_address")


def test_no_match_several_and_disagreeing_identifiers_go_to_a_person() -> None:
    assert match_case(ids(("name", "Pat Nobody")), KEYS, MATCHING).status == "unmatched"
    two = match_case(
        ids(("name", "Jordan Testcase"), ("address", "102 Example Street, Columbus, OH 43004")),
        KEYS, MATCHING,
    )  # fmt: skip
    assert two.status == "ambiguous" and {c["case_number"] for c in two.candidates} == {
        "SYN-00002", "SYN-00007",
    }  # fmt: skip
    conflict = match_case(
        ids(("court_case_number", "2026 CVF 000123"), ("account_number", "4404"),
            ("name", "Morgan Fakename")),
        KEYS, MATCHING,
    )  # fmt: skip
    assert conflict.status == "ambiguous" and conflict.case_id is None
    assert {c["case_number"]: c["rules"] for c in conflict.candidates} == {
        "SYN-00002": ["court_case_number"], "SYN-00004": ["account_digits_and_name"],
    }  # fmt: skip


def test_a_stronger_identifier_wins_over_the_same_consumers_other_cases() -> None:
    found = match_case(
        ids(("our_reference", "SYN-00002"), ("name", "Jordan Testcase"),
            ("address", "102 Example Street, Columbus, OH 43004")),
        KEYS, MATCHING,
    )  # fmt: skip
    assert (found.status, found.case_id) == ("matched", JORDAN.case_id)  # SYN-00007 also fits
    assert [c["case_number"] for c in found.candidates] == ["SYN-00002"]


def test_a_reference_written_with_spaces_still_selects_the_case() -> None:
    assert reference_keys([{"kind": "our_reference", "value": "SYN 00002"}]) == {"syn00002"}
    assert "syn00002" in reference_keys([{"kind": "account_number", "value": "SYN00002"}])
    assert reference_keys([{"kind": "name", "value": "SYN-00002"}]) == set()
    # The pre-filter and the rule use the same compacted form.
    found = match_case(ids(("our_reference", "SYN 00002")), KEYS, MATCHING)
    assert found.case_id == JORDAN.case_id


def test_names_and_addresses_normalise() -> None:
    assert same_name("Jordan A. Testcase", "JORDAN TESTCASE")
    assert same_name("Mr. Jordan Testcase Jr.", "Testcase, Jordan")
    assert same_name("Jordan Testcase", "J. Testcase")
    assert not same_name("Jordan Testcase", "Morgan Testcase")
    assert address_key("102 Example Street\nColumbus, OH 43004-1234") == address_key(
        "102 EXAMPLE ST, Columbus OH 43004"
    )


# ---------------------------------------------------------------- proposals


def checked(doc_type: str, *, fields: dict[str, Any] | None = None, signals: list[str] = (),  # type: ignore[assignment]
            document_date: date | None = None) -> CheckedExtraction:  # fmt: skip
    return CheckedExtraction(
        document_type=doc_type, confidence="high", unsure_reason=None,
        signals=[{"kind": s, "citation": cite("x")} for s in signals],
        document_date=document_date, fields=dict(fields or {}),
    )  # fmt: skip


MATCHED = MatchResult("matched", JORDAN.case_id, "our_reference",
                      [{"case_id": str(JORDAN.case_id), "case_number": "SYN-00002", "rules": []}])  # fmt: skip
RECEIVED = date(2026, 11, 18)


def propose(
    c: CheckedExtraction, match: MatchResult = MATCHED, channel: str | None = "mail"
) -> Any:
    return build_proposal(c, match, protective=PROTECTIVE, channel=channel, received_on=RECEIVED)


def test_a_dispute_letter_is_dated_by_its_receipt_and_protective() -> None:
    p = propose(checked("dispute_or_validation_request", fields={"disputes": ["amount"]},
                        document_date=date(2026, 11, 14)))  # fmt: skip
    [event] = p.events
    assert (event.event_type, event.occurred_on, event.protective) == (
        "dispute_received", RECEIVED, True,
    )  # fmt: skip
    assert event.details == {"channel": "mail", "disputes": ["amount"]}
    assert p.wait == "protective" and p.hold_case_ids() == [str(JORDAN.case_id)]


def test_signals_win_over_the_type() -> None:
    p = propose(checked("payment_correspondence", fields={"amount": "50.00"}, signals=["cease"]))
    assert [(e.event_type, e.protective, e.origin) for e in p.events] == [
        ("payment_received", False, "type"), ("cease_and_desist_received", True, "signal"),
    ]  # fmt: skip
    unreadable = propose(checked("other_or_unreadable", signals=["bankruptcy"]))
    assert [e.event_type for e in unreadable.events] == ["bankruptcy_notice"]
    assert unreadable.protective


def test_court_notices_are_dated_by_the_document_and_answers_with_counterclaims_report_both() -> (
    None
):
    served = propose(checked("court_service_return", document_date=date(2026, 11, 6),
                             fields={"service_result": "served", "method": "certified_mail",
                                     "served_on": "2026-11-05"}), channel=None)  # fmt: skip
    assert [(e.event_type, e.occurred_on) for e in served.events] == [
        ("service_perfected", date(2026, 11, 5))
    ]
    assert served.wait == "court" and not served.protective
    answer = propose(checked("court_answer", fields={"answer_type": "counterclaim"},
                             document_date=date(2026, 11, 18)), channel=None)  # fmt: skip
    assert [e.event_type for e in answer.events] == ["answer_filed", "counterclaim_filed"]
    assert all(e.protective for e in answer.events)
    undated = propose(checked("court_judgment_entry", fields={"judgment_outcome": "entered"}))
    assert "the document's date is missing: a person gives it" in undated.problems
    assert events_for("court_service_return", {}).problems  # no result: a person decides


def test_media_and_no_match() -> None:
    media = propose(checked("bill_of_sale_agreement"), channel=None)
    assert (media.events, media.media_kind) == ([], "bill_of_sale")
    nobody = propose(checked("cease_letter"), MatchResult("unmatched"))
    assert nobody.wait == "unmatched_protective" and nobody.hold_case_ids() == []
    several = MatchResult("ambiguous", None, "name_and_address",
                          [{"case_id": "a"}, {"case_id": "b"}])  # fmt: skip
    assert propose(checked("cease_letter"), several).hold_case_ids() == ["a", "b"]  # D78


# ---------------------------------------------------------------- protective mapping (D40, D73)


def test_every_protective_type_opens_a_hold_from_the_playbook() -> None:
    expected = {
        "dispute_or_validation_request": "dispute_pending", "original_creditor_request": "dispute_pending",
        "cease_letter": "cease_and_desist", "attorney_representation": "represented_by_attorney",
        "bankruptcy_notice": "bankruptcy", "death_notice": "deceased", "hardship": "hardship",
        "complaint": "complaint", "fraud_claim": "fraud_identity_theft",
        "court_answer": "answer_reported", "court_counterclaim": "answer_reported",
    }  # fmt: skip
    assert set(PROTECTIVE["types"]) == set(expected)
    for doc_type, hold in expected.items():
        for event in events_for(doc_type, {"answer_type": "denial"}).events:
            assert PLAYBOOK.events[event].hold == hold, doc_type
    for kind, event in PROTECTIVE["signals"].items():
        assert PLAYBOOK.events[event].hold is not None, kind
    # every event a document can propose exists in the playbook
    for doc_type, spec in DOCUMENT_TYPES.items():
        names = [spec.event] if spec.event else list((spec.event_by or ("", {}))[1].values())
        assert all(n in PLAYBOOK.events for n in names), doc_type


# ---------------------------------------------------------------- verify / correct


def item(**meta: Any) -> Any:
    return SimpleNamespace(metadata_={"received_on": "2026-11-18", "channel": "mail", **meta})


PROPOSAL = {
    "document_type": "dispute_or_validation_request",
    "events": [
        {"event_type": "dispute_received", "occurred_on": "2026-11-18", "origin": "type",
         "details": {"channel": "mail", "disputes": ["whole_debt"]}, "protective": True},
        {"event_type": "cease_and_desist_received", "occurred_on": "2026-11-18", "origin": "signal",
         "details": {}, "protective": True},
    ],
}  # fmt: skip
EXTRACTION = {"fields": {"disputes": ["whole_debt"]}}


def decision(**changes: Any) -> Any:
    from app.services.inbound import Decision

    return Decision(**{"action": "confirm", "user_id": uuid4(), **changes})


def test_confirm_keeps_the_proposal_and_correct_records_every_change() -> None:
    final, changes = _final_events(item(), PROPOSAL, EXTRACTION, decision())
    assert [e["event_type"] for e in final] == ["dispute_received", "cease_and_desist_received"]
    assert changes == [] and final[0]["occurred_on"] == "2026-11-18"
    final, changes = _final_events(
        item(), PROPOSAL, EXTRACTION,
        decision(action="correct", fields={"disputes": ["amount"]}, events=["dispute_received"]),
    )  # fmt: skip
    assert final == [{"event_type": "dispute_received", "occurred_on": "2026-11-18",
                      "details": {"channel": "mail", "disputes": ["amount"]}}]  # fmt: skip
    assert {c["field"] for c in changes} == {"disputes", "events"}
    final, changes = _final_events(
        item(), PROPOSAL, EXTRACTION, decision(action="correct", document_type="cease_letter")
    )
    assert [e["event_type"] for e in final] == ["cease_and_desist_received"]
    assert changes[0] == {"field": "document_type", "from": "dispute_or_validation_request",
                          "to": "cease_letter"}  # fmt: skip
    with pytest.raises(Exception, match="Not proposed for this document"):
        _final_events(item(), PROPOSAL, EXTRACTION, decision(events=["bankruptcy_notice"]))
    filing = {
        "document_type": "court_filing_notice",
        "events": [
            {
                "event_type": "complaint_filed",
                "occurred_on": "2026-11-18",
                "origin": "type",
                "details": {"court_case_number": "2026 CVF 000123", "judge": "Hon. A"},
                "protective": False,
            }
        ],
    }
    extracted = {
        "fields": {"judge": "Hon. A"},
        "identifiers": [{"kind": "court_case_number", "value": "2026 CVF 000123"}],
    }
    final, changes = _final_events(
        item(), filing, extracted, decision(action="correct", fields={"judge": "Hon. X"})
    )
    assert final[0]["details"] == {"court_case_number": "2026 CVF 000123", "judge": "Hon. X"}
    assert changes == [{"field": "judge", "from": "Hon. A", "to": "Hon. X"}]
    final, _changes = _final_events(
        item(), PROPOSAL, extracted, decision(action="correct", document_type="court_filing_notice")
    )
    assert final[0]["event_type"] == "complaint_filed"
    assert final[0]["details"]["court_case_number"] == "2026 CVF 000123"


def test_rejecting_needs_the_roles_that_could_confirm() -> None:
    events = [{"event_type": "dispute_received"}]
    _require_event_roles({"operator"}, PLAYBOOK, events, verb="rejected")
    with pytest.raises(PermissionDeniedError, match="dispute_received"):
        _require_event_roles({"client_viewer"}, PLAYBOOK, events, verb="rejected")
    with pytest.raises(PermissionDeniedError, match="nothing to report"):
        _require_event_roles({"operator"}, PLAYBOOK, [], verb="rejected")
    _require_event_roles({"reviewer"}, PLAYBOOK, [], verb="rejected")


# ---------------------------------------------------------------- timing (D76, D79)

EASTERN = ZoneInfo("America/New_York")


def test_waiting_times_by_kind() -> None:
    captured = datetime(2026, 11, 20, 15, 0, tzinfo=UTC)  # Friday 10:00 in Ohio
    # due at the END of the day: the last moment before midnight is on the due day
    eastern = lambda d: (d - timedelta(seconds=1)).astimezone(EASTERN)  # noqa: E731
    assert eastern(wait_due(RULES, "unmatched_protective", captured)).date() == date(2026, 11, 20)
    assert eastern(wait_due(RULES, "protective", captured)).date() == date(2026, 11, 23)  # Monday
    assert eastern(wait_due(RULES, "court", captured)).date() == date(2026, 11, 23)
    # 3 business days: Mon 23, Tue 24, Wed 25 (Thanksgiving is Thursday 26)
    assert eastern(wait_due(RULES, "other", captured)).date() == date(2026, 11, 25)
    assert SPECS["inbound.verification_wait"]["parameters"]["needs_attorney_confirmation"]
