"""Durability test against the real Temporal server.

1. Worker A runs the activity, then the workflow starts a durable timer.
2. Worker A shuts down while the workflow is waiting.
3. The workflow is still RUNNING in Temporal with no worker attached.
4. Worker B starts, picks the workflow up, and completes it.
5. History proves the completed activity was NOT executed again.
"""

import asyncio
from uuid import uuid4

import pytest
from temporalio.api.enums.v1 import EventType
from temporalio.client import WorkflowExecutionStatus, WorkflowHandle

from app.core.config import get_settings
from app.orchestration.client import connect_temporal
from app.orchestration.worker import build_worker
from app.workflows.contracts.hello import HelloInput
from app.workflows.hello import HelloWorkflow

pytestmark = pytest.mark.integration


async def wait_for_event(
    handle: WorkflowHandle, event_type: EventType.ValueType, timeout_seconds: float = 30
) -> None:
    async with asyncio.timeout(timeout_seconds):
        while True:
            history = await handle.fetch_history()
            if any(event.event_type == event_type for event in history.events):
                return
            await asyncio.sleep(0.2)


async def test_pending_workflow_survives_worker_restart() -> None:
    client = await connect_temporal(get_settings().temporal)
    task_queue = f"restart-test-{uuid4().hex[:8]}"
    params = HelloInput(name="restart", wait_seconds=4, fail_first_attempts=1)

    # Worker A: runs the activity (with one retry), then the workflow starts its timer.
    async with build_worker(client, task_queue=task_queue):
        handle = await client.start_workflow(
            HelloWorkflow.run, params, id=f"restart-test-{uuid4().hex}", task_queue=task_queue
        )
        await wait_for_event(handle, EventType.EVENT_TYPE_TIMER_STARTED)

    # No worker running now.
    assert (await handle.describe()).status == WorkflowExecutionStatus.RUNNING

    # Worker B: a fresh worker process-equivalent finishes the workflow.
    async with build_worker(client, task_queue=task_queue):
        result = await asyncio.wait_for(handle.result(), timeout=60)

    assert result.greeting_attempts == 2
    history = await handle.fetch_history()
    scheduled = [
        e for e in history.events if e.event_type == EventType.EVENT_TYPE_ACTIVITY_TASK_SCHEDULED
    ]
    assert len(scheduled) == 1, "completed activity must not be re-executed after restart"
