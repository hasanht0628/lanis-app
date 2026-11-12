from uuid import uuid4

import pytest
from temporalio.api.enums.v1 import EventType
from temporalio.client import WorkflowFailureError, WorkflowHandle
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.exceptions import ActivityError, ApplicationError, RetryState
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer

from app.orchestration.registry import WORKFLOWS
from app.orchestration.worker import build_worker
from app.workflows.contracts.hello import HelloInput, HelloResult
from app.workflows.hello import HelloWorkflow


async def run_hello(
    env: WorkflowEnvironment, params: HelloInput
) -> tuple[WorkflowHandle[HelloWorkflow, HelloResult], HelloResult]:
    task_queue = f"test-{uuid4().hex}"
    async with build_worker(env.client, task_queue=task_queue):
        handle = await env.client.start_workflow(
            HelloWorkflow.run, params, id=f"test-hello-{uuid4().hex}", task_queue=task_queue
        )
        return handle, await handle.result()


async def count_events(handle: WorkflowHandle, event_type: EventType.ValueType) -> int:
    history = await handle.fetch_history()
    return sum(1 for event in history.events if event.event_type == event_type)


async def test_completes_after_durable_timer(workflow_env: WorkflowEnvironment) -> None:
    # One-hour timer: finishes instantly thanks to time skipping.
    _, result = await run_hello(workflow_env, HelloInput(name="Lanis", wait_seconds=3600))
    assert result == HelloResult(message="Hello, Lanis!", greeting_attempts=1, waited_seconds=3600)


async def test_transient_failures_are_retried(workflow_env: WorkflowEnvironment) -> None:
    handle, result = await run_hello(
        workflow_env, HelloInput(name="Lanis", wait_seconds=0, fail_first_attempts=2)
    )
    assert result.greeting_attempts == 3
    # Retries happen inside one scheduled activity - not as three separate activities.
    assert await count_events(handle, EventType.EVENT_TYPE_ACTIVITY_TASK_SCHEDULED) == 1


async def test_permanent_errors_fail_without_retry(workflow_env: WorkflowEnvironment) -> None:
    with pytest.raises(WorkflowFailureError) as failure:
        await run_hello(workflow_env, HelloInput(name="   ", wait_seconds=0))

    activity_error = failure.value.cause
    assert isinstance(activity_error, ActivityError)
    assert activity_error.retry_state == RetryState.NON_RETRYABLE_FAILURE
    app_error = activity_error.cause
    assert isinstance(app_error, ApplicationError)
    assert app_error.type == "PermanentBusinessError"
    assert app_error.non_retryable


async def test_history_replays_deterministically(workflow_env: WorkflowEnvironment) -> None:
    """Guards against non-deterministic changes to workflow code."""
    handle, _ = await run_hello(
        workflow_env, HelloInput(name="Lanis", wait_seconds=5, fail_first_attempts=1)
    )
    replayer = Replayer(workflows=WORKFLOWS, data_converter=pydantic_data_converter)
    await replayer.replay_workflow(await handle.fetch_history())
