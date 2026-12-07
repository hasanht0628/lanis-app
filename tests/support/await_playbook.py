"""TEST-ONLY playbook and rules for the `await` step: "wait for answer_filed, or N days".

Not a real litigation stage (that is piece 8): the answer period here is a made-up test rule, not
the firm's. A first approval step lets a test report events before the await begins.
"""

from __future__ import annotations

import copy
from typing import Any

import yaml

from app.db.session import Database
from app.lifecycle.definition import WorkflowSpec
from app.lifecycle.repository import (
    DEFINITIONS_DIR,
    read_definition_files,
    sync_workflow_definitions,
)
from app.rules.repository import read_rule_files, sync_rules
from tests.support.intake_fixtures import RULES_DIR

REAL_PLAYBOOK = DEFINITIONS_DIR / "collections_lifecycle.yaml"
WORKFLOW_KEY = "test_await"
DEADLINE_RULE = "test.answer_period"
DEADLINE_DAYS = 28

TEST_RULE: dict[str, Any] = {
    "rule_key": DEADLINE_RULE,
    "description": "TEST ONLY: answer within 28 calendar days of service.",
    "capability": "test",
    "enforcement_type": "deadline_check",
    "parameters": {
        "from_event": "service_completed",
        "deadline_type": "test_answer_due",
        "count": [{"days": DEADLINE_DAYS, "unit": "calendar_days"}],
        "start_day": "excluded",
        "roll_forward": "none",
        "takes_effect": "end_of_day",
        "source": "test fixture",
        "needs_attorney_confirmation": True,
    },
}

PLAYBOOK: dict[str, Any] = {
    "workflow_key": WORKFLOW_KEY,
    "title": "TEST ONLY: wait for an answer or the answer period",
    "start_stage": "answer",
    "stages": [
        {
            "key": "answer",
            "title": "Answer period (test)",
            "steps": [
                {
                    "id": "ready",
                    "kind": "approval",
                    "title": "Ready to wait (test)",
                    "approval_rule": "lifecycle.approval.intake_review",
                    "outcomes": {
                        "approved": "next",
                        "rejected": "end:no_answer",
                        "changes_requested": "end:no_answer",
                    },
                },
                {
                    "id": "await_answer",
                    "kind": "await",
                    "title": "Wait for the answer or the answer period",
                    "deadline_rule": DEADLINE_RULE,
                    "events": ["answer_filed", "counterclaim_filed", "held_filing"],
                    "outcomes": {
                        "answer_filed": "end:answered",
                        "counterclaim_filed": "end:counterclaimed",
                        "held_filing": "end:routed",
                        "elapsed": "next",
                    },
                },
                {
                    "id": "no_answer_review",
                    "kind": "approval",
                    "title": "No answer in time: review (test)",
                    "approval_rule": "lifecycle.approval.intake_review",
                    "outcomes": {
                        "approved": "end:no_answer",
                        "rejected": "end:no_answer",
                        "changes_requested": "end:no_answer",
                    },
                },
            ],
        }
    ],
    "holds": {},  # filled below: the real hold types (intake may open any of them)
    "events": {
        "service_completed": {"title": "Service completed", "reported_by": ["operator"]},
        "answer_filed": {
            "title": "Answer filed",
            "reported_by": ["operator", "reviewer", "attorney"],
            "needs_verification": True,
            "dated": True,
        },
        "counterclaim_filed": {
            "title": "Counterclaim filed",
            "reported_by": ["attorney"],
            "needs_verification": True,
            "dated": True,
        },
        "held_filing": {
            "title": "Filing that also opens a hold",
            "hold": "bankruptcy",
            "reported_by": ["operator"],
            "dated": True,
        },
        "viewer_notice": {
            "title": "Notice from the client",
            "hold": "dispute",
            "reported_by": ["client_viewer"],
        },
        "bankruptcy_notice": {
            "title": "Bankruptcy notice",
            "hold": "bankruptcy",
            "needs_verification": True,  # an agent's report is unverified, yet opens the hold
        },
    },
    "endings": {
        "answered": {"title": "Answer filed", "case_status": "active"},
        "counterclaimed": {"title": "Counterclaim filed", "case_status": "active"},
        "no_answer": {"title": "No answer in time", "case_status": "active"},
        "routed": {"title": "Routed by a hold", "case_status": "paused"},
    },
}


def _real_holds() -> dict[str, Any]:
    real = yaml.safe_load(REAL_PLAYBOOK.read_text())["holds"]
    holds = {name: {**hold, "on_open": None, "returns": False} for name, hold in real.items()}
    holds["bankruptcy"]["on_open"] = "end:routed"  # a routing hold, to interrupt the await
    return holds


PLAYBOOK["holds"] = _real_holds()


def playbook() -> dict[str, Any]:
    return copy.deepcopy(PLAYBOOK)


async def install(db: Database) -> None:
    """Every real rules file + the test rule, then the real definitions + the test playbook."""
    async with db.session() as session:
        await sync_rules(
            session, [*read_rule_files(RULES_DIR), TEST_RULE], source="test", retire_missing=True
        )
        await session.commit()
    async with db.session() as session:
        specs = [
            *read_definition_files(),
            ("test_await.yaml", WorkflowSpec.model_validate(PLAYBOOK)),
        ]
        await sync_workflow_definitions(session, specs)
        await session.commit()
