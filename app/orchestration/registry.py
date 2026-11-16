"""Every workflow and activity the worker runs. Tests and the worker both use this."""

from collections.abc import Callable, Sequence
from typing import Any

from app.activities import hello as hello_activities
from app.activities.assessment import AssessmentActivities
from app.activities.intake import IntakeActivities
from app.activities.lifecycle import LifecycleActivities
from app.core.config import Settings
from app.db.session import Database
from app.workflows.case_assessment import CaseAssessmentWorkflow
from app.workflows.case_lifecycle import CaseLifecycleWorkflow
from app.workflows.hello import HelloWorkflow
from app.workflows.intake import PlacementIntakeWorkflow, PlacementWorkflow

WORKFLOWS: Sequence[type] = [
    HelloWorkflow,
    CaseAssessmentWorkflow,
    CaseLifecycleWorkflow,
    PlacementIntakeWorkflow,
    PlacementWorkflow,
]

# Activities without dependencies.
ACTIVITIES: Sequence[Callable[..., Any]] = [
    hello_activities.compose_greeting,
]


def bound_activities(db: Database, settings: Settings) -> list[Callable[..., Any]]:
    """Activities that need the database / settings (bound methods of activity classes)."""
    intake = IntakeActivities(db, settings)
    assessment = AssessmentActivities(db, settings)
    lifecycle = LifecycleActivities(db, settings)
    return [
        intake.register_batch,
        intake.list_placements,
        intake.load_notes,
        intake.start_extraction,
        intake.decide_placement,
        intake.complete_batch,
        assessment.prepare,
        assessment.record_proposal,
        assessment.record_failure,
        assessment.record_decision,
        assessment.execute_action,
        assessment.close_task,
        *lifecycle.all(),  # type: ignore[list-item]
    ]
