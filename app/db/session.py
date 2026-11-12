"""Async database engine and session handling.

One `Database` object per process (API or worker) owns the connection pool.
"""

from __future__ import annotations

import ssl
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from app.core.config import DatabaseSettings


def ssl_connect_arg(settings: DatabaseSettings) -> bool | str | ssl.SSLContext:
    """asyncpg `ssl` argument for the configured mode."""
    match settings.ssl_mode:
        case "disable":
            return False
        case "require":
            return "require"
        case "verify-full":
            # Verifies the server certificate against the CA bundle AND the hostname (RDS).
            return ssl.create_default_context(cafile=str(settings.ssl_root_cert))


def build_engine(settings: DatabaseSettings, *, null_pool: bool = False) -> AsyncEngine:
    connect_args: dict[str, Any] = {
        "ssl": ssl_connect_arg(settings),
        "timeout": settings.connect_timeout_seconds,
    }
    pool_args: dict[str, Any] = (
        {"poolclass": NullPool}
        if null_pool
        else {
            "pool_size": settings.pool_size,
            "max_overflow": settings.max_overflow,
            "pool_pre_ping": True,
        }
    )
    return create_async_engine(
        settings.url.get_secret_value(),
        echo=settings.echo,
        hide_parameters=True,  # bound values may contain consumer PII
        connect_args=connect_args,
        **pool_args,
    )


class Database:
    def __init__(self, settings: DatabaseSettings) -> None:
        self.engine = build_engine(settings)
        self.session_factory = async_sessionmaker(self.engine, expire_on_commit=False)

    def session(self) -> AsyncSession:
        return self.session_factory()

    async def ping(self) -> None:
        async with self.engine.connect() as conn:
            await conn.execute(text("SELECT 1"))

    async def dispose(self) -> None:
        await self.engine.dispose()
