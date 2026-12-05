"""Litigation part 1 at unit level (docs/litigation.md): the suit-readiness helpers, the deadline
math of the new rules, the amount check across C04/C05/C06, the court-document builder sections
(missing fields fail by name), the background-deadline definition checks and the gate."""

from __future__ import annotations

import copy
import dataclasses
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest
import yaml

from app.documents.case_data import (
    CERTIFICATE_RULE,
    COURTS_RULE,
    JUDGMENT_INTEREST_RULE,
    SERVICE_RULE,
    CaseDataError,
    CaseFacts,
    CourtEvent,
    Exhibit,
    LawsuitFacts,
    Person,
    RuleFacts,
    build_from_facts,
)
from app.documents.fields import template_fields
from app.documents.render import render_html, schema_errors
from app.documents.validation import template_set
from app.lifecycle.calendar import Calendar, CountingRule, due_date
from app.lifecycle.definition import WorkflowSpec, validate_definition
from app.lifecycle.repository import DEFINITIONS_DIR
from app.rules.repository import RefusedParameters, UnconfirmedRuleError, read_rule_files
from app.services.deadlines import served_by_mail
from app.services.litigation import (
    age_in,
    amount_problems,
    court_for,
    decimal_amount,
    freshness_limit,
    judgment_interest,
    limitations,
    pre_suit_covers_notice,
    rate_fraction,
    status_advances,
    venue_outcome,
    years_later,
)
from tests.support.intake_fixtures import RULES_DIR
from tests.unit.test_case_data import CONSUMER, LIBRARY, facts, rule

SPECS = {r["rule_key"]: r for r in read_rule_files(RULES_DIR)}
OHIO = Calendar.from_parameters(
    "calendar.oh_courts", "calendar.oh_courts@v1", SPECS["calendar.oh_courts"]["parameters"]
)
FEDERAL = Calendar.from_parameters(
    "calendar.us_federal_holidays",
    "calendar.us_federal_holidays@v1",
    SPECS["calendar.us_federal_holidays"]["parameters"],
)
ATTORNEY = Person(uuid4(), "Synthetic Attorney", "attorney@example.com")
REVIEWER = Person(uuid4(), "Synthetic Reviewer", "reviewer@example.com")
FILED = datetime(2026, 9, 1, 4, 0, tzinfo=UTC)  # Sept 1 in Ohio (start of day)
SERVED = datetime(2026, 9, 10, 4, 0, tzinfo=UTC)
FIRM = LIBRARY.settings["firm"].settings()


def params(key: str) -> dict[str, Any]:
    return dict(SPECS[key]["parameters"])


# ---------------------------------------------------------------- suit readiness conditions


def test_limitations_counts_from_the_later_date_and_names_the_failure() -> None:
    rule_params = params("litigation.readiness.limitations")
    dates = {"last_payment_date": date(2020, 1, 10), "charge_off_date": date(2020, 6, 15)}
    ok, detail = limitations(rule_params, "OH", dates, date(2026, 6, 14))
    assert ok and "from charge_off_date: until 2026-06-15" in detail
    ok, detail = limitations(rule_params, "OH", dates, date(2026, 6, 15))
    assert not ok and "ran out on 2026-06-15" in detail
    ok, detail = limitations(rule_params, "OH", {"last_payment_date": None}, date(2026, 1, 1))
    assert not ok and "none of last_payment_date / charge_off_date is stored" in detail
    ok, detail = limitations(rule_params, "KY", dates, date(2021, 1, 1))
    assert not ok and "no limitations period for state KY (rule: escalate)" in detail
    assert years_later(date(2020, 2, 29), 6) == date(2026, 2, 28)


def test_scra_freshness_is_the_clients_setting_in_the_clients_unit() -> None:
    rule_params = params("litigation.scra_freshness")
    settings = {k: LIBRARY.settings[f"client:{k}"].settings() for k in ("default", "barclays")}
    assert freshness_limit(rule_params, "default", settings["default"]) == (14, "calendar_days")
    assert freshness_limit(rule_params, "barclays", settings["barclays"]) == (1, "business_days")
    with pytest.raises(Exception, match="no whole-number scra_freshness_days"):
        freshness_limit(rule_params, "default", {})
    # Barclays: a check done on Friday is 1 business day old on Monday, 2 on Tuesday.
    friday = date(2026, 11, 20)
    assert age_in("business_days", friday, date(2026, 11, 23), FEDERAL) == 1
    assert age_in("business_days", friday, date(2026, 11, 24), FEDERAL) == 2
    # Thanksgiving (Thursday 26 November 2026) is not a business day.
    assert age_in("business_days", date(2026, 11, 25), date(2026, 11, 27), FEDERAL) == 1
    assert age_in("calendar_days", friday, date(2026, 12, 4), None) == 14


def test_the_court_directory_maps_the_consumers_zip_to_one_court() -> None:
    directory = params("courts.directory")
    key, court = court_for(directory, "43004")
    assert key == "syn_franklin_muni" and "(TEST)" in court["name"]
    assert court_for(directory, "45402-1234")[0] == "syn_montgomery_muni"
    with pytest.raises(LookupError, match="no court in the directory covers"):
        court_for(directory, "10001")
    with pytest.raises(LookupError, match="ZIP is not stored"):
        court_for(directory, None)
    assert directory["placeholder"] is True  # fictional courts only (D57)


def test_amounts_and_rates_are_parsed_strictly() -> None:
    assert decimal_amount("$1,234.56", "amount") == Decimal("1234.56")
    with pytest.raises(Exception, match="judgment amount is not an amount"):
        decimal_amount("about a thousand", "judgment amount")
    assert rate_fraction("3.25%", "rate") == Decimal("0.0325")
    assert rate_fraction("", "rate") is None
    with pytest.raises(Exception, match="must look like 3%"):
        rate_fraction("three", "rate")
    assert judgment_interest("5%") == Decimal("0.05")
    assert judgment_interest("3.25 %") == Decimal("0.0325")
    assert judgment_interest("the statutory rate under R.C. 1343.03(A)") is None
    assert judgment_interest("") is None


# ---------------------------------------------------------------- deadline math (new rules)


def counted(key: str) -> CountingRule:
    return CountingRule.from_parameters(f"{key}@v1", params(key))


def test_the_service_deadline_is_six_months_from_filing_rolled_to_a_court_day() -> None:
    rule_ = counted("litigation.service_deadline")
    assert params("litigation.service_deadline")["from_event"] == "complaint_filed"
    # Filed 31 March 2027 -> 30 September 2027 (no 31st), a Thursday.
    filed = datetime(2027, 3, 31, 4, 0, tzinfo=UTC)
    assert due_date(filed, rule_, "America/New_York", OHIO).due_date == date(2027, 9, 30)
    # Filed 5 June 2026 -> 5 December 2026 is a Saturday -> Monday 7 December.
    filed = datetime(2026, 6, 5, 4, 0, tzinfo=UTC)
    assert due_date(filed, rule_, "America/New_York", OHIO).due_date == date(2026, 12, 7)


def test_a_lawsuit_status_only_moves_forward() -> None:
    assert status_advances("served", "answered")
    assert status_advances("answered", "default_requested")
    assert not status_advances("judgment", "served")
    assert not status_advances("default_requested", "answered")
    assert not status_advances("judgment", "default_denied")
    assert status_advances("default_denied", "judgment")


def test_readiness_notice_and_venue_fail_closed() -> None:
    mailed = datetime(2026, 11, 1, tzinfo=UTC)
    assert pre_suit_covers_notice("completed", mailed, mailed)
    assert pre_suit_covers_notice("completed", datetime(2026, 11, 20, tzinfo=UTC), mailed)
    assert not pre_suit_covers_notice("completed", datetime(2026, 10, 1, tzinfo=UTC), mailed)
    assert not pre_suit_covers_notice("open", mailed, mailed)
    assert not pre_suit_covers_notice("completed", None, mailed)
    ok, detail = venue_outcome("court", {}, Decimal("10"))
    assert not ok and detail == "the court's claim limit is not an amount"
    ok, detail = venue_outcome(
        "court", {"claim_limit": "100.00", "county": "Franklin"}, Decimal("10")
    )
    assert ok and detail == "court court (Franklin County)"
    ok, detail = venue_outcome("court", {"claim_limit": "5", "county": "Franklin"}, Decimal("10"))
    assert not ok and "above" in detail


def test_mail_service_is_read_from_the_reported_details() -> None:
    assert served_by_mail({"by_mail": True})
    assert served_by_mail({"details": {"by_mail": True}})
    assert served_by_mail({"details": {"served_by_mail": "yes"}})
    assert not served_by_mail({"details": {"served_by_mail": "no"}})
    assert not served_by_mail({})


def test_the_firm_timers_and_the_answer_period_start() -> None:
    efiled = datetime(2026, 11, 2, 15, 0, tzinfo=UTC)
    case_number = counted("litigation.filing_confirmation")
    assert due_date(efiled, case_number, "America/New_York", None).due_date == date(2026, 11, 12)
    judgment = counted("litigation.judgment_wait")
    assert due_date(efiled, judgment, "America/New_York", None).due_date == date(2027, 1, 1)
    assert params("litigation.filing_confirmation")["from_event"] == "complaint.efiled"
    assert params("litigation.judgment_wait")["from_event"] == "default_motion.efiled"
    # The answer period counts from the service event the playbook records.
    assert params("litigation.answer_period")["from_event"] == "service_perfected"
    answer = due_date(SERVED, counted("litigation.answer_period"), "America/New_York", OHIO)
    assert answer.due_date == date(2026, 10, 8)  # 28 days after 10 September


# ---------------------------------------------------------------- the amount check


def test_c04_c05_c06_must_state_the_same_claim() -> None:
    claim = {"principal": "$8,120.55", "interest_rate": "0%", "interest_from": ""}
    same = {"C04": dict(claim), "C05": {"principal": "$8,120.55"}, "C06": dict(claim)}
    assert amount_problems(same) == []
    differs = copy.deepcopy(same)
    differs["C06"]["principal"] = "$8,000.00"
    assert amount_problems(differs) == ["principal differs between C04, C05, C06"]
    differs = copy.deepcopy(same)
    differs["C04"]["interest_rate"] = "3%"
    assert amount_problems(differs) == ["interest_rate differs between C04, C06"]
    missing = copy.deepcopy(same)
    del missing["C05"]["principal"]
    assert amount_problems(missing) == ["principal is not stated in C05"]


# ---------------------------------------------------------------- builder sections


def lawsuit(**changes: Any) -> LawsuitFacts:
    base = LawsuitFacts(
        court_identifier="syn_franklin_muni",
        court_case_number="2026 CVF 000123",
        filed_at=FILED,
        plaintiff="Northwind Lending (Synthetic)",
        metadata={
            "judge": "Judge Example",
            "claim": {"principal": "8120.55", "interest_rate": "0%", "interest_from": ""},
        },
        attorney=ATTORNEY,
        service=(CourtEvent("service_perfected", SERVED, {"method": "certified_mail"}),),
    )
    return dataclasses.replace(base, **changes)


COURT_RULES = (COURTS_RULE, SERVICE_RULE, CERTIFICATE_RULE, JUDGMENT_INTEREST_RULE)


def court_facts(template: str = "C04", **changes: Any) -> CaseFacts:
    base = facts(template_key=template)
    defaults: dict[str, Any] = dict(
        lawsuit=lawsuit(),
        rules={**base.rules, **{k: rule(k) for k in COURT_RULES}},
        client_config={
            "address": "PO Box 5000, Columbus, OH 43215",
            "affiant": {
                "name": "Pat Records",
                "employer": "Northwind Lending (Synthetic)",
                "title": "Records Custodian",
                "state": "Ohio",
                "county": "Franklin",
            },
        },
        firm_settings=FIRM,
        exhibits=(Exhibit("Card agreement", "agreement"), Exhibit("Statements", "statement")),
        scra_identifiers="name, date of birth and Social Security number",
        scra_reviewer=REVIEWER,
        account_extra={**base.account_extra, "last_payment_date": "2024-12-15"},
    )
    return dataclasses.replace(base, **{**defaults, **changes})


def fields_of(key: str) -> frozenset[str]:
    return template_fields(LIBRARY.templates[key])


def build(key: str, f: CaseFacts) -> dict[str, Any]:
    data, _, _ = build_from_facts(f, fields_of(key))
    parts = template_set(LIBRARY, key, "midland" if key.startswith("MID") else "default")
    assert schema_errors(parts.schema, data) == []
    assert render_html(parts, data)
    return data


def failures(key: str, f: CaseFacts) -> list[str]:
    with pytest.raises(CaseDataError) as caught:
        build_from_facts(f, fields_of(key))
    return caught.value.problems


def test_the_complaint_is_built_from_the_lawsuit_and_the_rules() -> None:
    before = lawsuit(
        court_case_number=None,
        filed_at=None,
        service=(),
        metadata={"claim": {"principal": "8120.55", "interest_rate": "0%", "interest_from": ""}},
    )
    data = build("C01", court_facts("C01", lawsuit=before))
    assert data["case"] == {
        "number": "",
        "judge": "",
        "service_method": "certified mail",
        "ordinary_mail_waiver": True,
    }
    assert data["court"]["name"] == "Synthetic Franklin County Municipal Court (TEST)"
    assert data["claim"]["principal"] == "$8,120.55" and data["claim"]["interest_rate"] == "0%"
    assert data["claim"]["exhibits"] == [
        {"label": "A", "description": "Card agreement"},
        {"label": "B", "description": "Statements"},
    ]
    assert data["claim"]["chain_of_title"] == [] and data["claim"]["bill_of_sale_exhibit"] == ""
    assert data["claim"]["last_payment_date"] == "December 15, 2024"
    assert data["attorney"] == {
        "name": "Synthetic Attorney",
        "email": "attorney@example.com",
        "bar_no": "0000000 (TEST)",
        "phone": "(800) 555-0101",
    }
    assert data["plaintiff"]["address"] == "PO Box 5000, Columbus, OH 43215"
    assert data["defendants"][0]["name"] == CONSUMER


def test_court_fields_fail_by_name_and_never_print_a_value() -> None:
    bare = court_facts("C01", client_config={}, firm_settings={}, exhibits=())
    found = failures("C01", bare)
    assert (
        "plaintiff.address: the client's address (clients.config.address, G11) is not stored"
        in found
    )
    assert "attorney.bar_no: firm settings have no attorneys.<the attorney>.bar_no (D13)" in found
    assert "claim.exhibits: no account documents are attached to the case (D47)" in found
    assert not any(CONSUMER in p or "8,120.55" in p for p in found)
    # no lawsuit at all: every court field says so
    found = failures("C04", court_facts("C04", lawsuit=None))
    assert "claim.principal: the case has no lawsuit yet" in found
    assert "case.service_date: the case has no lawsuit yet" in found


def test_debt_buyer_complaint_needs_the_chain_of_title_and_a_bill_of_sale() -> None:
    seller = {"name": "Example Synthetic Bank, N.A.", "account_last_digits": "4404"}
    sale = {"name": "Bluebird Receivables (Synthetic)", "date": "2025-10-01"}
    debt_buyer: dict[str, Any] = {
        "client_type": "debt_buyer",
        "account_extra": {
            **court_facts().account_extra,
            "original_creditor": seller,
            "chain_of_title": [sale],
        },
    }
    found = failures("C01", court_facts("C01", **debt_buyer))
    assert found == ["claim.bill_of_sale_exhibit: no bill of sale is attached (debt buyer, D47)"]
    exhibits = (Exhibit("Statements", "statement"), Exhibit("Bill of sale", "bill_of_sale"))
    with_sale = court_facts("C04", **debt_buyer, exhibits=exhibits)
    data = build("C04", with_sale)
    assert data["claim"]["seller"] == "Example Synthetic Bank, N.A."
    assert data["claim"]["purchase_date"] == "October 1, 2025"
    assert data["claim"]["chain_of_title"] == [
        {"name": "Bluebird Receivables (Synthetic)", "date": "October 1, 2025"}
    ]
    c01 = build("C01", dataclasses.replace(with_sale, template_key="C01"))
    assert c01["claim"]["bill_of_sale_exhibit"] == "B"


def test_the_default_documents() -> None:
    c04 = build("C04", court_facts("C04"))
    assert c04["case"]["service_method"] == "certified mail"
    assert c04["case"]["service_date"] == "September 10, 2026"
    assert c04["case"]["filed_date"] == "September 1, 2026"
    assert c04["case"]["defendant_contact"] is False
    assert c04["affiant"]["name"] == "Pat Records"
    assert c04["service_cert"] == {"date": "November 25, 2026", "method": "ordinary U.S. mail"}
    c05 = build("C05", court_facts("C05"))
    assert c05["scra_affiant"] == {"name": "Synthetic Reviewer", "title": "Litigation Specialist"}
    assert c05["military"]["identifiers_used"].startswith("name, date of birth")
    c06 = build("C06", court_facts("C06"))
    assert c06["claim"]["post_filing_payments"] == "$0.00"  # Q10: none recorded
    paid = court_facts("C06", lawsuit=lawsuit(post_filing_payments=Decimal("50")))
    assert build("C06", paid)["claim"]["post_filing_payments"] == "$50.00"
    # the three state the same claim (what the default_judgment_amounts check compares)
    assert c04["claim"]["principal"] == c05["claim"]["principal"] == c06["claim"]["principal"]
    found = failures("C05", court_facts("C05", scra_reviewer=None, scra_identifiers=None))
    assert any(
        p.startswith("scra_affiant.name: no approved litigation.approval.scra_review")
        for p in found
    )
    assert (
        "military.identifiers_used: identifiers the DMDC search used (G14) is not stored" in found
    )


def test_court_documents_use_the_service_frozen_on_the_lawsuit() -> None:
    frozen = {
        "claim": {"principal": "8120.55", "interest_rate": "0%", "interest_from": ""},
        "service": {
            "method": "personal service",
            "reissue_method": "sheriff",
            "ordinary_mail_waiver": False,
        },
    }
    opened = lawsuit(service=(), metadata=frozen)
    data = build("C01", court_facts("C01", lawsuit=opened))
    assert data["case"]["service_method"] == "personal service"
    assert data["case"]["ordinary_mail_waiver"] is False
    unclaimed = CourtEvent("certified_mail_unclaimed", SERVED, {})
    reissued = build(
        "C02", court_facts("C02", lawsuit=lawsuit(service=(unclaimed,), metadata=frozen))
    )
    assert reissued["service"]["method"] == "sheriff"


def test_service_documents_follow_the_service_results() -> None:
    unclaimed = CourtEvent("certified_mail_unclaimed", SERVED, {})
    data = build("C02", court_facts("C02", lawsuit=lawsuit(service=(unclaimed,))))
    assert data["service"]["reissue"] is True
    assert data["service"]["method"] == "ordinary U.S. mail"
    assert (
        data["service"]["reason"]
        == "Certified mail service was returned unclaimed on September 10, 2026."
    )
    first = build("C02", court_facts("C02", lawsuit=lawsuit(service=(), filed_at=None)))
    assert first["service"]["reissue"] is False and first["service"]["method"] == "certified mail"
    assert first["case"]["filed_date"] == "November 25, 2026"  # filed with the complaint (D58)
    refused = CourtEvent(
        "service_refused", SERVED, {"method": "certified_mail", "ordinary_mail_on": "2026-09-14"}
    )
    c03 = build("C03", court_facts("C03", lawsuit=lawsuit(service=(refused,))))
    assert c03["service"]["certified_result"] == "refused"
    assert c03["service"]["ordinary_mail_date"] == "September 14, 2026"
    no_date = CourtEvent("service_refused", SERVED, {"method": "certified_mail"})
    found = failures("C03", court_facts("C03", lawsuit=lawsuit(service=(no_date,))))
    assert found == [
        "service.ordinary_mail_date: no service_refused report gives ordinary_mail_on "
        "(the clerk's mailing)"
    ]


def test_midland_complaint() -> None:
    claim = {
        "principal": "8120.55",
        "interest_rate": "0%",
        "interest_from": "",
        "statement_source": "statement",
    }
    midland = court_facts(
        "MID01",
        lawsuit=lawsuit(metadata={"claim": claim}),
        client_settings=LIBRARY.settings["client:midland"].settings(),
        client_settings_id="midland",
    )
    data = build("MID01", midland)
    assert data["claim"]["statement_source"] == "statement"
    assert data["claim"]["judgment_interest_rate"] == "the statutory rate under R.C. 1343.03(A)"
    assert data["claim"]["post_statement_payments"] is False


def test_before_suit_letters_still_see_no_lawsuit() -> None:
    data, _, _ = build_from_facts(facts(), template_fields(LIBRARY.templates["L01"]))
    assert data["case"] == {"number": ""} and data["court"] == {"name": ""}


# ---------------------------------------------------------------- the gate (D52)


def test_a_refused_court_rule_fails_court_documents_only() -> None:
    f = court_facts("C04")
    refused = dict(f.rules)
    refused[COURTS_RULE] = RuleFacts(
        f"{COURTS_RULE}@v1", RefusedParameters(f"{COURTS_RULE}@v1", "placeholder")
    )
    with pytest.raises(UnconfirmedRuleError, match=r"courts\.directory@v1 is marked placeholder"):
        build_from_facts(dataclasses.replace(f, rules=refused), fields_of("C04"))
    letter = dataclasses.replace(
        facts(), rules={**facts().rules, COURTS_RULE: refused[COURTS_RULE]}
    )
    assert build_from_facts(letter, template_fields(LIBRARY.templates["L01"]))  # L01 unaffected


def test_every_new_litigation_rule_is_a_flagged_best_guess() -> None:
    for key, spec in SPECS.items():
        if not (key.startswith("litigation.") or key == COURTS_RULE):
            continue
        p = spec["parameters"]
        if key.startswith("litigation.approval."):
            assert not p.get("needs_attorney_confirmation")  # not legal values
            continue
        assert p.get("needs_attorney_confirmation") or p.get("placeholder"), key
        assert p.get("source") and p.get("for_yale"), key


# ---------------------------------------------------------------- definition: background, filings


def real() -> dict[str, Any]:
    return yaml.safe_load((DEFINITIONS_DIR / "collections_lifecycle.yaml").read_text())


def problems(data: dict[str, Any]) -> list[str]:
    keys = set(SPECS)
    return validate_definition(WorkflowSpec.model_validate(data), rule_keys=keys)


def test_background_deadlines_are_validated() -> None:
    assert problems(real()) == []
    data = real()
    data["background"]["counterclaim_reply"]["started_by"] = "no_such_event"
    assert "background counterclaim_reply: unknown event 'no_such_event'" in problems(data)
    data = real()
    data["background"]["counterclaim_reply"]["deadline_rule"] = "litigation.none"
    assert "background counterclaim_reply: rule 'litigation.none' is not in force" in problems(data)
    data = real()
    data["background"]["counterclaim_reply"]["on_elapsed"] = "hold:nowhere"
    assert any("on_elapsed must be escalate or hold:" in p for p in problems(data))
    data = real()
    data["background"]["counterclaim_reply"]["started_by"] = "payment_received"
    data["events"]["payment_received"]["dated"] = False
    assert any("must be a dated event" in p for p in problems(data))


def test_every_document_in_a_filing_needs_its_approval_first() -> None:
    data = real()
    stage = next(s for s in data["stages"] if s["key"] == "complaint")
    stage["steps"] = [s for s in stage["steps"] if s["id"] != "approve_service_instructions"]
    found = problems(data)
    assert any(
        "file_complaint: sends 'generate_service_instructions' without a document_approval" in p
        for p in found
    )


def test_unverified_answer_reports_open_a_protective_hold() -> None:
    spec = WorkflowSpec.model_validate(real())
    for name in ("answer_filed", "counterclaim_filed"):
        event = spec.events[name]
        assert event.court and event.needs_verification and event.hold == "answer_reported"
    assert spec.holds["answer_reported"].restricts == ["default_judgment"]
    assert all(
        spec.events[e].court for e in ("complaint_filed", "service_perfected", "judgment_entered")
    )


def test_deadline_counting_unit_months_is_known() -> None:
    assert counted("litigation.service_deadline").counts[0].unit == "calendar_months"
