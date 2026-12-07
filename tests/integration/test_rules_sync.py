"""Rule versioning in policy_rules: edits create new versions; history is never edited."""

from __future__ import annotations

import asyncio
import copy
from collections.abc import AsyncIterator

import asyncpg
import pytest
from pydantic import SecretStr

from app.core.config import DatabaseSettings
from app.db.session import Database
from app.rules.repository import (
    RuleSyncError,
    load_rule_set,
    read_rule_file,
    read_rule_files,
    sync_rules,
)
from tests.support.intake_fixtures import RULES_DIR, RULES_FILE
from tests.support.scratch_db import (
    ScratchDatabases,
    app_dsn,
    app_sqlalchemy_url,
    run_alembic,
    run_script,
)

pytestmark = pytest.mark.integration
CALENDAR = "calendar.us_federal_holidays"


@pytest.fixture
async def rules_db(scratch: ScratchDatabases) -> AsyncIterator[tuple[Database, str]]:
    name = await scratch.create("rules")
    await asyncio.to_thread(run_alembic, name, "upgrade", "head")
    db = Database(DatabaseSettings(url=SecretStr(app_sqlalchemy_url(name))))
    yield db, name
    await db.dispose()


async def sync(db: Database, specs: list[dict], *, full: bool = True) -> object:  # type: ignore[type-arg]
    async with db.session() as session:
        report = await sync_rules(session, specs, source="test", retire_missing=full)
        await session.commit()
    return report


async def test_edit_creates_a_new_version_and_retires_the_old(
    rules_db: tuple[Database, str],
) -> None:
    db, name = rules_db
    specs = read_rule_files(RULES_DIR)

    first = await sync(db, specs)
    assert len(first.created) == 27  # type: ignore[attr-defined]
    again = await sync(db, specs)
    assert again.created == [] and len(again.unchanged) == 27  # type: ignore[attr-defined]

    edited = copy.deepcopy(specs)
    minimum = next(s for s in edited if s["rule_key"] == "intake.suit_minimum")
    minimum["parameters"]["min_balance"] = "400.00"
    report = await sync(db, edited)
    assert report.created == ["intake.suit_minimum@v2 (test)"]  # type: ignore[attr-defined]
    assert report.retired == ["intake.suit_minimum@v1"]  # type: ignore[attr-defined]

    async with db.session() as session:
        rules = await load_rule_set(session)
    assert rules.get("intake.suit_minimum").parameters["min_balance"] == "400.00"  # type: ignore[union-attr]
    assert rules.get("intake.suit_minimum").ref == "intake.suit_minimum@v2"  # type: ignore[union-attr]

    conn = await asyncpg.connect(app_dsn(name))
    try:
        rows = await conn.fetch(
            "SELECT version, status, effective_until IS NOT NULL AS ended FROM policy_rules "
            "WHERE rule_key = 'intake.suit_minimum' ORDER BY version"
        )
    finally:
        await conn.close()
    assert [tuple(r) for r in rows] == [(1, "retired", True), (2, "approved", False)]


async def test_removed_rules_are_retired_not_deleted(rules_db: tuple[Database, str]) -> None:
    db, _ = rules_db
    specs = read_rule_files(RULES_DIR)
    await sync(db, specs)
    report = await sync(db, [s for s in specs if s["rule_key"] != "intake.deceased"])
    assert report.retired == ["intake.deceased@v1"]  # type: ignore[attr-defined]
    async with db.session() as session:
        rules = await load_rule_set(session)
    assert rules.get("intake.deceased") is None


async def test_a_subset_sync_never_switches_anything_off(rules_db: tuple[Database, str]) -> None:
    db, _ = rules_db
    await sync(db, read_rule_files(RULES_DIR))
    report = await sync(db, read_rule_file(RULES_FILE), full=False)  # baseline only
    assert report.retired == []  # type: ignore[attr-defined]
    async with db.session() as session:
        rules = await load_rule_set(session)
    assert rules.get(CALENDAR) is not None  # the calendar is still in force


async def test_leaving_out_the_calendar_file_is_refused(rules_db: tuple[Database, str]) -> None:
    """What `make load-rules` would do if rules/calendars.yaml were deleted or renamed."""
    db, _ = rules_db
    await sync(db, read_rule_files(RULES_DIR))
    with pytest.raises(RuleSyncError, match=f"lifecycle.validation.period_end -> {CALENDAR}"):
        await sync(db, read_rule_file(RULES_FILE), full=True)
    async with db.session() as session:
        rules = await load_rule_set(session)
    assert rules.get(CALENDAR) is not None  # nothing changed


async def test_the_real_loader_syncs_every_rules_file(rules_db: tuple[Database, str]) -> None:
    _, name = rules_db
    loaded = await asyncio.to_thread(run_script, name, "scripts/load_rules.py")
    assert loaded.returncode == 0, loaded.stderr
    assert "rules/baseline_rules.yaml, rules/calendars.yaml: 27 new version(s)" in loaded.stdout
    again = await asyncio.to_thread(run_script, name, "scripts/load_rules.py")
    assert "0 new version(s), 27 unchanged, 0 retired" in again.stdout
