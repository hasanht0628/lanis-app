"""Every workflow and activity the worker runs. Tests and the worker both use this list."""

from collections.abc import Callable, Sequence
from typing import Any

from app.activities import hello as hello_activities
from app.workflows.hello import HelloWorkflow

WORKFLOWS: Sequence[type] = [
    HelloWorkflow,
]

ACTIVITIES: Sequence[Callable[..., Any]] = [
    hello_activities.compose_greeting,
]
