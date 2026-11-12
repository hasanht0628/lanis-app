"""Temporal worker process.

    uv run python -m app.orchestration.worker      (or: make worker)

The worker polls the task queue, runs workflow code (deterministic, sandboxed) and activities
(side effects: DB, LLM, network). Stopping it is safe: in-flight workflows wait in Temporal
and continue when a worker comes back.
"""

from __future__ import annotations

import asyncio
import signal
from datetime import timedelta

import structlog
from temporalio.client import Client
from temporalio.worker import Worker

from app.core.config import get_settings
from app.observability.logging import configure_logging
from app.orchestration.client import connect_temporal
from app.orchestration.interceptors import ErrorClassificationInterceptor
from app.orchestration.registry import ACTIVITIES, WORKFLOWS

log = structlog.get_logger(__name__)


def build_worker(client: Client, *, task_queue: str) -> Worker:
    return Worker(
        client,
        task_queue=task_queue,
        workflows=WORKFLOWS,
        activities=ACTIVITIES,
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

    worker = build_worker(client, task_queue=settings.temporal.task_queue)
    async with worker:
        log.info(
            "worker.started",
            address=settings.temporal.address,
            namespace=settings.temporal.namespace,
            task_queue=settings.temporal.task_queue,
        )
        await stop.wait()
        log.info("worker.stopping")
    log.info("worker.stopped")


def main() -> None:
    asyncio.run(run_worker())


if __name__ == "__main__":
    main()
