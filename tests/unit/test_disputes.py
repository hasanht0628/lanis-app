"""Dispute classification (app/services/disputes.classify): pure, from the disputes.* rules."""

from __future__ import annotations

import itertools
from datetime import date
from uuid import uuid4

import pytest

from app.core.errors import ConfigurationError, PermanentBusinessError
from app.rules.repository import read_rule_files
from app.services.disputes import RULES, Dispute, classify
from tests.support.intake_fixtures import RULES_DIR

PARAMS = {r["rule_key"]: r["parameters"] for r in read_rule_files(RULES_DIR)}
DISPUTE_RULES = {k: PARAMS[k] for k in RULES}
END = date(2027, 1, 2)  # the validation end date printed on the mailed L01


def dispute(kind: str = "dispute_received", channel: str = "mail", day: date = END) -> Dispute:
    return Dispute(uuid4(), kind, day, channel, verified=True)


def run(
    d: Dispute, *, end: date | None = END, cease: bool = False, before: list[str] | None = None
):  # type: ignore[no-untyped-def]
    return classify(d, DISPUTE_RULES, validation_end=end, cease_on_file=cease,
                    answered_before=before or [])  # fmt: skip


# ---------------------------------------------------------------- timely / written


@pytest.mark.parametrize(
    ("channel", "day", "end", "written", "timely", "hold"),
    [
        ("mail", END, END, True, True, "dispute_pending"),  # on the last day: timely
        ("email", date(2026, 12, 1), END, True, True, "dispute_pending"),
        ("portal", date(2027, 1, 3), END, True, False, "dispute"),  # a day late
        ("phone", date(2026, 12, 1), END, False, False, "dispute"),  # oral, in time
        ("in_person", date(2027, 2, 1), END, False, False, "dispute"),  # oral and late
        ("fax", date(2030, 1, 1), None, True, True, "dispute_pending"),  # no stored end: D48
        ("phone", date(2026, 12, 1), None, False, False, "dispute"),  # unknown end, but oral
    ],
)
def test_timely_and_written(
    channel: str, day: date, end: date | None, written: bool, timely: bool, hold: str
) -> None:
    found = run(dispute(channel=channel, day=day), end=end)
    assert (found.written, found.timely, found.hold) == (written, timely, hold)
    assert found.reasons  # every classification explains itself
    if end is None:  # the audit line has to match the flag (oral is not "treated as timely")
        text = "treated as timely" if timely else "not timely"
        assert any(text in reason for reason in found.reasons)


def test_an_unknown_channel_is_refused() -> None:
    with pytest.raises(PermanentBusinessError, match="channel"):
        run(dispute(channel="carrier_pigeon"))


def test_a_missing_rule_is_refused() -> None:
    with pytest.raises(ConfigurationError, match=r"disputes\.timely"):
        classify(dispute(), {k: v for k, v in DISPUTE_RULES.items() if k != "disputes.timely"},
                 validation_end=END, cease_on_file=False, answered_before=[])  # fmt: skip


# ---------------------------------------------------------------- which response


@pytest.mark.parametrize(
    ("kind", "cease", "before", "allowed", "template", "attorney", "duplicate"),
    [
        ("dispute_received", False, [], ("L02",), "L02", True, False),
        ("dispute_received", True, [], ("L04",), "L04", True, False),
        ("dispute_received", False, ["L02"], ("L18", "L02"), "L02", True, True),
        ("dispute_received", False, ["L04"], ("L18", "L02"), "L02", True, True),
        (
            "dispute_received",
            False,
            ["L03"],
            ("L02",),
            "L02",
            True,
            False,
        ),  # L03 is no verification
        ("dispute_received", True, ["L02"], ("L04",), "L04", True, False),  # cease wins
        ("original_creditor_request", False, [], ("L03",), "L03", False, False),
        ("original_creditor_request", True, ["L02"], ("L03",), "L03", False, False),
    ],
)
def test_the_response(
    kind: str, cease: bool, before: list[str], allowed: tuple[str, ...], template: str,
    attorney: bool, duplicate: bool,
) -> None:  # fmt: skip
    found = run(dispute(kind=kind), cease=cease, before=before)
    assert found.allowed == allowed
    assert (found.template, found.attorney, found.possible_duplicate) == (
        template, attorney, duplicate,
    )  # fmt: skip


def test_every_combination_is_classified() -> None:
    """timely/late x written/oral x duplicate x original-creditor request x cease on file."""
    seen = set()
    for kind, channel, day, cease, before in itertools.product(
        ("dispute_received", "original_creditor_request"),
        ("mail", "phone"),
        (date(2026, 12, 1), date(2027, 2, 1)),
        (False, True),
        ([], ["L02"]),
    ):
        found = run(dispute(kind=kind, channel=channel, day=day), cease=cease, before=before)
        assert found.timely == (channel == "mail" and day <= END)
        assert found.hold == ("dispute_pending" if found.timely else "dispute")
        assert found.template in found.allowed
        if kind == "original_creditor_request":
            assert found.allowed == ("L03",) and not found.attorney
        elif cease:
            assert found.allowed == ("L04",)
        elif before:
            assert found.possible_duplicate and "L18" in found.allowed
        else:
            assert found.allowed == ("L02",)
        seen.add((found.hold, found.allowed))
    assert len(seen) == 8  # 2 holds x 4 kinds of answer


def test_the_dispute_rules_are_marked_for_attorney_confirmation() -> None:
    for key in RULES:
        assert PARAMS[key]["needs_attorney_confirmation"] is True
        assert PARAMS[key]["source"]
    for key in ("documents.letter.signer", "documents.letter.mini_miranda", "documents.delivery"):
        assert PARAMS[key]["needs_attorney_confirmation"] is True
    assert PARAMS["lifecycle.suit.earliest_after_notice"]["from_event"] == [
        "validation_notice.mailed", "dispute_response.mailed",
    ]  # D43: the pre-suit clock restarts after a dispute response  # fmt: skip
