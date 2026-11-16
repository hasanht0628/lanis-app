"""Start and track durable intake / case lifecycle workflows (LOCAL/TEST ONLY - no auth yet).

POST /intake/batches                    start intake of a placement file
GET  /intake/batches/{workflow_id}      status, live progress, result
POST /cases/{case_id}/lifecycle         start the case's lifecycle workflow
GET  /cases/{case_id}/lifecycle         status, live progress, result

Authentication arrives with Phase 5 (approvals); until then app/main.py mounts this router only
when APP_ENV is local or test.
"""

from __future__ import annotations

import asyncio
from typing import Any
from uuid import UUID

from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy import select
from temporalio.client import WorkflowExecutionStatus
from temporalio.service import RPCError, RPCStatusCode

from app.api.deps import SessionDep, SettingsDep, TemporalDep
from app.core.config import Settings
from app.core.errors import NotFoundError
from app.db.models import Case
from app.orchestration.starters import start_intake, start_lifecycle
from app.workflows.case_lifecycle import CaseLifecycleWorkflow, lifecycle_workflow_id
from app.workflows.contracts.intake import IntakeProgress, IntakeResult
from app.workflows.contracts.lifecycle import LifecycleProgress, LifecycleResult
from app.workflows.intake import PlacementIntakeWorkflow

router = APIRouter(tags=["intake & case lifecycle (local)"])


class StartIntakeRequest(BaseModel):
    client_code: str
    file_path: str
    lifecycle: bool = False  # start every created case's lifecycle


class WorkflowStarted(BaseModel):
    workflow_id: str
    run_id: str | None
    temporal_ui_url: str


class IntakeStatus(BaseModel):
    workflow_id: str
    status: str
    progress: IntakeProgress | None = None
    result: IntakeResult | None = None


class StartLifecycleRequest(BaseModel):
    workflow_key: str | None = None  # default: the client's configured workflow


class LifecycleStatus(BaseModel):
    workflow_id: str
    status: str
    progress: LifecycleProgress | None = None
    result: LifecycleResult | None = None


def _ui_url(settings: Settings, workflow_id: str) -> str:
    temporal = settings.temporal
    return f"{temporal.ui_url}/namespaces/{temporal.namespace}/workflows/{workflow_id}"


async def _describe(handle: Any, workflow_id: str) -> Any:
    try:
        return await handle.describe()
    except RPCError as exc:
        if exc.status == RPCStatusCode.NOT_FOUND:
            raise NotFoundError(f"Workflow {workflow_id} not found") from None
        raise


@router.post("/intake/batches", status_code=202, response_model=WorkflowStarted)
async def start_intake_batch(
    body: StartIntakeRequest, temporal: TemporalDep, settings: SettingsDep
) -> WorkflowStarted:
    client = await temporal.client()
    handle = await start_intake(
        client,
        settings.temporal,
        client_code=body.client_code,
        file_path=body.file_path,
        lifecycle=body.lifecycle,
    )
    return WorkflowStarted(
        workflow_id=handle.id,
        run_id=handle.result_run_id,
        temporal_ui_url=_ui_url(settings, handle.id),
    )


@router.get("/intake/batches/{workflow_id}", response_model=IntakeStatus)
async def get_intake_batch(workflow_id: str, temporal: TemporalDep) -> IntakeStatus:
    client = await temporal.client()
    handle = client.get_workflow_handle_for(PlacementIntakeWorkflow.run, workflow_id)
    description = await _describe(handle, workflow_id)
    status = description.status
    response = IntakeStatus(workflow_id=workflow_id, status=status.name if status else "UNKNOWN")
    if status == WorkflowExecutionStatus.COMPLETED:
        response.result = await handle.result()
    elif status == WorkflowExecutionStatus.RUNNING:
        try:  # answered by a worker; unknown if none is running
            response.progress = await asyncio.wait_for(
                handle.query(PlacementIntakeWorkflow.progress), timeout=3
            )
        except Exception:
            response.progress = None
    return response


@router.post("/cases/{case_id}/lifecycle", status_code=202, response_model=WorkflowStarted)
async def start_case_lifecycle(
    case_id: UUID,
    body: StartLifecycleRequest,
    temporal: TemporalDep,
    settings: SettingsDep,
    session: SessionDep,
) -> WorkflowStarted:
    if await session.scalar(select(Case.id).where(Case.id == case_id)) is None:
        raise NotFoundError(f"Case {case_id} not found")
    client = await temporal.client()
    handle = await start_lifecycle(
        client, settings.temporal, case_id=case_id, workflow_key=body.workflow_key
    )
    return WorkflowStarted(
        workflow_id=handle.id,
        run_id=handle.result_run_id,
        temporal_ui_url=_ui_url(settings, handle.id),
    )


@router.get("/cases/{case_id}/lifecycle", response_model=LifecycleStatus)
async def get_case_lifecycle(case_id: UUID, temporal: TemporalDep) -> LifecycleStatus:
    client = await temporal.client()
    workflow_id = lifecycle_workflow_id(case_id)
    handle = client.get_workflow_handle_for(CaseLifecycleWorkflow.run, workflow_id)
    description = await _describe(handle, workflow_id)
    status = description.status
    response = LifecycleStatus(workflow_id=workflow_id, status=status.name if status else "UNKNOWN")
    if status == WorkflowExecutionStatus.COMPLETED:
        response.result = await handle.result()
    elif status == WorkflowExecutionStatus.RUNNING:
        try:  # answered by a worker; unknown if none is running
            response.progress = await asyncio.wait_for(
                handle.query(CaseLifecycleWorkflow.progress), timeout=3
            )
        except Exception:
            response.progress = None
    return response
