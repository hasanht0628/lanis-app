"""FastAPI dependencies."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession
from temporalio.client import Client

from app.core.config import Settings
from app.core.errors import TransientError
from app.db.session import Database
from app.orchestration.client import TemporalClientProvider


def get_app_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_database(request: Request) -> Database:
    return request.app.state.db


async def get_db_session(request: Request) -> AsyncIterator[AsyncSession]:
    """One session per request. Commit explicitly in services; rollback happens on error."""
    db: Database = request.app.state.db
    async with db.session() as session:
        yield session


class TemporalAccess:
    """Connects to Temporal only when a route actually needs it.

    Routes call `await temporal.client()` in their body, i.e. after FastAPI has validated the
    request. Connecting inside the dependency itself would make an invalid request return 503
    (engine down) instead of 422 (bad input).
    """

    def __init__(self, provider: TemporalClientProvider, timeout_seconds: float) -> None:
        self._provider = provider
        self._timeout_seconds = timeout_seconds

    async def client(self) -> Client:
        try:
            return await asyncio.wait_for(self._provider.get(), timeout=self._timeout_seconds)
        except Exception as exc:
            raise TransientError("Workflow engine is unavailable") from exc


def get_temporal(request: Request) -> TemporalAccess:
    settings: Settings = request.app.state.settings
    return TemporalAccess(request.app.state.temporal, settings.temporal.connect_timeout_seconds)


SettingsDep = Annotated[Settings, Depends(get_app_settings)]
DatabaseDep = Annotated[Database, Depends(get_database)]
SessionDep = Annotated[AsyncSession, Depends(get_db_session)]
TemporalDep = Annotated[TemporalAccess, Depends(get_temporal)]
