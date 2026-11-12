"""Throwaway PostgreSQL databases for schema tests (local development only).

Each scratch database is created fresh, owned by the app role, and dropped afterwards.
pgvector is not a "trusted" extension, so the local superuser (from .env) installs it - exactly
what the init script / RDS bootstrap does for the real databases. The app role does the rest.
"""

from __future__ import annotations

import os
import secrets
import subprocess
import sys

import asyncpg
from dotenv import dotenv_values
from sqlalchemy.engine import URL, make_url

from app.core.config import ENV_FILE, PROJECT_ROOT, get_settings

CANONICAL_SQL = PROJECT_ROOT / "docs" / "ai_law_firm_v1_2_complete_schema.sql"


def _app_url() -> URL:
    return make_url(get_settings().database.url.get_secret_value())


def admin_dsn() -> str | None:
    """Superuser DSN for the local Postgres, or None if .env has no superuser password."""
    password = dotenv_values(ENV_FILE).get("POSTGRES_SUPERUSER_PASSWORD")
    if not password:
        return None
    return (
        _app_url()
        .set(drivername="postgresql", username="postgres", password=password, database="postgres")
        .render_as_string(hide_password=False)
    )


def app_dsn(database: str) -> str:
    """asyncpg DSN for `database`, connecting as the app role."""
    url = _app_url().set(drivername="postgresql", database=database)
    return url.render_as_string(hide_password=False)


def app_sqlalchemy_url(database: str) -> str:
    return _app_url().set(database=database).render_as_string(hide_password=False)


class ScratchDatabases:
    def __init__(self, admin: str) -> None:
        self._admin = admin
        self._created: list[str] = []

    async def create(self, purpose: str) -> str:
        name = f"lanis_scratch_{purpose}_{secrets.token_hex(4)}"
        owner = _app_url().username
        conn = await asyncpg.connect(self._admin)
        try:
            await conn.execute(f'CREATE DATABASE "{name}" OWNER "{owner}"')
        finally:
            await conn.close()
        self._created.append(name)
        conn = await asyncpg.connect(self._admin.rsplit("/", 1)[0] + f"/{name}")
        try:
            await conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
        finally:
            await conn.close()
        return name

    async def drop_stale(self) -> None:
        """Remove scratch databases left behind by an interrupted earlier run."""
        conn = await asyncpg.connect(self._admin)
        try:
            stale = await conn.fetch(
                "SELECT datname FROM pg_database WHERE datname LIKE 'lanis\\_scratch\\_%'"
            )
            for row in stale:
                await conn.execute(f'DROP DATABASE IF EXISTS "{row["datname"]}" WITH (FORCE)')
        finally:
            await conn.close()

    async def drop_all(self) -> None:
        conn = await asyncpg.connect(self._admin)
        try:
            for name in self._created:
                await conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        finally:
            await conn.close()
        self._created.clear()


async def load_canonical_sql(database: str) -> None:
    """Execute docs/ai_law_firm_v1_2_complete_schema.sql as the app role."""
    conn = await asyncpg.connect(app_dsn(database))
    try:
        await conn.execute(CANONICAL_SQL.read_text())
    finally:
        await conn.close()


def run_alembic(database: str, *args: str) -> subprocess.CompletedProcess[str]:
    """Run Alembic against `database` (URL passed via env, never on the command line)."""
    env = {**os.environ, "DATABASE_URL": app_sqlalchemy_url(database)}
    result = subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=PROJECT_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise AssertionError(f"alembic {' '.join(args)} failed:\n{result.stdout}\n{result.stderr}")
    return result


def run_script(
    database: str, script: str, extra_env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    """Run a project script (e.g. scripts/seed.py) against `database`."""
    env = {**os.environ, "DATABASE_URL": app_sqlalchemy_url(database), **(extra_env or {})}
    return subprocess.run(
        [sys.executable, script],
        cwd=PROJECT_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
