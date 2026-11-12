"""Migration lifecycle on fresh databases: upgrade -> downgrade -> upgrade, and no model drift."""

from __future__ import annotations

import asyncio

import pytest

from tests.support.schema_snapshot import take_snapshot
from tests.support.scratch_db import ScratchDatabases, app_dsn, run_alembic

pytestmark = pytest.mark.integration


async def test_downgrade_removes_everything_and_upgrade_rebuilds(scratch: ScratchDatabases) -> None:
    name = await scratch.create("roundtrip")
    await asyncio.to_thread(run_alembic, name, "upgrade", "head")
    built = await take_snapshot(app_dsn(name))

    await asyncio.to_thread(run_alembic, name, "downgrade", "base")
    empty = await take_snapshot(app_dsn(name))
    for category in ("tables", "constraints", "indexes", "triggers", "functions"):
        assert empty[category] == {}, f"downgrade left {category}: {list(empty[category])}"

    await asyncio.to_thread(run_alembic, name, "upgrade", "head")
    assert await take_snapshot(app_dsn(name)) == built


async def test_models_and_migrations_have_not_drifted(migrated_db: str) -> None:
    """`alembic check` fails if the ORM models would autogenerate any new operation."""
    result = await asyncio.to_thread(run_alembic, migrated_db, "check")
    assert "No new upgrade operations detected" in result.stdout + result.stderr
