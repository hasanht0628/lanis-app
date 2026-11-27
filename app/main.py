"""FastAPI application factory.

uv run uvicorn app.main:create_app --factory --reload      (or: make api)
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI

from app.api import v1
from app.api.errors import register_error_handlers
from app.api.middleware import add_request_context_middleware
from app.api.routes import durable, health, workflows
from app.core.config import Settings, get_settings
from app.core.errors import ConfigurationError
from app.db.session import Database
from app.observability.logging import configure_logging
from app.orchestration.client import TemporalClientProvider

log = structlog.get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings: Settings = app.state.settings
    app.state.db = Database(settings.database)
    app.state.temporal = TemporalClientProvider(settings.temporal)
    log.info("api.starting", environment=settings.app_env)

    # Connect eagerly so problems show up at startup, but keep serving if Temporal is down:
    # /health reports it, and the next request that needs Temporal retries the connection.
    try:
        await asyncio.wait_for(
            app.state.temporal.get(), timeout=settings.temporal.connect_timeout_seconds
        )
        log.info("api.temporal_connected", address=settings.temporal.address)
    except Exception as exc:
        log.warning(
            "api.temporal_unavailable_at_startup",
            address=settings.temporal.address,
            error=type(exc).__name__,
        )

    try:
        yield
    finally:
        await app.state.db.dispose()
        log.info("api.stopped")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.logging)
    problem = settings.auth_problem()
    if problem:  # never serve with dev sign-in outside local/test, or a half-configured SSO
        raise ConfigurationError(problem)

    app = FastAPI(
        title="Lanis API",
        version="0.1.0",
        lifespan=lifespan,
        # Interactive docs only outside production.
        docs_url="/docs" if settings.is_local else None,
        redoc_url=None,
    )
    app.state.settings = settings

    add_request_context_middleware(app)
    register_error_handlers(app)

    app.include_router(health.router)
    app.include_router(v1.router)  # staff API: every route needs a signed-in staff member
    if (
        settings.is_local
    ):  # no authentication yet - diagnostic and workflow endpoints are local-only
        app.include_router(workflows.router)
        app.include_router(durable.router)

    return app
