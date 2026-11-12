"""Diagnostic workflow endpoints (local/test environments only).

POST /workflows/hello                 start a HelloWorkflow
GET  /workflows/hello/{workflow_id}   status, current stage and result
"""

from __future__ import annotations

import asyncio
from uuid import uuid4

import structlog
from fastapi import APIRouter
from pydantic import BaseModel
from temporalio.client import WorkflowExecutionStatus
from temporalio.service import RPCError, RPCStatusCode

from app.api.deps import SettingsDep, TemporalDep
from app.core.errors import NotFoundError
from app.orchestration.constants import WorkflowIds
from app.workflows.contracts.hello import HelloInput, HelloResult
from app.workflows.hello import HelloWorkflow

router = APIRouter(prefix="/workflows", tags=["workflows (diagnostic)"])
log = structlog.get_logger(__name__)


class WorkflowStarted(BaseModel):
    workflow_id: str
    run_id: str | None
    temporal_ui_url: str


class HelloStatus(BaseModel):
    workflow_id: str
    run_id: str
    status: str
    stage: str | None = None
    result: HelloResult | None = None


@router.post("/hello", status_code=202, response_model=WorkflowStarted)
async def start_hello(
    body: HelloInput, temporal: TemporalDep, settings: SettingsDep
) -> WorkflowStarted:
    client = await temporal.client()
    workflow_id = WorkflowIds.hello(uuid4())
    handle = await client.start_workflow(
        HelloWorkflow.run,
        body,
        id=workflow_id,
        task_queue=settings.temporal.task_queue,
    )
    log.info("workflow.started", workflow_id=workflow_id, run_id=handle.result_run_id)
    return WorkflowStarted(
        workflow_id=workflow_id,
        run_id=handle.result_run_id,
        temporal_ui_url=(
            f"{settings.temporal.ui_url}/namespaces/{settings.temporal.namespace}"
            f"/workflows/{workflow_id}"
        ),
    )


@router.get("/hello/{workflow_id}", response_model=HelloStatus)
async def get_hello(workflow_id: str, temporal: TemporalDep) -> HelloStatus:
    client = await temporal.client()
    handle = client.get_workflow_handle_for(HelloWorkflow.run, workflow_id)
    try:
        description = await handle.describe()
    except RPCError as exc:
        if exc.status == RPCStatusCode.NOT_FOUND:
            raise NotFoundError(f"Workflow {workflow_id} not found") from None
        raise

    status = description.status
    stage: str | None = None
    result: HelloResult | None = None
    if status == WorkflowExecutionStatus.COMPLETED:
        result = await handle.result()
    elif status == WorkflowExecutionStatus.RUNNING:
        # Queries are answered by a worker; if none is running, report the stage as unknown.
        try:
            stage = await asyncio.wait_for(handle.query(HelloWorkflow.stage), timeout=3)
        except Exception:
            stage = None

    return HelloStatus(
        workflow_id=workflow_id,
        run_id=description.run_id,
        status=status.name if status else "UNKNOWN",
        stage=stage,
        result=result,
    )
