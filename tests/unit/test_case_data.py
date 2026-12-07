"""Case data builder: formatters, the pure mapping (no database), and the template field scan."""

from __future__ import annotations

import dataclasses
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest

from app.documents.case_data import (
    ITEMIZATION_RULE,
    PERIOD_END_RULE,
    TIMEZONE_RULE,
    Address,
    CaseDataError,
    CaseFacts,
    DisputeFacts,
    Missing,
    RuleFacts,
    Transaction,
    build_from_facts,
    city_state_zip,
    coverage,
    local_date,
    long_date,
    money,
    name_text,
)
from app.documents.fields import template_fields
from app.documents.library import read_library
from app.documents.render import render_html, schema_errors
from app.documents.validation import template_set
from app.rules.repository import read_rule_files
from tests.support.intake_fixtures import RULES_DIR

LIBRARY = read_library()
L01 = template_fields(LIBRARY.templates["L01"])
RULES = {r["rule_key"]: r for r in read_rule_files(RULES_DIR)}
CALENDAR = "calendar.us_federal_holidays"
AS_OF = datetime(2026, 11, 25, 15, 0, tzinfo=UTC)  # 10:00 in Ohio
CONSUMER = "O'BRIEN McDONALD-SMITH"  # printed exactly as stored


def rule(key: str) -> RuleFacts:
    return RuleFacts(f"{key}@v1", RULES[key]["parameters"])


def facts(**changes: Any) -> CaseFacts:
    base = CaseFacts(
        template_key="L01",
        template_state="OH",
        client_settings_id="default",
        client_settings=LIBRARY.settings["client:default"].settings(),
        case_number="SYN-00002",
        client_type="original_creditor",
        consumer_name=CONSUMER,
        consumer_name_may_be_truncated=False,
        addresses=(Address("102 Example Street", None, "Columbus", "OH", "43004"),),
        external_account_id="SYN-NORTHWIND-0002",
        product_code="credit_card",
        creditor_name="Northwind Lending (Synthetic)",
        charge_off_date=date(2025, 3, 15),
        current_balance=Decimal("8120.55"),
        account_extra={
            "itemization": {
                "amount": "8270.55",
                "interest": "0.00",
                "fees": "0.00",
                "payments": "150.00",
                "as_of": "2026-11-01",
            }
        },
        transactions=(),
        represented_by_attorney=False,
        pre_demand_approval_id=uuid4(),
        has_lawsuit=False,
        scra_result="clear",
        scra_completed_at=datetime(2026, 11, 20, 4, 30, tzinfo=UTC),
        rules={
            k: rule(k)
            for k in (
                TIMEZONE_RULE,
                ITEMIZATION_RULE,
                PERIOD_END_RULE,
                CALENDAR,
                "documents.letter.signer",
                "documents.letter.mini_miranda",
            )
        },
        as_of=AS_OF,
    )
    return dataclasses.replace(base, **changes)


def problems(f: CaseFacts, fields: frozenset[str] = L01) -> list[str]:
    with pytest.raises(CaseDataError) as caught:
        build_from_facts(f, fields)
    return caught.value.problems


def failing_fields(f: CaseFacts, fields: frozenset[str] = L01) -> set[str]:
    return {p.split(":", 1)[0] for p in problems(f, fields)}


# ---------------------------------------------------------------- formatters


@pytest.mark.parametrize(
    ("value", "printed"),
    [
        (Decimal("4662.07"), "$4,662.07"),
        ("4662.07", "$4,662.07"),
        (Decimal("0"), "$0.00"),
        (Decimal("1.005"), "$1.01"),  # half-up, not banker's rounding
        (Decimal("1.004"), "$1.00"),
        (Decimal("1234567.5"), "$1,234,567.50"),
    ],
)
def test_money(value: Any, printed: str) -> None:
    assert money(value) == printed


@pytest.mark.parametrize("value", [None, "", "abc", Decimal("-0.01")])
def test_money_refuses_missing_and_bad_values(value: Any) -> None:
    with pytest.raises(Missing):
        money(value, "balance")


def test_dates_names_and_addresses() -> None:
    assert long_date(date(2026, 11, 6)) == "November 6, 2026"
    with pytest.raises(Missing):
        long_date(None)
    # 03:30 UTC on Nov 26 is still Nov 25 in Ohio
    assert local_date(datetime(2026, 11, 26, 3, 30, tzinfo=UTC), "America/New_York") == date(
        2026, 11, 25
    )
    assert city_state_zip("Dayton", "OH", "454021234") == "Dayton, OH 45402-1234"
    assert city_state_zip("Dayton", "OH", "45402") == "Dayton, OH 45402"
    for bad in (("Dayton", "OH", "4540"), ("", "OH", "45402"), ("Dayton", None, "45402")):
        with pytest.raises(Missing):
            city_state_zip(*bad)
    assert name_text("  O'BRIEN   McDONALD ") == "O'BRIEN McDONALD"  # no title-casing (D12)
    with pytest.raises(Missing):
        name_text("   ")


# ---------------------------------------------------------------- L01 from facts


def test_l01_is_built_validates_and_renders() -> None:
    data, rules_used, letter = build_from_facts(facts(), L01)
    assert data["letter"] == {
        "date": "November 25, 2026",
        "reference": "SYN-00002",
        "attorney_reviewed": True,
    }
    assert data["validation"] == {"end_date": "January 2, 2027"}  # +5 business days +30
    assert data["itemization"] == {
        "date": "March 15, 2025", "amount": "$8,270.55", "interest": "$0.00", "fees": "$0.00",
        "payments": "$150.00",
    }  # fmt: skip
    assert data["balance"] == {"current": "$8,120.55"}
    assert data["account"]["last4"] == "0002" and data["account"]["ownership"] == "original"
    assert data["account"]["creditor_original"] == data["account"]["creditor_at_itemization"]
    assert data["account"]["previous_number"] == "" and data["account"]["invoices"] == []
    assert data["case"] == {"number": ""} and data["court"] == {"name": ""}  # no lawsuit
    assert data["recipient"]["name"] == CONSUMER and data["recipient"]["is_attorney"] is False
    assert set(data) == {f.split(".")[0] for f in L01}  # only the sections L01 reads
    assert "defendants" not in data and "served_document" not in data
    assert rules_used == [
        "calendar.us_federal_holidays@v1",
        "documents.jurisdiction_timezone@v1",
        "lifecycle.validation.itemization@v1",
        "lifecycle.validation.period_end@v1",
    ]
    assert letter == date(2026, 11, 25)
    parts = template_set(LIBRARY, "L01", "default")
    assert schema_errors(parts.schema, data) == []
    html = render_html(parts, data)
    assert CONSUMER.replace("'", "&#39;") in html and "January 2, 2027" in html


def test_same_facts_same_data() -> None:
    assert build_from_facts(facts(), L01) == build_from_facts(facts(), L01)


def test_attorney_reviewed_needs_the_pre_demand_approval() -> None:
    data, _, _ = build_from_facts(facts(pre_demand_approval_id=None), L01)
    assert data["letter"]["attorney_reviewed"] is False
    parts = template_set(LIBRARY, "L01", "default")
    assert "no attorney with this firm has personally reviewed" in render_html(parts, data)


def test_debt_buyer_uses_the_original_creditor() -> None:
    extra = {
        **facts().account_extra,
        "original_creditor": {"name": "Example Bank, N.A.", "account_last_digits": "6440"},
        "chain_of_title": [{"name": "Later Buyer LLC", "date": "2026-01-10"}],
    }
    data, _, _ = build_from_facts(
        facts(client_type="debt_buyer", account_extra=extra, external_account_id=None), L01
    )
    account = data["account"]
    assert (account["ownership"], account["last4"]) == ("debt_buyer", "6440")
    assert account["creditor_original"] == "Example Bank, N.A."
    assert account["creditor_at_itemization"] == "Example Bank, N.A."  # transfer was later
    assert account["creditor_current"] == "Northwind Lending (Synthetic)"


def test_debt_buyer_without_the_original_creditor_fails_naming_fields() -> None:
    failed = failing_fields(facts(client_type="debt_buyer"))
    assert failed == {
        "account.creditor_original",
        "account.creditor_at_itemization",
        "account.last4",
    }


def test_every_missing_field_is_named_and_no_value_leaks() -> None:
    bare = facts(
        charge_off_date=None, account_extra={}, current_balance=None, external_account_id=None
    )
    found = problems(bare)
    assert {p.split(":", 1)[0] for p in found} == {
        "account.creditor_at_itemization", "account.last4", "balance.current",
        "itemization.amount", "itemization.date", "itemization.fees", "itemization.interest",
        "itemization.payments",
    }  # fmt: skip
    message = str(CaseDataError("L01", "SYN-00002", found))
    for value in (CONSUMER, "102 Example Street", "Northwind", "43004"):
        assert value not in message


def test_nothing_reported_fails_instead_of_printing_zero() -> None:
    found = problems(facts(account_extra={}))
    assert any("not stored (accounts.extra_data.itemization)" in p for p in found)


def test_itemization_must_reconcile_and_counts_later_transactions() -> None:
    assert "balance.current" not in failing_fields(facts(current_balance=Decimal("9000.00")))
    assert any("does not reconcile" in p for p in problems(facts(current_balance=Decimal("1"))))
    later = (
        Transaction("interest", Decimal("12.50"), date(2026, 11, 10)),
        Transaction("payment", Decimal("2.50"), date(2026, 11, 12)),
        Transaction("payment", Decimal("99.00"), date(2026, 10, 1)),  # already in the figures
    )
    data, _, _ = build_from_facts(
        facts(transactions=later, current_balance=Decimal("8130.55")), L01
    )
    assert data["itemization"]["interest"] == "$12.50"
    assert data["itemization"]["payments"] == "$152.50"


def test_missing_rule_fails() -> None:
    no_rules = facts(rules={})
    failed = failing_fields(no_rules)
    assert {"letter.date", "validation.end_date", "itemization.amount"} <= failed
    assert any(f"no firm rule {PERIOD_END_RULE}" in p for p in problems(no_rules))


def test_an_older_period_end_rule_still_counts() -> None:
    """Documents built as of a date before the calendar re-sync keep the old parameter shape."""
    period = facts().rules[PERIOD_END_RULE]
    legacy = dataclasses.replace(
        period,
        parameters={
            "assumed_receipt_business_days": 5,
            "period_days": 30,
            "extra_days": 0,
            "roll_forward": False,
            "legal_public_holidays": {"2026": ["2026-11-26"]},
        },
    )
    data, _, _ = build_from_facts(facts(rules={**facts().rules, PERIOD_END_RULE: legacy}), L01)
    assert data["validation"] == {"end_date": "January 2, 2027"}

    bare = dataclasses.replace(
        period,
        parameters={
            "assumed_receipt_business_days": 5,
            "period_days": 30,
            "legal_public_holidays": {},
        },
    )
    assert any(
        "legal public holiday list for 2026" in p
        for p in problems(facts(rules={**facts().rules, PERIOD_END_RULE: bare}))
    )


def test_end_date_needs_the_holiday_list_for_every_year_it_touches() -> None:
    late = facts(as_of=datetime(2027, 12, 28, 15, 0, tzinfo=UTC))  # window runs into 2028
    assert any("has no closed dates for 2028" in p for p in problems(late))


def test_other_states_are_refused() -> None:
    ny = facts(addresses=(Address("1 Main St", None, "Yonkers", "NY", "10701"),))
    assert any("mailing state NY is not covered" in p for p in problems(ny))


def test_represented_consumer_is_refused_until_counsel_is_stored() -> None:
    failed = failing_fields(facts(represented_by_attorney=True))
    assert {"recipient.name", "recipient.address_1", "recipient.city_state_zip"} <= failed


def test_a_name_that_may_be_cut_off_is_refused() -> None:
    failed = failing_fields(facts(consumer_name_may_be_truncated=True))
    assert {"consumer.name", "recipient.name"} <= failed


def test_client_settings_decide_the_account_number_digits() -> None:
    amex = LIBRARY.settings["client:amex"].settings()
    extra = {**facts().account_extra}
    data, _, _ = build_from_facts(
        facts(client_settings=amex, client_settings_id="amex", external_account_id="371234531005"),
        L01,
    )
    assert data["account"]["last4"] == "31005"
    no_setting = {k: v for k, v in amex.items() if k != "account_number_display"}
    assert any(
        "no account_number_display" in p
        for p in problems(facts(client_settings=no_setting, account_extra=extra))
    )


def test_bank_of_america_prints_the_previous_number_when_stored() -> None:
    boa = LIBRARY.settings["client:bank_of_america"].settings()
    found = failing_fields(facts(client_settings=boa, client_settings_id="bank_of_america"))
    assert found == {"account.previous_number", "account.previous_last4"}
    extra = {**facts().account_extra, "previous_account_last_digits": "8811"}
    data, _, _ = build_from_facts(
        facts(client_settings=boa, client_settings_id="bank_of_america", account_extra=extra),
        L01,
    )
    assert (data["account"]["previous_number"], data["account"]["previous_last4"]) == (
        "xxxx8811",
        "8811",
    )


def test_invoice_clients_fail_until_invoices_are_stored() -> None:
    amc = LIBRARY.settings["client:amc"].settings()
    assert failing_fields(facts(client_settings=amc, client_settings_id="amc")) == {
        "account.invoices"
    }


def test_lawsuit_fields_are_not_supported_once_a_lawsuit_exists() -> None:
    found = problems(facts(has_lawsuit=True))
    assert "case.number: lawsuit data is not built yet" in found
    assert "court.name: lawsuit data is not built yet" in found


def test_unsupported_sections_fail_clearly() -> None:
    l06 = template_fields(LIBRARY.templates["L06"])  # settlement offer: no settlement data yet
    found = problems(facts(template_key="L06"), l06)
    assert "section settlement not supported yet" in found
    assert coverage(l06) == (["settlement"], [])


def test_scra_fields() -> None:
    fields = frozenset({"military.search_date", "military.status"})
    data, _, letter = build_from_facts(facts(), fields)
    assert data["military"] == {"search_date": "November 19, 2026", "status": "not on active duty"}
    assert letter is None  # no letter date in this template
    assert failing_fields(facts(scra_result="active_duty"), fields) == {"military.status"}


# ---------------------------------------------------------------- template field scan (D8)


def test_template_fields_come_from_the_source() -> None:
    assert "served_document" in template_fields(LIBRARY.templates["C18"])
    assert "served_document" not in L01 and "defendants" not in L01  # manifest over-lists
    assert {"case.number", "court.name", "account.invoices[].owed"} <= L01
    c02 = template_fields(LIBRARY.templates["C02"])
    assert "claim.principal" in c02  # read by the caption, missing from the manifest
    assert not any(f.startswith(("firm.", "client.", "doc.", "part.")) for f in c02)


def test_buildable_templates_from_the_builders_side() -> None:
    templates = LIBRARY.templates.items()
    ready = [key for key, part in templates if coverage(template_fields(part)) == ([], [])]
    assert ready == ["L01", "L02", "L03", "L04", "L15", "L18"]


# ---------------------------------------------------------------- dispute responses


DISPUTE = DisputeFacts(received_at=datetime(2026, 11, 20, 15, 0, tzinfo=UTC))
ENCLOSURES = {
    "enclosures": [
        {"document_id": "d1", "version": 1, "sha256": "a" * 64, "title": "Loan agreement"},
        {"document_id": "d2", "version": 1, "sha256": "b" * 64, "title": "Bill of sale"},
    ],
    "answer": "The balance  includes the charge-off amount only.",
}


def test_l02_builds_with_the_dispute_and_its_enclosures() -> None:
    l02 = template_fields(LIBRARY.templates["L02"])
    data, rules_used, _ = build_from_facts(
        facts(template_key="L02", dispute=DISPUTE, choices=ENCLOSURES, firm_name="Example Law"),
        l02,
    )
    assert data["dispute"] == {
        "received_date": "November 20, 2026",
        "enclosures": ["Loan agreement", "Bill of sale"],
        "response": "The balance includes the charge-off amount only.",
    }
    assert (data["letter"]["signer"], data["letter"]["signer_title"]) == ("Example Law", "")
    assert data["letter"]["mini_miranda_full"] is False  # P8: the short statement
    assert {"documents.letter.signer@v1", "documents.letter.mini_miranda@v1"} <= set(rules_used)
    parts = template_set(LIBRARY, "L02", "default")
    html = render_html(parts, data)
    assert "Bill of sale" in html and "November 20, 2026" in html


def test_dispute_fields_fail_by_name_when_missing() -> None:
    l02 = template_fields(LIBRARY.templates["L02"])
    found = failing_fields(facts(template_key="L02", firm_name="Example Law"), l02)
    assert {"dispute.received_date", "dispute.enclosures"} <= found  # no dispute at all
    no_enclosures = failing_fields(
        facts(template_key="L02", dispute=DISPUTE, firm_name="Example Law"), l02
    )
    assert no_enclosures == {"dispute.enclosures"}
    no_firm = failing_fields(facts(template_key="L02", dispute=DISPUTE, choices=ENCLOSURES), l02)
    assert no_firm == {"letter.signer", "letter.signer_title"}


def test_l18_needs_the_earlier_answered_dispute() -> None:
    l18 = template_fields(LIBRARY.templates["L18"])
    assert failing_fields(facts(template_key="L18", dispute=DISPUTE, firm_name="X"), l18) == {
        "dispute.previous_received_date", "dispute.previous_response_date",
    }  # fmt: skip
    earlier = DisputeFacts(
        received_at=DISPUTE.received_at,
        previous_received_at=datetime(2026, 8, 2, 14, 0, tzinfo=UTC),
        previous_response_at=datetime(2026, 8, 20, 14, 0, tzinfo=UTC),
    )
    data, _, _ = build_from_facts(facts(template_key="L18", dispute=earlier, firm_name="X"), l18)
    assert data["dispute"]["previous_received_date"] == "August 2, 2026"
    assert data["dispute"]["previous_response_date"] == "August 20, 2026"


def test_l01_returns_its_validation_end_date_for_the_build() -> None:
    extras: dict[str, Any] = {}
    build_from_facts(facts(), L01, extras)
    assert extras["validation_end_date"] == date(2027, 1, 2)


def test_pdf_dates_are_stamped_without_moving_bytes() -> None:
    from app.documents.pdf import stamp_pdf_dates

    pdf = b"<</CreationDate (D:20261126041402+00'00')\n/ModDate (D:20261126041402+00'00')>>"
    stamped = stamp_pdf_dates(pdf, AS_OF)
    assert (
        stamped
        == b"<</CreationDate (D:20261125150000+00'00')\n/ModDate (D:20261125150000+00'00')>>"
    )
    assert len(stamped) == len(pdf)


def test_pdf_dates_in_another_format_are_refused() -> None:
    from app.core.errors import ConfigurationError
    from app.documents.pdf import stamp_pdf_dates

    with pytest.raises(ConfigurationError, match="0 of 2"):
        stamp_pdf_dates(b"<</CreationDate (D:20261126041402Z)>>", AS_OF)


def test_chain_of_title_is_read_in_date_order() -> None:
    extra = {
        **facts().account_extra,
        "original_creditor": {"name": "Issuer Bank", "account_last_digits": "6440"},
        "chain_of_title": [
            {"name": "Second Buyer LLC", "date": "2024-05-01"},
            {"name": "First Buyer LLC", "date": "2023-01-01"},
        ],
    }
    data, _, _ = build_from_facts(facts(client_type="debt_buyer", account_extra=extra), L01)
    assert data["account"]["creditor_at_itemization"] == "Second Buyer LLC"
    clash = {
        **extra,
        "chain_of_title": [
            {"name": "A LLC", "date": "2024-05-01"},
            {"name": "B LLC", "date": "2024-05-01"},
        ],
    }
    assert "account.creditor_at_itemization" in failing_fields(
        facts(client_type="debt_buyer", account_extra=clash)
    )


def test_a_corrected_name_lifts_the_truncation_refusal() -> None:
    from types import SimpleNamespace

    from app.documents.case_data import _name_still_as_parsed

    parts = {"first": "CHRISTOPHER", "middle": "JONATHA", "last": "O'SULLIVAN", "suffix": ""}
    record = SimpleNamespace(parsed_data={"name_fills_field": True, "name": parts})
    assert _name_still_as_parsed(record, "CHRISTOPHER JONATHA O'SULLIVAN") is True
    assert _name_still_as_parsed(record, "CHRISTOPHER JONATHAN O'SULLIVAN") is False
    record.parsed_data["name_fills_field"] = False
    assert _name_still_as_parsed(record, "CHRISTOPHER JONATHA O'SULLIVAN") is False
