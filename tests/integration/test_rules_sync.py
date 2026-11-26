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
from app.rules.repository import load_rule_set, read_rule_file, sync_rules
from tests.support.intake_fixtures import RULES_FILE
from tests.support.scratch_db import ScratchDatabases, app_dsn, app_sqlalchemy_url, run_alembic

pytestmark = pytest.mark.integration


@pytest.fixture
async def rules_db(scratch: ScratchDatabases) -> AsyncIterator[tuple[Database, str]]:
    name = await scratch.create("rules")
    await asyncio.to_thread(run_alembic, name, "upgrade", "head")
    db = Database(DatabaseSettings(url=SecretStr(app_sqlalchemy_url(name))))
    yield db, name
    await db.dispose()


async def sync(db: Database, specs: list[dict]) -> object:  # type: ignore[type-arg]
    async with db.session() as session:
        report = await sync_rules(session, specs, source="test")
        await session.commit()
    return report


async def test_edit_creates_a_new_version_and_retires_the_old(
    rules_db: tuple[Database, str],
) -> None:
    db, name = rules_db
    specs = read_rule_file(RULES_FILE)

    first = await sync(db, specs)
    assert len(first.created) == 26  # type: ignore[attr-defined]
    again = await sync(db, specs)
    assert again.created == [] and len(again.unchanged) == 26  # type: ignore[attr-defined]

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
    specs = read_rule_file(RULES_FILE)
    await sync(db, specs)
    report = await sync(db, [s for s in specs if s["rule_key"] != "intake.deceased"])
    assert report.retired == ["intake.deceased@v1"]  # type: ignore[attr-defined]
    async with db.session() as session:
        rules = await load_rule_set(session)
    assert rules.get("intake.deceased") is None
