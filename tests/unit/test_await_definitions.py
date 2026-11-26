"""Static validation of `await` steps and events (decisions D35-D38), on the test-only playbook."""

from __future__ import annotations

from typing import Any

import pytest
import yaml

from app.lifecycle.definition import DEFAULT_REPORTER_ROLES, WorkflowSpec, validate_definition
from app.lifecycle.repository import DEFINITIONS_DIR
from app.rules.repository import read_rule_files
from tests.support.await_playbook import DEADLINE_RULE, TEST_RULE, playbook
from tests.support.intake_fixtures import RULES_DIR

RULE_KEYS = {r["rule_key"] for r in read_rule_files(RULES_DIR)} | {TEST_RULE["rule_key"]}


def problems(data: dict[str, Any], rule_keys: set[str] | None = RULE_KEYS) -> list[str]:
    return validate_definition(WorkflowSpec.model_validate(data), rule_keys=rule_keys)


def await_step(data: dict[str, Any]) -> dict[str, Any]:
    return next(s for s in data["stages"][0]["steps"] if s["kind"] == "await")


def test_the_test_playbook_and_the_real_one_are_valid() -> None:
    assert problems(playbook()) == []
    real = yaml.safe_load((DEFINITIONS_DIR / "collections_lifecycle.yaml").read_text())
    assert problems(real) == []


def test_an_await_naming_an_unknown_event_is_rejected() -> None:
    data = playbook()
    await_step(data)["events"].append("judgment_entered")
    await_step(data)["outcomes"]["judgment_entered"] = "end:answered"
    assert any("unknown event 'judgment_entered'" in p for p in problems(data))


def test_an_await_naming_an_unknown_rule_is_rejected() -> None:
    data = playbook()
    await_step(data)["deadline_rule"] = "litigation.answer_period"
    assert any("rule 'litigation.answer_period' is not in force" in p for p in problems(data))
    assert problems(playbook(), rule_keys=RULE_KEYS - {DEADLINE_RULE}) != []


def test_every_event_and_elapsed_must_be_mapped() -> None:
    data = playbook()
    del await_step(data)["outcomes"]["counterclaim_filed"]
    assert any("not handled: counterclaim_filed" in p for p in problems(data))
    data = playbook()
    del await_step(data)["outcomes"]["elapsed"]
    assert any("not handled: elapsed" in p for p in problems(data))
    data = playbook()
    await_step(data)["outcomes"]["service_completed"] = "end:answered"
    assert any("cannot return: service_completed" in p for p in problems(data))


def test_an_event_no_one_may_report_is_rejected() -> None:
    data = playbook()
    data["events"]["answer_filed"]["reported_by"] = []
    assert any("event answer_filed: no role may report it" in p for p in problems(data))
    data = playbook()
    data["events"]["answer_filed"]["reported_by"] = ["clerk"]
    assert any("unknown role 'clerk'" in p for p in problems(data))


def test_an_awaited_event_must_be_dated() -> None:
    data = playbook()
    data["events"]["answer_filed"]["dated"] = False
    assert any("'answer_filed' must be dated" in p for p in problems(data))


def test_an_await_needs_events_and_its_fields() -> None:
    data = playbook()
    await_step(data)["events"] = []
    assert any("needs at least one event" in p for p in problems(data))
    data = playbook()
    del await_step(data)["deadline_rule"]
    assert any("needs `deadline_rule`" in p for p in problems(data))
    data = playbook()
    data["stages"][0]["steps"][0]["events"] = ["answer_filed"]  # on an approval step
    assert any("`events` does not belong on a approval step" in p for p in problems(data))


def test_events_without_holds_and_unknown_holds() -> None:
    assert playbook()["events"]["answer_filed"].get("hold") is None  # valid without a hold
    data = playbook()
    data["events"]["answer_filed"]["hold"] = "no_such_hold"
    assert any("unknown hold 'no_such_hold'" in p for p in problems(data))


def test_stored_definitions_without_reported_by_still_parse() -> None:
    data = playbook()
    del data["events"]["service_completed"]["reported_by"]
    spec = WorkflowSpec.model_validate(data)
    assert spec.events["service_completed"].reported_by == list(DEFAULT_REPORTER_ROLES)


@pytest.mark.parametrize("field", ["needs_verification", "dated", "reported_by", "hold"])
def test_event_fields_are_declared_on_the_real_playbook(field: str) -> None:
    real = yaml.safe_load((DEFINITIONS_DIR / "collections_lifecycle.yaml").read_text())
    for name, event in real["events"].items():
        assert field in event or field == "dated", (name, field)
