"""Starting durable workflows - shared by the CLI scripts and the API.

Workflow ids are business keys (Temporal best practice), with explicit policies:
* Intake   `intake-<client>-<sha256 of the file, 16 hex>`: the same file cannot run twice at once
  (conflict: FAIL) and cannot be re-ingested after it completed (reuse: only after a failure).
* Assessment `assess-<case uuid>`: one assessment of a case at a time (conflict: FAIL); a later
  re-assessment is allowed (reuse: ALLOW_DUPLICATE).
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
from app.workflows.case_assessment import CaseAssessmentWorkflow, assessment_workflow_id
from app.workflows.contracts.assessment import AssessCaseInput
from app.workflows.contracts.intake import IntakeInput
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
    assess: bool = False,
) -> WorkflowHandle[Any, Any]:
    # The worker reads the file: pass an absolute path.
    path = await asyncio.to_thread(lambda: Path(file_path).expanduser().resolve())
    if not await asyncio.to_thread(path.is_file):
        raise NotFoundError(f"File not found: {file_path}")
    workflow_id = await intake_workflow_id(client_code, path)
    try:
        return await client.start_workflow(
            PlacementIntakeWorkflow.run,
            IntakeInput(client_code=client_code, file_path=str(path), assess=assess),
            id=workflow_id,
            task_queue=settings.task_queue,
            id_conflict_policy=WorkflowIDConflictPolicy.FAIL,
            id_reuse_policy=WorkflowIDReusePolicy.ALLOW_DUPLICATE_FAILED_ONLY,
        )
    except WorkflowAlreadyStartedError:
        raise ConflictError(
            f"This file is already being processed or was already ingested ({workflow_id})"
        ) from None


async def start_assessment(
    client: Client, settings: TemporalSettings, *, case_id: UUID
) -> WorkflowHandle[Any, Any]:
    workflow_id = assessment_workflow_id(case_id)
    try:
        return await client.start_workflow(
            CaseAssessmentWorkflow.run,
            AssessCaseInput(case_id=case_id),
            id=workflow_id,
            task_queue=settings.task_queue,
            id_conflict_policy=WorkflowIDConflictPolicy.FAIL,
            id_reuse_policy=WorkflowIDReusePolicy.ALLOW_DUPLICATE,
        )
    except WorkflowAlreadyStartedError:
        raise ConflictError(f"Case {case_id} is already being assessed ({workflow_id})") from None
