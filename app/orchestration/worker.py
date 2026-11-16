"""Temporal worker process.

    uv run python -m app.orchestration.worker      (or: make worker)

The worker polls the task queue, runs workflow code (deterministic, sandboxed) and activities
(side effects: DB, LLM, network). Stopping it is safe: in-flight workflows wait in Temporal
and continue when a worker comes back.
"""

from __future__ import annotations

import asyncio
import signal
from collections.abc import Callable, Sequence
from datetime import timedelta
from typing import Any

import structlog
from temporalio.client import Client
from temporalio.worker import Worker

from app.agents.case_assessment.tools import set_tool_database
from app.agents.models import warm_up
from app.core.config import get_settings
from app.core.errors import ConfigurationError
from app.db.session import Database
from app.observability.logging import configure_logging
from app.orchestration.client import connect_temporal
from app.orchestration.interceptors import ErrorClassificationInterceptor
from app.orchestration.registry import ACTIVITIES, WORKFLOWS, bound_activities

log = structlog.get_logger(__name__)


def build_worker(
    client: Client,
    *,
    task_queue: str,
    activities: Sequence[Callable[..., Any]] = (),
) -> Worker:
    """`activities`: extra (DB-bound) activities, e.g. `bound_activities(db, settings)`.

    Durable agents' model activities are registered automatically by PydanticAIPlugin (from the
    `__pydantic_ai_agents__` of each workflow).
    """
    return Worker(
        client,
        task_queue=task_queue,
        workflows=WORKFLOWS,
        activities=[*ACTIVITIES, *activities],
        interceptors=[ErrorClassificationInterceptor()],
        # On shutdown, give running activities this long to finish before cancelling them.
        graceful_shutdown_timeout=timedelta(seconds=30),
    )


async def run_worker() -> None:
    settings = get_settings()
    configure_logging(settings.logging)

    try:
        client = await asyncio.wait_for(
            connect_temporal(settings.temporal), timeout=settings.temporal.connect_timeout_seconds
        )
    except Exception as exc:
        log.error(
            "worker.temporal_unreachable",
            address=settings.temporal.address,
            error=type(exc).__name__,
            hint="Is Temporal running? Try `make up`.",
        )
        raise SystemExit(1) from None

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)

    # Build the LLM client once now: durable model resolution must not do I/O (PydanticAI docs).
    try:
        warm_up(settings.llm)
    except ConfigurationError as exc:
        log.warning("worker.llm_not_configured", detail=str(exc), hint="Agent workflows will fail.")

    db = Database(settings.database)
    set_tool_database(db)  # agent tools run as activities in this process
    worker = build_worker(
        client,
        task_queue=settings.temporal.task_queue,
        activities=bound_activities(db, settings),
    )
    async with worker:
        log.info(
            "worker.started",
            address=settings.temporal.address,
            namespace=settings.temporal.namespace,
            task_queue=settings.temporal.task_queue,
        )
        await stop.wait()
        log.info("worker.stopping")
    await db.dispose()
    log.info("worker.stopped")


def main() -> None:
    asyncio.run(run_worker())


if __name__ == "__main__":
    main()
