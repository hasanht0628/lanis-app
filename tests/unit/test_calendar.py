"""Deadline math (app/lifecycle/calendar.py): counting, calendars, versions, the shipped rules."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from app.lifecycle.calendar import Calendar, CountingError, CountingRule, due_date
from app.rules.repository import read_rule_files
from tests.support.intake_fixtures import RULES_DIR

SPECS = {s["rule_key"]: s for s in read_rule_files(RULES_DIR)}
NY = "America/New_York"
FEDERAL = Calendar.from_parameters(
    "calendar.us_federal_holidays",
    "calendar.us_federal_holidays@v1",
    SPECS["calendar.us_federal_holidays"]["parameters"],
)


def rule(**params: Any) -> CountingRule:
    base = {
        "count": [{"days": 10, "unit": "calendar_days"}],
        "start_day": "excluded",
        "roll_forward": "none",
        "takes_effect": "end_of_day",
    }
    return CountingRule.from_parameters("test@v1", {**base, **params})


def court(years: dict[str, list[str]], ref: str = "calendar.test_court@v1") -> Calendar:
    return Calendar.from_parameters(
        "calendar.test_court",
        ref,
        {
            "kind": "court",
            "weekend": ["saturday", "sunday"],
            "years": {y: [{"date": d} for d in ds] for y, ds in years.items()},
        },
    )


def at(day: str, hour: int = 15) -> datetime:
    return datetime.fromisoformat(f"{day}T{hour:02d}:00:00+00:00")


# ---------------------------------------------------------------- counting


def test_start_day_excluded_or_included() -> None:
    assert due_date(at("2026-11-02"), rule(), NY).due_date == date(2026, 11, 12)
    assert due_date(at("2026-11-02"), rule(start_day="included"), NY).due_date == date(2026, 11, 11)


def test_business_days_skip_weekends_and_holidays() -> None:
    five = rule(count=[{"days": 5, "unit": "business_days"}],
                calendar="calendar.us_federal_holidays")  # fmt: skip
    # Wed Nov 25 2026: Thanksgiving (26th) and the weekend are skipped -> Thu Dec 3.
    assert due_date(at("2026-11-25"), five, NY, FEDERAL).due_date == date(2026, 12, 3)
    # Included start day: Wednesday itself counts as day 1.
    included = rule(count=[{"days": 5, "unit": "business_days"}], start_day="included",
                    calendar="calendar.us_federal_holidays")  # fmt: skip
    assert due_date(at("2026-11-25"), included, NY, FEDERAL).due_date == date(2026, 12, 2)


def test_reg_f_validation_end_is_unchanged() -> None:
    period = CountingRule.from_parameters(
        "lifecycle.validation.period_end@v1",
        SPECS["lifecycle.validation.period_end"]["parameters"],
    )
    found = due_date(at("2026-11-25"), period, NY, FEDERAL)
    assert found.due_date == date(2027, 1, 2)  # as the builder printed before this change
    assert any("5 business days" in line for line in found.explanation)


def test_roll_forward_to_the_next_open_day() -> None:
    rolls = rule(roll_forward="next_open_day", calendar="calendar.test_court")
    calendar = court({"2026": ["2026-11-26"], "2027": []})
    # Nov 4 + 10 = Sat Nov 14 -> Mon Nov 16
    assert due_date(at("2026-11-04"), rolls, NY, calendar).due_date == date(2026, 11, 16)
    # Nov 16 + 10 = Thu Nov 26, a closed day -> Fri Nov 27
    assert due_date(at("2026-11-16"), rolls, NY, calendar).due_date == date(2026, 11, 27)
    # No roll when the day is open; none when the rule says none.
    assert due_date(at("2026-11-02"), rolls, NY, calendar).due_date == date(2026, 11, 12)
    assert due_date(at("2026-11-04"), rule(), NY).due_date == date(2026, 11, 14)


def test_mail_service_extra_days() -> None:
    mailed = rule(mail_service_extra_days=3)
    assert due_date(at("2026-11-02"), mailed, NY, by_mail=True).due_date == date(2026, 11, 15)
    assert due_date(at("2026-11-02"), mailed, NY, by_mail=False).due_date == date(2026, 11, 12)


def test_the_time_zone_decides_day_zero_and_the_moment() -> None:
    late_evening = datetime(2026, 11, 26, 3, 30, tzinfo=UTC)  # 22:30 on Nov 25 in New York
    found = due_date(late_evening, rule(), NY)
    assert found.due_date == date(2026, 12, 5)  # counted from Nov 25, not Nov 26
    zone = ZoneInfo(NY)
    assert found.due_at == datetime(2026, 12, 6, 0, 0, tzinfo=zone)  # end of Dec 5 locally
    starts = due_date(late_evening, rule(takes_effect="start_of_day"), NY)
    assert starts.due_at == datetime(2026, 12, 5, 0, 0, tzinfo=zone)


def test_year_boundaries_need_every_year_in_the_calendar() -> None:
    five = rule(count=[{"days": 5, "unit": "business_days"}],
                calendar="calendar.us_federal_holidays")  # fmt: skip
    # Dec 2027 into Jan 2028: 2028 is not listed -> refuse, never guess.
    with pytest.raises(CountingError, match="no closed dates for 2028"):
        due_date(at("2027-12-28"), five, NY, FEDERAL)
    # Calendar days cross years without needing a calendar.
    assert due_date(at("2027-12-28"), rule(), NY).due_date == date(2028, 1, 7)


def test_calendar_versions_are_recorded_and_change_the_result() -> None:
    rolls = rule(roll_forward="next_open_day", calendar="calendar.test_court")
    v1 = court({"2026": []}, "calendar.test_court@v1")
    v2 = court({"2026": ["2026-11-12"]}, "calendar.test_court@v2")  # a new closure
    first = due_date(at("2026-11-02"), rolls, NY, v1, rule_ref="test@v1")
    second = due_date(at("2026-11-02"), rolls, NY, v2, rule_ref="test@v1")
    assert (first.due_date, second.due_date) == (date(2026, 11, 12), date(2026, 11, 13))
    assert (first.inputs["calendar"], second.inputs["calendar"]) == (v1.ref, v2.ref)
    assert first.inputs["rule"] == "test@v1" and first.inputs["due_date"] == "2026-11-12"
    assert any("calendar.test_court@v2" in line for line in second.explanation)


def test_same_inputs_same_result() -> None:
    args = (at("2026-11-25"), rule(), NY)
    assert due_date(*args) == due_date(*args)


# ---------------------------------------------------------------- bad rules / calendars


@pytest.mark.parametrize(
    ("params", "message"),
    [
        ({"count": []}, "non-empty"),
        ({"count": [{"days": 5, "unit": "weeks"}]}, "unit"),
        ({"count": [{"days": -1, "unit": "calendar_days"}]}, "days >= 0"),
        ({"start_day": "sometimes"}, "start_day"),
        ({"roll_forward": "yes"}, "roll_forward"),
        ({"takes_effect": "noon"}, "takes_effect"),
        ({"mail_service_extra_days": -3}, "mail_service_extra_days"),
        ({"count": [{"days": 5, "unit": "court_days"}]}, "need a calendar"),
        ({"roll_forward": "next_open_day"}, "need a calendar"),
    ],
)
def test_bad_counting_rules_are_refused(params: dict[str, Any], message: str) -> None:
    with pytest.raises(CountingError, match=message):
        rule(**params)


def test_court_days_need_a_court_calendar() -> None:
    courts = rule(
        count=[{"days": 5, "unit": "court_days"}], calendar="calendar.us_federal_holidays"
    )
    with pytest.raises(CountingError, match="need a court calendar"):
        due_date(at("2026-11-02"), courts, NY, FEDERAL)
    with pytest.raises(CountingError, match="needs calendar"):
        due_date(at("2026-11-02"), courts, NY, None)


def test_bad_calendars_are_refused() -> None:
    with pytest.raises(CountingError, match="kind"):
        Calendar.from_parameters("calendar.x", "calendar.x@v1", {"kind": "holiday"})
    with pytest.raises(CountingError, match="listed under another year"):
        court({"2026": ["2027-01-01"]})


# ---------------------------------------------------------------- the shipped rules


def test_every_shipped_counting_rule_parses() -> None:
    counted = [k for k, s in SPECS.items() if "count" in s.get("parameters", {})]
    assert sorted(counted) == [
        "lifecycle.suit.earliest_after_notice", "lifecycle.validation.period_end",
        "litigation.answer_period", "litigation.filing_confirmation", "litigation.judgment_wait",
        "litigation.reply_to_counterclaim", "litigation.service_deadline",
    ]  # fmt: skip
    for key in counted:
        CountingRule.from_parameters(key, SPECS[key]["parameters"])
        assert SPECS[key]["parameters"]["needs_attorney_confirmation"] is True
        assert SPECS[key]["parameters"]["source"]
    assert SPECS["calendar.us_federal_holidays"]["parameters"]["needs_attorney_confirmation"]
    assert sorted(FEDERAL.closed) == [2026, 2027] and len(FEDERAL.closed[2026]) == 11
    ohio = Calendar.from_parameters(
        "calendar.oh_courts", "calendar.oh_courts@v1", SPECS["calendar.oh_courts"]["parameters"]
    )
    assert ohio.kind == "court" and sorted(ohio.closed) == [2026, 2027]


def test_the_best_guess_litigation_deadlines() -> None:
    """D52 best guesses: Civ.R. 12(A) 28 days, Civ.R. 6(A) / R.C. 1.14 roll-forward, 3 mail days."""
    ohio = Calendar.from_parameters(
        "calendar.oh_courts", "calendar.oh_courts@v1", SPECS["calendar.oh_courts"]["parameters"]
    )
    answer = CountingRule.from_parameters(
        "litigation.answer_period", SPECS["litigation.answer_period"]["parameters"]
    )
    reply = CountingRule.from_parameters(
        "litigation.reply_to_counterclaim", SPECS["litigation.reply_to_counterclaim"]["parameters"]
    )
    assert due_date(at("2026-11-02"), answer, NY, ohio).due_date == date(2026, 11, 30)
    assert due_date(at("2026-10-29"), answer, NY, ohio).due_date == date(
        2026, 11, 27
    )  # Thanksgiving
    assert due_date(at("2026-10-29"), reply, NY, ohio, by_mail=True).due_date == date(2026, 11, 30)
    assert due_date(at("2026-10-29"), reply, NY, ohio, by_mail=False).due_date == date(2026, 11, 27)


def test_the_pre_suit_wait_keeps_its_due_date() -> None:
    """Today's rule was `mailed_at + 45 x 24h`; the new count gives the same Ohio date (D31),
    taking effect at the start of that day instead of at the mailing time of day."""
    suit = CountingRule.from_parameters(
        "lifecycle.suit.earliest_after_notice@v2",
        SPECS["lifecycle.suit.earliest_after_notice"]["parameters"],
    )
    zone = ZoneInfo(NY)
    for mailed in (at("2026-11-25", 15), at("2026-11-26", 3), at("2026-06-01", 12),
                   at("2027-02-10", 20)):  # fmt: skip
        found = due_date(mailed, suit, NY)
        before = (mailed + timedelta(days=45)).astimezone(zone).date()
        assert found.due_date == before, mailed
        assert found.due_at == datetime.combine(before, datetime.min.time(), zone)
