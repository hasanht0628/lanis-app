"""Phase 1 diagnostic workflow.

Proves the moving parts end to end:
1. An activity that can fail transiently is retried by Temporal (retry policy).
2. A durable timer survives a worker restart: stop the worker while it waits, start it again,
   and the workflow completes without re-running the already-completed activity.
"""

from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
    from app.activities.hello import compose_greeting
    from app.workflows.contracts.hello import (
        GREETING_MAX_ATTEMPTS,
        GreetingRequest,
        HelloInput,
        HelloResult,
    )


@workflow.defn(name="HelloWorkflow")
class HelloWorkflow:
    def __init__(self) -> None:
        self._stage = "starting"

    @workflow.run
    async def run(self, params: HelloInput) -> HelloResult:
        self._stage = "composing_greeting"
        greeting = await workflow.execute_activity(
            compose_greeting,
            GreetingRequest(name=params.name, fail_first_attempts=params.fail_first_attempts),
            start_to_close_timeout=timedelta(seconds=10),
            retry_policy=RetryPolicy(
                initial_interval=timedelta(seconds=1),
                backoff_coefficient=2.0,
                maximum_interval=timedelta(seconds=10),
                maximum_attempts=GREETING_MAX_ATTEMPTS,
            ),
        )

        self._stage = "waiting"
        await workflow.sleep(timedelta(seconds=params.wait_seconds))

        self._stage = "completed"
        return HelloResult(
            message=greeting.message,
            greeting_attempts=greeting.attempt,
            waited_seconds=params.wait_seconds,
        )

    @workflow.query
    def stage(self) -> str:
        return self._stage
