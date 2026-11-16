"""Capabilities that make an agent durable under Temporal (PydanticAI `TemporalDurability`).

Inside a workflow every model request becomes a Temporal activity (retried by Temporal, recorded
in history); outside a workflow the capability is transparent, so the same agent also runs in
plain scripts and tests. Agent names are part of the activity names: never rename a deployed agent.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from pydantic_ai.capabilities import ResolveModelId
from pydantic_ai.durable_exec.temporal import TemporalDurability
from temporalio.common import RetryPolicy
from temporalio.workflow import ActivityConfig

from app.agents.models import resolve_model

# Model calls: explicit bounded retries (Temporal's default is unlimited). Non-retryable model
# errors (rejected request, quota, refusal / invalid output) fail on the first attempt.
MODEL_ACTIVITY_CONFIG = ActivityConfig(
    start_to_close_timeout=timedelta(minutes=5),
    retry_policy=RetryPolicy(
        initial_interval=timedelta(seconds=2),
        backoff_coefficient=2.0,
        maximum_interval=timedelta(minutes=1),
        maximum_attempts=5,
    ),
)


def durable_capabilities() -> list[Any]:
    """ResolveModelId must come BEFORE TemporalDurability (PydanticAI docs)."""
    return [
        ResolveModelId(resolve_model),
        TemporalDurability(model_activity_config=MODEL_ACTIVITY_CONFIG),
    ]
