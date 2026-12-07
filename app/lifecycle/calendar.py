"""Deadline math: one deterministic function for every date the system counts.

    due_date(start, rule, timezone, calendar) -> DueDate(due_date, due_at, explanation, inputs)

HOW to count is rule data (`policy_rules`, `deadline_check` rules), never code:

    count:            one or more counts applied in order, e.g. [{days: 5, unit: business_days},
                      {days: 30, unit: calendar_days}]; unit = calendar_days | business_days |
                      court_days | calendar_months (the same day N months later, or that
                      month's last day)
    start_day:        excluded (day 0 is the start date; the first count starts the day after) |
                      included (the start date is day 1 when it counts)
    roll_forward:     none | next_open_day (a due date on a weekend / holiday moves to the next
                      open day of the calendar)
    mail_service_extra_days: calendar days added when the start was service by mail
    takes_effect:     start_of_day (an "earliest" date: allowed from the moment the day begins) |
                      end_of_day (a deadline: runs out when the due day ends)
    calendar:         the holiday calendar rule key (business / court days, roll-forward); not
                      needed for plain calendar days without roll-forward

Holiday calendars are versioned rules too (`rules/calendars.yaml`, keys `calendar.*`): which
weekdays are weekends, the closed dates per year, and whether they are business or court days.
A count that needs a year the calendar does not list fails - nothing is guessed.

Every result carries an explanation and the exact inputs, so a stored deadline can always be
explained and re-computed (decision D39). Pure: no I/O, no clock.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

Unit = Literal["calendar_days", "business_days", "court_days", "calendar_months"]
UNITS: tuple[str, ...] = ("calendar_days", "business_days", "court_days", "calendar_months")
CALENDAR_KIND = {"business_days": "business", "court_days": "court"}
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


class CountingError(ValueError):
    """A rule or calendar cannot count this date (bad data, or a year with no holiday list)."""


@dataclass(frozen=True)
class Calendar:
    key: str  # e.g. calendar.us_federal_holidays
    ref: str  # versioned, e.g. calendar.us_federal_holidays@v1
    kind: Literal["business", "court"]
    weekend: frozenset[int]  # date.weekday() numbers
    closed: Mapping[int, frozenset[date]]  # year -> closed dates

    @classmethod
    def from_parameters(cls, key: str, ref: str, params: Mapping[str, Any]) -> Calendar:
        kind = params.get("kind")
        if kind not in ("business", "court"):
            raise CountingError(f"{ref}: kind must be business or court")
        try:
            weekend = frozenset(WEEKDAYS.index(d) for d in params.get("weekend", []))
            closed = {
                int(year): frozenset(date.fromisoformat(str(day["date"])) for day in days)
                for year, days in (params.get("years") or {}).items()
            }
        except (ValueError, KeyError, TypeError) as exc:
            raise CountingError(f"{ref}: bad calendar data ({exc})") from None
        for year, days in closed.items():
            if any(d.year != year for d in days):
                raise CountingError(f"{ref}: a {year} date is listed under another year")
        return cls(key=key, ref=ref, kind=kind, weekend=weekend, closed=closed)

    def require_year(self, year: int) -> None:
        if year not in self.closed:
            raise CountingError(f"{self.ref} has no closed dates for {year}")

    def is_open(self, day: date) -> bool:
        self.require_year(day.year)
        return day.weekday() not in self.weekend and day not in self.closed[day.year]


@dataclass(frozen=True)
class Count:
    days: int
    unit: Unit


@dataclass(frozen=True)
class CountingRule:
    counts: tuple[Count, ...]
    start_day: Literal["excluded", "included"]
    roll_forward: Literal["none", "next_open_day"]
    takes_effect: Literal["start_of_day", "end_of_day"]
    mail_service_extra_days: int = 0
    calendar: str | None = None

    @classmethod
    def from_parameters(cls, ref: str, params: Mapping[str, Any]) -> CountingRule:
        raw = params.get("count")
        if not isinstance(raw, list) or not raw:
            raise CountingError(f"{ref}: `count` must be a non-empty list")
        counts = []
        for item in raw:
            unit, days = item.get("unit"), item.get("days")
            if unit not in UNITS or not isinstance(days, int) or days < 0:
                raise CountingError(f"{ref}: each count needs days >= 0 and a unit {UNITS}")
            counts.append(Count(days=days, unit=unit))
        choices = {
            "start_day": ("excluded", "included"),
            "roll_forward": ("none", "next_open_day"),
            "takes_effect": ("start_of_day", "end_of_day"),
        }
        for name, allowed in choices.items():
            if params.get(name) not in allowed:
                raise CountingError(f"{ref}: {name} must be one of {allowed}")
        extra = params.get("mail_service_extra_days", 0)
        if not isinstance(extra, int) or extra < 0:
            raise CountingError(f"{ref}: mail_service_extra_days must be a whole number >= 0")
        rule = cls(
            counts=tuple(counts),
            start_day=params["start_day"],
            roll_forward=params["roll_forward"],
            takes_effect=params["takes_effect"],
            mail_service_extra_days=extra,
            calendar=params.get("calendar"),
        )
        if rule.needs_calendar and not rule.calendar:
            raise CountingError(f"{ref}: business / court days or roll-forward need a calendar")
        return rule

    @property
    def needs_calendar(self) -> bool:
        return self.roll_forward != "none" or any(c.unit != "calendar_days" for c in self.counts)


@dataclass(frozen=True)
class DueDate:
    due_date: date
    due_at: datetime  # when it takes effect / runs out (timezone-aware)
    timezone: str
    explanation: tuple[str, ...]
    inputs: dict[str, Any] = field(default_factory=dict)


def due_date(
    start: datetime,
    rule: CountingRule,
    timezone: str,
    calendar: Calendar | None = None,
    *,
    by_mail: bool = False,
    rule_ref: str = "",
    start_label: str = "start",
) -> DueDate:
    """The due date of `rule` counted from `start` in `timezone`, with its explanation."""
    if start.tzinfo is None:
        raise CountingError("start must be timezone-aware")
    if rule.needs_calendar:
        if calendar is None or calendar.key != rule.calendar:
            raise CountingError(f"{rule_ref or 'rule'} needs calendar {rule.calendar}")
        for count in rule.counts:
            wanted = CALENDAR_KIND.get(count.unit)
            if wanted and calendar.kind != wanted:
                raise CountingError(f"{count.unit} need a {wanted} calendar, not {calendar.ref}")
    zone = ZoneInfo(timezone)
    day0 = start.astimezone(zone).date()
    lines = [f"{start_label}: {start.astimezone(zone).isoformat()} {timezone} -> day 0 = {day0}"]
    current = day0
    for index, count in enumerate(rule.counts):
        included = index == 0 and rule.start_day == "included"
        before = current
        current = _count(current, count, calendar, included=included)
        how = "start day included" if included else "start day excluded"
        lines.append(f"count {count.days} {count.unit.replace('_', ' ')} from {before} ({how})"
                     f" -> {current}")  # fmt: skip
    if by_mail and rule.mail_service_extra_days:
        before = current
        current += timedelta(days=rule.mail_service_extra_days)
        lines.append(
            f"+{rule.mail_service_extra_days} days for service by mail: {before} -> {current}"
        )
    if rule.roll_forward == "next_open_day":
        assert calendar is not None
        before = current
        while not calendar.is_open(current):
            current += timedelta(days=1)
        lines.append(
            f"roll forward to the next open day ({calendar.ref}): {before} -> {current}"
            if current != before
            else f"no roll forward needed: {current} is open ({calendar.ref})"
        )
    else:
        lines.append("roll forward: none")
    if rule.takes_effect == "start_of_day":
        due_at = datetime.combine(current, time.min, zone)
        lines.append(f"takes effect at the start of {current} {timezone} ({_utc(due_at)})")
    else:
        due_at = datetime.combine(current + timedelta(days=1), time.min, zone)
        lines.append(f"runs out at the end of {current} {timezone} ({_utc(due_at)})")
    if rule_ref:
        lines.append(f"rule {rule_ref}" + (f", calendar {calendar.ref}" if calendar else ""))
    inputs = {
        "start": start.isoformat(),
        "timezone": timezone,
        "by_mail": by_mail,
        "rule": rule_ref,
        "calendar": calendar.ref if calendar else None,
        "counts": [{"days": c.days, "unit": c.unit} for c in rule.counts],
        "start_day": rule.start_day,
        "roll_forward": rule.roll_forward,
        "takes_effect": rule.takes_effect,
        "mail_service_extra_days": rule.mail_service_extra_days,
        "due_date": current.isoformat(),
    }
    return DueDate(current, due_at, timezone, tuple(lines), inputs)


def _count(start: date, count: Count, calendar: Calendar | None, *, included: bool) -> date:
    if count.unit == "calendar_months":  # the same day N months later (the month's last day
        months = start.month - 1 + count.days  # if it has no such day); `days` holds N
        year, month = start.year + months // 12, months % 12 + 1
        last = (date(year + month // 12, month % 12 + 1, 1) - timedelta(days=1)).day
        return date(year, month, min(start.day, last))
    if count.unit == "calendar_days":
        return start + timedelta(days=count.days - 1 if included and count.days else count.days)
    assert calendar is not None
    current, counted = start, 0
    if included and count.days and calendar.is_open(current):
        counted = 1
    while counted < count.days:
        current += timedelta(days=1)
        if calendar.is_open(current):
            counted += 1
    return current


def _utc(moment: datetime) -> str:
    return moment.astimezone(ZoneInfo("UTC")).isoformat()
