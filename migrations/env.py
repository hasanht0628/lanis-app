"""Alembic environment (async, using the app's own engine settings incl. SSL for RDS)."""

from __future__ import annotations

import asyncio
from logging.config import fileConfig

from alembic import context
from pydantic import SecretStr
from sqlalchemy.engine import Connection

import app.db.models  # noqa: F401  (registers every model on Base.metadata)
from app.core.config import DatabaseSettings
from app.db.base import Base
from app.db.session import build_engine

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def _database_settings() -> DatabaseSettings:
    """DATABASE_* settings, optionally overridden with `alembic -x db_url=...`."""
    override = context.get_x_argument(as_dictionary=True).get("db_url")
    if override:
        return DatabaseSettings(url=SecretStr(override))
    return DatabaseSettings()  # type: ignore[call-arg]


def run_migrations_offline() -> None:
    """Emit SQL to stdout instead of executing it (`alembic upgrade head --sql`)."""
    context.configure(
        url=_database_settings().url.get_secret_value(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def _run_migrations(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        compare_type=True,
        compare_server_default=True,
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    engine = build_engine(_database_settings(), null_pool=True)
    try:
        async with engine.connect() as connection:
            await connection.run_sync(_run_migrations)
    finally:
        await engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
