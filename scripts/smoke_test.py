"""End-to-end check of the local stack: Postgres + pgvector, Temporal, and a real workflow run.

    uv run python scripts/smoke_test.py                       # uses a temporary in-process worker
    uv run python scripts/smoke_test.py --use-running-worker  # goes through `make worker`

Exit code 0 = everything works.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from uuid import uuid4

from sqlalchemy import text

from app.core.config import LoggingSettings, get_settings
from app.db.session import Database
from app.observability.logging import configure_logging
from app.orchestration.client import connect_temporal
from app.orchestration.constants import WorkflowIds
from app.orchestration.worker import build_worker
from app.workflows.contracts.hello import HelloInput
from app.workflows.hello import HelloWorkflow

# Colour only in a terminal; plain text when piped to a file or CI log.
_COLOUR = sys.stdout.isatty()
GREEN, RED, RESET = ("\033[32m", "\033[31m", "\033[0m") if _COLOUR else ("", "", "")


def report(passed: bool, message: str) -> bool:
    print(f"  {GREEN + '✓' if passed else RED + '✗'}{RESET} {message}")
    return passed


async def check_postgres() -> bool:
    db = Database(get_settings().database)
    try:
        async with db.engine.connect() as conn:
            version = (await conn.execute(text("SHOW server_version"))).scalar_one()
            vector = (
                await conn.execute(
                    text("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
                )
            ).scalar_one_or_none()
    except Exception as exc:
        return report(False, f"Postgres unreachable ({type(exc).__name__}). Is `make up` running?")
    finally:
        await db.dispose()
    report(True, f"Postgres {version.split()[0]} reachable")
    return report(vector is not None, f"pgvector extension {'v' + vector if vector else 'MISSING'}")


async def check_temporal_and_workflow(use_running_worker: bool) -> bool:
    settings = get_settings().temporal
    try:
        client = await asyncio.wait_for(
            connect_temporal(settings), settings.connect_timeout_seconds
        )
        healthy = await client.service_client.check_health()
    except Exception as exc:
        return report(False, f"Temporal unreachable at {settings.address} ({type(exc).__name__})")
    if not report(
        healthy, f"Temporal reachable at {settings.address}, namespace '{settings.namespace}'"
    ):
        return False

    workflow_id = WorkflowIds.hello(uuid4())
    # One simulated transient failure: proves retries work.
    params = HelloInput(name="smoke-test", wait_seconds=1, fail_first_attempts=1)

    async def run(task_queue: str):
        return await client.execute_workflow(
            HelloWorkflow.run, params, id=workflow_id, task_queue=task_queue
        )

    try:
        if use_running_worker:
            result = await asyncio.wait_for(run(settings.task_queue), timeout=60)
        else:
            task_queue = f"smoke-{uuid4().hex[:8]}"
            async with build_worker(client, task_queue=task_queue):
                result = await asyncio.wait_for(run(task_queue), timeout=60)
    except TimeoutError:
        hint = " Is `make worker` running?" if use_running_worker else ""
        return report(False, f"HelloWorkflow did not finish within 60s.{hint}")

    passed = report(
        result.greeting_attempts == 2,
        f"HelloWorkflow completed: activity failed once, retried, succeeded on attempt "
        f"{result.greeting_attempts}",
    )
    print(f"    {settings.ui_url}/namespaces/{settings.namespace}/workflows/{workflow_id}")
    return passed


async def main(use_running_worker: bool) -> int:
    configure_logging(LoggingSettings(level="ERROR", format="console"))
    print("Smoke test")
    postgres_ok = await check_postgres()
    temporal_ok = await check_temporal_and_workflow(use_running_worker)
    return 0 if postgres_ok and temporal_ok else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--use-running-worker", action="store_true")
    sys.exit(asyncio.run(main(parser.parse_args().use_running_worker)))
