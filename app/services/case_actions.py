"""What a person does to a running case lifecycle: report an event, release a hold, resume an
escalated case - plus the live progress query. Used by the staff API and the CLI.

Each action is a Temporal Update on the case's workflow (`lifecycle-<case id>`); the workflow
checks the person's role and records the change (case_holds, case_events) through activities,
so the API cannot bypass the rules the CLI follows.
"""

from __future__ import annotations

import asyncio
from datetime import date
from typing import Any
from uuid import UUID

from temporalio.client import Client, WorkflowUpdateFailedError
from temporalio.service import RPCError, RPCStatusCode

from app.core.errors import ConflictError, PermanentBusinessError
from app.services.approvals import innermost_message
from app.workflows.case_lifecycle import CaseLifecycleWorkflow, lifecycle_workflow_id
from app.workflows.contracts.lifecycle import (
    LifecycleProgress,
    ReleaseHoldInput,
    ReportEventInput,
    ResumeInput,
)

PROGRESS_TIMEOUT_SECONDS = 3.0


async def report_event(
    client: Client,
    case_id: UUID,
    *,
    event_type: str,
    user_id: UUID,
    note: str | None,
    occurred_on: date | None = None,  # dated events: the day it really happened
    details: dict[str, Any] | None = None,  # the event's structured fields (channel, ...)
) -> Any:
    payload = ReportEventInput(
        event_type=event_type,
        reported_by_user_id=user_id,
        note=note,
        occurred_on=occurred_on,
        details=details or {},
    )
    return await _update(client, case_id, "report_event", payload)


async def release_hold(
    client: Client, case_id: UUID, *, hold_id: UUID, user_id: UUID, notes: str | None
) -> Any:
    payload = ReleaseHoldInput(hold_id=hold_id, user_id=user_id, notes=notes)
    return await _update(client, case_id, "release_hold", payload)


async def resume(
    client: Client, case_id: UUID, *, target: str, user_id: UUID, notes: str | None
) -> Any:
    payload = ResumeInput(target=target, user_id=user_id, notes=notes)
    return await _update(client, case_id, "resume", payload)


async def progress(client: Client, case_id: UUID) -> LifecycleProgress | None:
    """Live state from the running workflow; None if it is not running or not answering
    (e.g. no worker) - the page then shows the recorded steps only."""
    handle = client.get_workflow_handle(lifecycle_workflow_id(case_id))
    try:
        return await asyncio.wait_for(
            handle.query(CaseLifecycleWorkflow.progress), timeout=PROGRESS_TIMEOUT_SECONDS
        )
    except (TimeoutError, RPCError):
        return None


async def _update(client: Client, case_id: UUID, name: str, payload: object) -> Any:
    handle = client.get_workflow_handle(lifecycle_workflow_id(case_id))
    try:
        return await handle.execute_update(name, payload)
    except WorkflowUpdateFailedError as exc:
        raise PermanentBusinessError(f"Not accepted: {innermost_message(exc)}") from None
    except RPCError as exc:
        if exc.status == RPCStatusCode.NOT_FOUND:
            raise ConflictError("This case's lifecycle is not running") from None
        raise
