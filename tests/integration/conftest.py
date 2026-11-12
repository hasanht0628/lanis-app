"""Fixtures for tests against the real local Postgres.

Schema tests never touch the dev database: each session creates fresh scratch databases
(`lanis_scratch_*`) and drops them at the end.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import asyncpg
import pytest

from tests.support.scratch_db import (
    ScratchDatabases,
    admin_dsn,
    app_dsn,
    load_canonical_sql,
    run_alembic,
)


@pytest.fixture(scope="session")
async def scratch() -> AsyncIterator[ScratchDatabases]:
    admin = admin_dsn()
    if admin is None:
        pytest.skip("POSTGRES_SUPERUSER_PASSWORD missing from .env: cannot create scratch DBs")
    databases = ScratchDatabases(admin)
    await databases.drop_stale()
    yield databases
    await databases.drop_all()


@pytest.fixture(scope="session")
async def canonical_db(scratch: ScratchDatabases) -> str:
    """Fresh database built from docs/ai_law_firm_v1_2_complete_schema.sql."""
    name = await scratch.create("canonical")
    await load_canonical_sql(name)
    return name


@pytest.fixture(scope="session")
async def migrated_db(scratch: ScratchDatabases) -> str:
    """Fresh database built by `alembic upgrade head`."""
    name = await scratch.create("migrated")
    await asyncio.to_thread(run_alembic, name, "upgrade", "head")
    return name


@pytest.fixture
async def db(migrated_db: str) -> AsyncIterator[asyncpg.Connection]:
    """Connection to the migrated database as the app role; everything is rolled back."""
    conn = await asyncpg.connect(app_dsn(migrated_db))
    transaction = conn.transaction()
    await transaction.start()
    try:
        yield conn
    finally:
        await transaction.rollback()
        await conn.close()
