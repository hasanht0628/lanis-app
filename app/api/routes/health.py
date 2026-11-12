"""Health endpoints.

GET /health/live  - process is up (no dependency checks). For container liveness probes.
GET /health       - readiness: checks Postgres and Temporal. 503 if either is down.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Literal

import structlog
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.core.config import Settings
from app.db.session import Database
from app.orchestration.client import TemporalClientProvider

router = APIRouter(tags=["health"])
log = structlog.get_logger(__name__)

CheckState = Literal["up", "down"]


class HealthReport(BaseModel):
    status: Literal["ok", "degraded"]
    environment: str
    checks: dict[str, CheckState]


@router.get("/health/live")
async def liveness() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/health", response_model=HealthReport, responses={503: {"model": HealthReport}})
async def readiness(request: Request) -> JSONResponse:
    settings: Settings = request.app.state.settings
    timeout = settings.health_check_timeout_seconds

    database, temporal = await asyncio.gather(
        _check_database(request.app.state.db, timeout),
        _check_temporal(request.app.state.temporal, timeout),
    )
    checks: dict[str, CheckState] = {"database": database, "temporal": temporal}
    healthy = all(state == "up" for state in checks.values())
    report = HealthReport(
        status="ok" if healthy else "degraded", environment=settings.app_env, checks=checks
    )
    return JSONResponse(status_code=200 if healthy else 503, content=report.model_dump())


async def _check_database(db: Database, timeout_seconds: float) -> CheckState:
    try:
        await asyncio.wait_for(db.ping(), timeout=timeout_seconds)
        return "up"
    except Exception as exc:
        log.warning("health.database_down", error=type(exc).__name__)
        return "down"


async def _check_temporal(provider: TemporalClientProvider, timeout_seconds: float) -> CheckState:
    async def check() -> bool:
        client = await provider.get()
        return await client.service_client.check_health(timeout=timedelta(seconds=timeout_seconds))

    try:
        return "up" if await asyncio.wait_for(check(), timeout=timeout_seconds) else "down"
    except Exception as exc:
        log.warning("health.temporal_down", error=type(exc).__name__)
        return "down"
