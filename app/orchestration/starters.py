"""Starting durable workflows - shared by the CLI scripts and the API.

Workflow ids are business keys (Temporal best practice), with explicit policies:
* Intake   `intake-<client>-<sha256 of the file, 16 hex>`: the same file cannot run twice at once
  (conflict: FAIL) and cannot be re-ingested after it completed (reuse: only after a failure).
* Lifecycle `lifecycle-<case uuid>`: one lifecycle per case at a time (conflict: FAIL); restarting
  is only allowed after a run failed or was terminated (a completed lifecycle is not re-run).
"""

from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path
from typing import Any
from uuid import UUID

from temporalio.client import Client, WorkflowHandle
from temporalio.common import WorkflowIDConflictPolicy, WorkflowIDReusePolicy
from temporalio.exceptions import WorkflowAlreadyStartedError

from app.core.config import TemporalSettings
from app.core.errors import ConflictError, NotFoundError
from app.workflows.case_lifecycle import CaseLifecycleWorkflow, lifecycle_workflow_id
from app.workflows.contracts.intake import IntakeInput
from app.workflows.contracts.lifecycle import LifecycleInput
from app.workflows.intake import PlacementIntakeWorkflow


async def intake_workflow_id(client_code: str, path: Path) -> str:
    digest = await asyncio.to_thread(lambda: hashlib.sha256(path.read_bytes()).hexdigest())
    return f"intake-{client_code}-{digest[:16]}"


async def start_intake(
    client: Client,
    settings: TemporalSettings,
    *,
    client_code: str,
    file_path: str,
    lifecycle: bool = False,
) -> WorkflowHandle[Any, Any]:
    # The worker reads the file: pass an absolute path.
    path = await asyncio.to_thread(lambda: Path(file_path).expanduser().resolve())
    if not await asyncio.to_thread(path.is_file):
        raise NotFoundError(f"File not found: {file_path}")
    workflow_id = await intake_workflow_id(client_code, path)
    try:
        return await client.start_workflow(
            PlacementIntakeWorkflow.run,
            IntakeInput(client_code=client_code, file_path=str(path), lifecycle=lifecycle),
            id=workflow_id,
            task_queue=settings.task_queue,
            id_conflict_policy=WorkflowIDConflictPolicy.FAIL,
            id_reuse_policy=WorkflowIDReusePolicy.ALLOW_DUPLICATE_FAILED_ONLY,
        )
    except WorkflowAlreadyStartedError:
        raise ConflictError(
            f"This file is already being processed or was already ingested ({workflow_id})"
        ) from None


async def start_lifecycle(
    client: Client,
    settings: TemporalSettings,
    *,
    case_id: UUID,
    workflow_key: str | None = None,
) -> WorkflowHandle[Any, Any]:
    workflow_id = lifecycle_workflow_id(case_id)
    try:
        return await client.start_workflow(
            CaseLifecycleWorkflow.run,
            LifecycleInput(case_id=case_id, workflow_key=workflow_key),
            id=workflow_id,
            task_queue=settings.task_queue,
            id_conflict_policy=WorkflowIDConflictPolicy.FAIL,
            id_reuse_policy=WorkflowIDReusePolicy.ALLOW_DUPLICATE_FAILED_ONLY,
        )
    except WorkflowAlreadyStartedError:
        raise ConflictError(
            f"Case {case_id} already has a lifecycle (running or completed): {workflow_id}"
        ) from None


async def start_inbound(
    client: Client, settings: TemporalSettings, item_id: UUID
) -> WorkflowHandle[Any, Any]:
    """`inbound-<item uuid>`: one run per inbound document (the same file is the same item)."""
    from app.workflows.contracts.inbound import InboundInput
    from app.workflows.inbound import InboundDocumentWorkflow, inbound_workflow_id

    try:
        return await client.start_workflow(
            InboundDocumentWorkflow.run,
            InboundInput(item_id=item_id),
            id=inbound_workflow_id(item_id),
            task_queue=settings.task_queue,
            id_conflict_policy=WorkflowIDConflictPolicy.FAIL,
            id_reuse_policy=WorkflowIDReusePolicy.ALLOW_DUPLICATE_FAILED_ONLY,
        )
    except WorkflowAlreadyStartedError:
        raise ConflictError(f"This document is already being processed ({item_id})") from None
