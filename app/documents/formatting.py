"""Values as the templates expect them, and the business-day arithmetic notices need.

Templates receive amounts and dates PRE-FORMATTED ("$4,662.07", "November 16, 2026"), as the
case-data schema requires. Business days exclude Saturdays, Sundays and the federal legal public
holidays of 5 U.S.C. 6103(a) (with their observed weekdays) - the days Regulation F excludes when
a debt collector assumes when a consumer received a notice (12 CFR 1006.34(b)(5)).
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from functools import cache
from zoneinfo import ZoneInfo

import holidays

# The firm is in Ohio: a letter's date is the firm's local date.
FIRM_TIMEZONE = ZoneInfo("America/New_York")


def firm_date(moment: datetime) -> date:
    return moment.astimezone(FIRM_TIMEZONE).date()


def money(amount: Decimal) -> str:
    """Decimal('4662.07') -> '$4,662.07'; negative amounts are not formatted (callers decide)."""
    if amount < 0:
        raise ValueError("money() formats non-negative amounts only")
    return f"${amount.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP):,}"


def long_date(value: date) -> str:
    """date(2026, 11, 6) -> 'November 6, 2026'."""
    return f"{value:%B} {value.day}, {value.year}"


def zip_code(value: str) -> str:
    """'071858231' -> '07185-8231'; 5-digit and already-formatted ZIPs are kept."""
    digits = value.replace("-", "").strip()
    return f"{digits[:5]}-{digits[5:]}" if len(digits) == 9 and digits.isdigit() else value.strip()


@cache
def _federal_holidays(year: int) -> frozenset[date]:
    return frozenset(holidays.US(years=year))


def is_business_day(value: date) -> bool:
    return value.weekday() < 5 and value not in _federal_holidays(value.year)


def add_business_days(start: date, days: int) -> date:
    """The date `days` business days after `start` (start itself is not counted)."""
    current = start
    remaining = days
    while remaining > 0:
        current += timedelta(days=1)
        if is_business_day(current):
            remaining -= 1
    return current
