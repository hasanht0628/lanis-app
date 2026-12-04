"""An await counts to the end of the due date. An earliest-date rule cannot be one."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.core.errors import ConfigurationError
from app.lifecycle.calendar import CountingRule
from app.services.deadlines import _on_or_after_start, _require_await_deadline


def _rule(takes_effect: str) -> CountingRule:
    return CountingRule.from_parameters(
        "test.answer_period@v1",
        {
            "count": [{"days": 28, "unit": "calendar_days"}],
            "start_day": "excluded",
            "roll_forward": "none",
            "takes_effect": takes_effect,
        },
    )


def test_an_await_deadline_must_run_out_at_the_end_of_the_day() -> None:
    _require_await_deadline(_rule("end_of_day"), "test.answer_period@v1")
    with pytest.raises(ConfigurationError, match="end of the due date"):
        _require_await_deadline(_rule("start_of_day"), "test.answer_period@v1")


def test_an_event_dated_before_the_counting_start_is_not_late() -> None:
    deadline = SimpleNamespace(
        calculation_inputs={"start": "2026-11-20T15:00:00+00:00"},
        jurisdiction_timezone="America/New_York",
    )
    before = datetime(2026, 10, 1, 4, 0, tzinfo=UTC)  # midnight Oct 1 in Ohio
    same_day = datetime(2026, 11, 20, 5, 0, tzinfo=UTC)  # midnight Nov 20 in Ohio
    assert not _on_or_after_start(deadline, before)  # type: ignore[arg-type]
    assert _on_or_after_start(deadline, same_day)  # type: ignore[arg-type]
    assert _on_or_after_start(  # type: ignore[arg-type]
        SimpleNamespace(calculation_inputs={}, jurisdiction_timezone="America/New_York"), before
    )
