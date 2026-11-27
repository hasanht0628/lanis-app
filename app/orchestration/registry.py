"""Every workflow and activity the worker runs. Tests and the worker both use this."""

from collections.abc import Callable, Sequence
from typing import Any

from app.activities import hello as hello_activities
from app.activities.inbound import InboundActivities
from app.activities.intake import IntakeActivities
from app.activities.lifecycle import LifecycleActivities
from app.core.config import Settings
from app.db.session import Database
from app.workflows.case_lifecycle import CaseLifecycleWorkflow
from app.workflows.hello import HelloWorkflow
from app.workflows.inbound import InboundDocumentWorkflow
from app.workflows.intake import PlacementIntakeWorkflow, PlacementWorkflow

WORKFLOWS: Sequence[type] = [
    HelloWorkflow,
    CaseLifecycleWorkflow,
    PlacementIntakeWorkflow,
    PlacementWorkflow,
    InboundDocumentWorkflow,
]

# Activities without dependencies.
ACTIVITIES: Sequence[Callable[..., Any]] = [
    hello_activities.compose_greeting,
]


def bound_activities(db: Database, settings: Settings) -> list[Callable[..., Any]]:
    """Activities that need the database / settings (bound methods of activity classes)."""
    intake = IntakeActivities(db, settings)
    lifecycle = LifecycleActivities(db, settings)
    return [
        intake.register_batch,
        intake.list_placements,
        intake.load_notes,
        intake.start_extraction,
        intake.decide_placement,
        intake.complete_batch,
        *lifecycle.all(),  # type: ignore[list-item]
        *InboundActivities(db, settings).all(),  # type: ignore[list-item]
    ]
