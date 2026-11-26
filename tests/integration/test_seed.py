"""scripts/seed.py on a fresh migrated database: synthetic only, idempotent, local-only."""

from __future__ import annotations

import asyncio

import asyncpg
import pytest

from tests.support.scratch_db import ScratchDatabases, app_dsn, run_alembic, run_script

pytestmark = pytest.mark.integration

EXPECTED = {
    "clients": 3,
    "users": 5,
    "consumers": 6,
    "accounts": 6,
    "cases": 6,
    "case_events": 6,  # one synthetic intake decision (notes facts) per case
    "agent_definitions": 2,  # notes_extraction, pre_demand_checklist
    # Deliberately empty (decision #24): no invented compliance rules or legal deadlines.
    "policy_rules": 0,
    "case_deadlines": 0,
}


async def counts(database: str) -> dict[str, int]:
    conn = await asyncpg.connect(app_dsn(database))
    try:
        return {t: await conn.fetchval(f"SELECT count(*) FROM {t}") for t in EXPECTED}
    finally:
        await conn.close()


async def test_seed_creates_synthetic_data_once(scratch: ScratchDatabases) -> None:
    name = await scratch.create("seed")
    await asyncio.to_thread(run_alembic, name, "upgrade", "head")

    first = await asyncio.to_thread(run_script, name, "scripts/seed.py")
    assert first.returncode == 0, first.stderr
    assert await counts(name) == EXPECTED

    second = await asyncio.to_thread(run_script, name, "scripts/seed.py")
    assert second.returncode == 0, second.stderr
    assert "already present" in second.stdout
    assert await counts(name) == EXPECTED

    conn = await asyncpg.connect(app_dsn(name))
    try:
        assert (
            await conn.fetchval("SELECT count(*) FROM consumers WHERE encrypted_ssn IS NOT NULL")
            == 0
        )
        emails = await conn.fetch("SELECT email FROM users")
        assert all(r["email"].endswith("@example.com") for r in emails)
        agent = await conn.fetchrow(
            "SELECT stable_name, version, active FROM agent_definitions "
            "WHERE stable_name = 'pre_demand_checklist'"
        )
        assert tuple(agent) == ("pre_demand_checklist", 1, True)
    finally:
        await conn.close()


async def test_seed_refuses_outside_local(scratch: ScratchDatabases) -> None:
    name = await scratch.create("seedprod")
    await asyncio.to_thread(run_alembic, name, "upgrade", "head")
    result = await asyncio.to_thread(run_script, name, "scripts/seed.py", {"APP_ENV": "production"})
    assert result.returncode == 1
    assert "Refusing" in result.stderr
    assert (await counts(name))["clients"] == 0
