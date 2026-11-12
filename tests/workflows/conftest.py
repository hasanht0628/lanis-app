"""Workflow tests run against Temporal's time-skipping test server.

The SDK downloads the test server binary on first use (needs internet once). Timers are
skipped, so a workflow that sleeps for an hour finishes instantly. No Docker needed.
"""

from collections.abc import AsyncIterator

import pytest
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.testing import WorkflowEnvironment


@pytest.fixture(scope="session")
async def workflow_env() -> AsyncIterator[WorkflowEnvironment]:
    env = await WorkflowEnvironment.start_time_skipping(data_converter=pydantic_data_converter)
    try:
        yield env
    finally:
        await env.shutdown()
