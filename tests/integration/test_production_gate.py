# ruff: noqa: F811
"""The production gate (D52) against a real database and the real playbook: outside local/test
an unconfirmed rule is refused by name and the case escalates; in test it is allowed."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app.rules import repository
from app.rules.repository import UnconfirmedRuleError, load_rule_set
from tests.integration.test_lifecycle import (  # noqa: F401 - fixtures
    env,
    start,
    temporal,
    until,
)
from tests.support.scratch_db import run_script

pytestmark = pytest.mark.integration
GUESSED = "lifecycle.scrub.scra_max_age_pre_demand@v1"


async def test_unconfirmed_rules_are_refused_only_when_enforced(env: dict[str, Any]) -> None:
    async with env["db"].session() as session:
        allowed = await load_rule_set(session)  # test environment: the gate is off
        enforced = await load_rule_set(session, enforce_confirmation=True)
    assert allowed.get("litigation.answer_period").parameters["count"]  # type: ignore[union-attr]
    with pytest.raises(UnconfirmedRuleError, match=r"litigation\.answer_period@v1 is marked"):
        _ = enforced.get("litigation.answer_period").parameters["count"]  # type: ignore[union-attr]
    with pytest.raises(UnconfirmedRuleError, match=r"calendar\.oh_courts@v1 is marked"):
        _ = enforced.get("calendar.oh_courts").parameters["years"]  # type: ignore[union-attr]
    with pytest.raises(
        UnconfirmedRuleError, match=r"intake\.suit_minimum@v1 is marked placeholder"
    ):
        _ = enforced.get("intake.suit_minimum").parameters["min_balance"]  # type: ignore[union-attr]
    # Confirmed rules are untouched.
    approval = enforced.get("lifecycle.approval.pre_demand")
    assert approval is not None and approval.parameters["approver_roles"] == ["attorney"]


async def test_the_approvals_queue_reads_roles_while_the_gate_is_on(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The queue only lists who may approve. An unconfirmed rule must not 500 that read."""
    from app.queries.approvals import _approver_roles

    monkeypatch.setattr(repository, "confirmation_enforced", lambda: True)
    async with env["db"].session() as session:
        roles = await _approver_roles(session)
    assert roles["lifecycle.approval.pre_demand"] == ["attorney"]
    assert roles["documents.approval.classes"] == []


async def test_a_case_escalates_naming_the_refused_rule(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(repository, "confirmation_enforced", lambda: True)  # production-like
    handle, _ = await start(env, "SYN-00002")
    progress = await until(handle, lambda p: p.state == "escalated")
    reason = progress.escalation_reason or ""
    assert "scra_freshness: failed" in reason
    assert f"{GUESSED} is marked needs_attorney_confirmation" in reason
    await handle.terminate("test done")


async def test_rules_status_lists_every_guess_with_its_for_yale_item(env: dict[str, Any]) -> None:
    shown = await asyncio.to_thread(run_script, env["name"], "scripts/rules_status.py")
    assert shown.returncode == 0, shown.stderr
    out = shown.stdout
    for line in (
        "litigation.answer_period@v1",
        "litigation.reply_to_counterclaim@v1",
        "calendar.oh_courts@v1",
        "intake.suit_minimum@v1",
        "state:OH@v1",
        "client:default@v1",
    ):
        assert line in out, line
    assert "O16, O32" in out and "placeholder" in out
    # 41 rules and calendars + 16 settings files (15 clients + the Ohio constants)
    assert "57 of 80 rules, calendars and settings in force need attorney confirmation" in out
    assert "courts.directory@v1" in out and "litigation.scra_freshness@v1" in out
