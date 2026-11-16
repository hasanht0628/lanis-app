"""Durable placement intake.

PlacementIntakeWorkflow (one per file; id = `intake-<client>-<file sha256 prefix>`, so the same
file cannot be ingested twice at once):
  register the batch once -> process one PAGE of placements as child workflows (bounded
  concurrency) -> continue-as-new with the next offset (Temporal "batch iterator" pattern: history
  stays small for any file size) -> complete the batch.

PlacementWorkflow (one per placement; id = `<parent id>-<case id>`):
  load notes -> Notes Extraction Agent (each model call = Temporal activity, retried by Temporal)
  -> decide + persist (activity, idempotent) -> optionally CaseAssessmentWorkflow (assess=true)
  and/or CaseLifecycleWorkflow (lifecycle=true) as detached children.
A placement whose extraction fails after retries is decided as FLAG `extraction_failed`.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta

from pydantic_ai.durable_exec.temporal import PydanticAIWorkflow
from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError, ChildWorkflowError
from temporalio.workflow import ParentClosePolicy

with workflow.unsafe.imports_passed_through():
    from pydantic_ai.exceptions import AgentRunError

    from app.activities.intake import IntakeActivities
    from app.agents.errors import agent_error_code
    from app.agents.notes_extraction.agent import (
        ExtractionDeps,
        build_notes_prompt,
        notes_extraction_agent,
    )
    from app.agents.notes_extraction.contracts import FactError, to_notes_facts
    from app.workflows.case_assessment import CaseAssessmentWorkflow, assessment_workflow_id
    from app.workflows.case_lifecycle import CaseLifecycleWorkflow, lifecycle_workflow_id
    from app.workflows.contracts.assessment import AssessCaseInput
    from app.workflows.contracts.intake import (
        CaseResult,
        CompleteBatchInput,
        DecideInput,
        IntakeInput,
        IntakeProgress,
        IntakeResult,
        ListPlacementsInput,
        LoadNotesInput,
        PlacementInput,
        PlacementNotes,
        RegisterBatchInput,
        StartExtractionInput,
    )
    from app.workflows.contracts.lifecycle import LifecycleInput

_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=1),
    maximum_interval=timedelta(seconds=30),
    maximum_attempts=5,
)
DB_ACTIVITY = {"start_to_close_timeout": timedelta(minutes=2), "retry_policy": _RETRY}
REGISTER_ACTIVITY = {"start_to_close_timeout": timedelta(minutes=15), "retry_policy": _RETRY}


@workflow.defn(name="PlacementWorkflow")
class PlacementWorkflow(PydanticAIWorkflow):
    __pydantic_ai_agents__ = [notes_extraction_agent]  # noqa: RUF012

    @workflow.run
    async def run(self, params: PlacementInput) -> CaseResult:
        notes = await workflow.execute_activity_method(
            IntakeActivities.load_notes,
            LoadNotesInput(batch_id=params.batch_id, case_id=params.case_id),
            **DB_ACTIVITY,  # type: ignore[arg-type]
        )
        result = notes.decided or await self._extract_and_decide(params, notes)

        if params.assess and result.case_created and result.case_id is not None:
            # Started, not awaited: an assessment may wait days for a reviewer. ABANDON keeps it
            # running independently when this placement workflow completes.
            await workflow.start_child_workflow(
                CaseAssessmentWorkflow.run,
                AssessCaseInput(case_id=result.case_id),
                id=assessment_workflow_id(result.case_id),
                parent_close_policy=ParentClosePolicy.ABANDON,
            )
        if params.lifecycle and result.case_created and result.case_id is not None:
            # The case's lifecycle runs for weeks or months, independently of intake.
            await workflow.start_child_workflow(
                CaseLifecycleWorkflow.run,
                LifecycleInput(case_id=result.case_id),
                id=lifecycle_workflow_id(result.case_id),
                parent_close_policy=ParentClosePolicy.ABANDON,
            )
        return result

    async def _extract_and_decide(
        self, params: PlacementInput, notes: PlacementNotes
    ) -> CaseResult:
        facts, error_code, execution_id, usage = None, "no_notes", None, {}
        if notes.notes:
            execution_id = workflow.uuid4()
            prepared = await workflow.execute_activity_method(
                IntakeActivities.start_extraction,
                StartExtractionInput(
                    anchor_record_id=notes.anchor_record_id,
                    execution_id=execution_id,
                ),
                **DB_ACTIVITY,  # type: ignore[arg-type]
            )
            try:
                run = await notes_extraction_agent.run(
                    build_notes_prompt(notes.notes),  # type: ignore[arg-type]
                    deps=ExtractionDeps(note_lines=frozenset(n.line for n in notes.notes)),
                    instructions=prepared.system_prompt,
                    model_settings=prepared.model_settings,  # type: ignore[arg-type]
                )
                facts, error_code = to_notes_facts(run.output), None
                usage = {
                    "input_tokens": run.usage.input_tokens,
                    "output_tokens": run.usage.output_tokens,
                    "requests": run.usage.requests,
                }
            except (AgentRunError, ActivityError, FactError) as exc:
                error_code = (
                    "invalid_output" if isinstance(exc, FactError) else agent_error_code(exc)[0]
                )
        return await workflow.execute_activity_method(
            IntakeActivities.decide_placement,
            DecideInput(
                batch_id=params.batch_id,
                case_id=params.case_id,
                facts=facts,
                error_code=error_code,
                execution_id=execution_id,
                usage=usage,
            ),
            **DB_ACTIVITY,  # type: ignore[arg-type]
        )


@workflow.defn(name="PlacementIntakeWorkflow")
class PlacementIntakeWorkflow:
    def __init__(self) -> None:
        self._progress = IntakeProgress(batch_id=None, processed=0, total=0, outcomes={})

    @workflow.query
    def progress(self) -> IntakeProgress:
        return self._progress

    @workflow.run
    async def run(self, params: IntakeInput) -> IntakeResult:
        state = params.model_copy(deep=True)
        if state.batch_id is None:
            batch_id = workflow.uuid4()
            info = await workflow.execute_activity_method(
                IntakeActivities.register_batch,
                RegisterBatchInput(
                    client_code=state.client_code, file_path=state.file_path, batch_id=batch_id
                ),
                **REGISTER_ACTIVITY,  # type: ignore[arg-type]
            )
            state.batch_id, state.placement_count = info.batch_id, info.placement_count
        assert state.batch_id is not None
        self._report(state)

        page = await workflow.execute_activity_method(
            IntakeActivities.list_placements,
            ListPlacementsInput(
                batch_id=state.batch_id, offset=state.offset, limit=state.page_size
            ),
            **DB_ACTIVITY,  # type: ignore[arg-type]
        )
        semaphore = asyncio.Semaphore(state.concurrency)
        parent_id = workflow.info().workflow_id

        async def process(case_id: str) -> None:
            async with semaphore:
                try:
                    result = await workflow.execute_child_workflow(
                        PlacementWorkflow.run,
                        PlacementInput(
                            batch_id=state.batch_id,
                            case_id=case_id,
                            assess=state.assess,
                            lifecycle=state.lifecycle,
                        ),
                        id=f"{parent_id}-{case_id}",
                    )
                    state.outcomes[result.outcome] = state.outcomes.get(result.outcome, 0) + 1
                    for key, value in result.usage.items():
                        state.usage[key] = state.usage.get(key, 0) + value
                except ChildWorkflowError:
                    state.failed_placements.append(case_id)
                state.offset += 1
                self._report(state)

        start = state.offset
        await asyncio.gather(*(process(case_id) for case_id in page))
        state.offset = start + len(page)

        if state.offset < state.placement_count and page:
            workflow.continue_as_new(state)

        summary = await workflow.execute_activity_method(
            IntakeActivities.complete_batch,
            CompleteBatchInput(batch_id=state.batch_id, usage=state.usage),
            **DB_ACTIVITY,  # type: ignore[arg-type]
        )
        return IntakeResult(
            batch_id=state.batch_id,
            placements=summary.placements,
            outcomes=state.outcomes,
            usage=state.usage,
            failed_placements=state.failed_placements,
        )

    def _report(self, state: IntakeInput) -> None:
        self._progress = IntakeProgress(
            batch_id=state.batch_id,
            processed=state.offset,
            total=state.placement_count,
            outcomes=dict(state.outcomes),
        )
