"""CaseAssessmentWorkflow: assess -> propose -> human approval (durable wait) -> act.

  1. prepare (activity) - agent definition, run record with this workflow's ids
  2. agent run (durable): the agent reads the case with read-only tools (each tool call and model
     request is a Temporal activity) and recommends ONE action
  3. record_proposal (activity) - assessment event + `agent_tasks` row (+ `approvals` row if the
     firm rule requires approval). No rule -> denied; insufficient_information -> nothing to do.
  4. wait for the reviewer - `workflow.wait_condition`: no worker is held while waiting, and the
     wait survives worker restarts
  5. the decision arrives as a Temporal UPDATE (`submit_decision`): validated, then persisted to
     PostgreSQL by an activity (role-checked + approvals trigger) BEFORE the workflow continues.
     The decision is in Temporal history and the DB together - no gap where one knows and the
     other doesn't.
  6. approve -> execute_action re-checks approval, rule and case holds NOW, then acts (or blocks);
     reject -> close_task, nothing executed; request_changes -> close_task, re-run the agent with
     the reviewer's feedback (bounded by max_revisions).
Workflow id `assess-<case uuid>`: one assessment of a case at a time.
"""

from __future__ import annotations

from datetime import timedelta
from uuid import UUID

from pydantic_ai.durable_exec.temporal import PydanticAIWorkflow
from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError

with workflow.unsafe.imports_passed_through():
    from pydantic_ai.exceptions import AgentRunError

    from app.activities.assessment import AssessmentActivities
    from app.agents.case_assessment.agent import (
        build_instructions,
        build_user_prompt,
        case_assessment_agent,
    )
    from app.agents.case_assessment.contracts import AssessmentDeps
    from app.agents.errors import agent_error_code
    from app.workflows.contracts.assessment import (
        AssessCaseInput,
        AssessCaseResult,
        AssessmentProgress,
        DecisionInput,
        DecisionRecorded,
        PrepareAssessmentInput,
        RecordFailureInput,
        RecordProposalInput,
        TaskInput,
    )

DB_ACTIVITY = {
    "start_to_close_timeout": timedelta(minutes=2),
    "retry_policy": RetryPolicy(
        initial_interval=timedelta(seconds=1),
        maximum_interval=timedelta(seconds=30),
        maximum_attempts=5,
    ),
}


def assessment_workflow_id(case_id: object) -> str:
    return f"assess-{case_id}"


@workflow.defn(name="CaseAssessmentWorkflow")
class CaseAssessmentWorkflow(PydanticAIWorkflow):
    __pydantic_ai_agents__ = [case_assessment_agent]  # noqa: RUF012

    def __init__(self) -> None:
        self._round = 0
        self._stage: str = "assessing"
        self._task_id: UUID | None = None
        self._pending_approval_id: UUID | None = None
        self._deciding = False
        self._decision: DecisionRecorded | None = None
        self._feedback: str | None = None

    # ------------------------------------------------------------ reviewer decision (Update)

    @workflow.update
    async def submit_decision(self, decision: DecisionInput) -> DecisionRecorded:
        self._deciding = True
        try:
            recorded = await workflow.execute_activity_method(
                AssessmentActivities.record_decision,
                decision,
                **DB_ACTIVITY,  # type: ignore[arg-type]
            )
        finally:
            self._deciding = False
        self._feedback = decision.notes
        self._decision = recorded
        return recorded

    @submit_decision.validator
    def _validate_decision(self, decision: DecisionInput) -> None:
        if self._pending_approval_id is None:
            raise ValueError("No approval is pending for this workflow")
        if decision.approval_id != self._pending_approval_id:
            raise ValueError("This approval is not the one pending for this workflow")
        if self._decision is not None or self._deciding:
            raise ValueError("A decision for this approval was already submitted")

    @workflow.query
    def progress(self) -> AssessmentProgress:
        return AssessmentProgress(
            stage=self._stage,  # type: ignore[arg-type]
            round=self._round,
            pending_approval_id=self._pending_approval_id,
            task_id=self._task_id,
        )

    # ------------------------------------------------------------ main flow

    @workflow.run
    async def run(self, params: AssessCaseInput) -> AssessCaseResult:
        result = await self._run(params)
        # Let an in-flight decision handler finish before the workflow completes.
        await workflow.wait_condition(workflow.all_handlers_finished)
        return result

    async def _run(self, params: AssessCaseInput) -> AssessCaseResult:
        usage_total: dict[str, int] = {}
        revision_of: UUID | None = None
        while True:
            self._round += 1
            self._stage = "assessing"
            prepared = await workflow.execute_activity_method(
                AssessmentActivities.prepare,
                PrepareAssessmentInput(case_id=params.case_id, execution_id=workflow.uuid4()),
                **DB_ACTIVITY,  # type: ignore[arg-type]
            )
            try:
                run = await case_assessment_agent.run(
                    build_user_prompt(params.case_id),
                    deps=AssessmentDeps(case_id=params.case_id),
                    instructions=build_instructions(prepared.system_prompt, self._feedback),
                    model_settings=prepared.model_settings,  # type: ignore[arg-type]
                )
            # Refusal, invalid output, or model errors after Temporal's retries (an ActivityError
            # when the error crossed an activity boundary).
            except (AgentRunError, ActivityError) as exc:
                error_code, _ = agent_error_code(exc)
                await workflow.execute_activity_method(
                    AssessmentActivities.record_failure,
                    RecordFailureInput(prepared=prepared, error_code=error_code),
                    **DB_ACTIVITY,  # type: ignore[arg-type]
                )
                return self._finish(params, "failed", detail=error_code, usage=usage_total)

            usage = {
                "input_tokens": run.usage.input_tokens,
                "output_tokens": run.usage.output_tokens,
                "requests": run.usage.requests,
            }
            for key, value in usage.items():
                usage_total[key] = usage_total.get(key, 0) + value
            proposal = await workflow.execute_activity_method(
                AssessmentActivities.record_proposal,
                RecordProposalInput(
                    prepared=prepared,
                    assessment=run.output,
                    usage=usage,
                    revision_of_task_id=revision_of,
                ),
                **DB_ACTIVITY,  # type: ignore[arg-type]
            )
            self._task_id = proposal.task_id
            if proposal.approval_id is None:
                return self._finish(
                    params,
                    proposal.outcome_if_no_approval or "no_action",
                    task_id=proposal.task_id,
                    event_id=proposal.case_event_id,
                    detail=proposal.action,
                    usage=usage_total,
                )

            # Durable wait: no worker is occupied; survives restarts; resumes on the Update.
            self._stage = "awaiting_approval"
            self._pending_approval_id = proposal.approval_id
            self._decision = None
            await workflow.wait_condition(lambda: self._decision is not None)
            decision = self._decision
            assert decision is not None
            self._pending_approval_id = None
            task = TaskInput(task_id=proposal.task_id, approval_id=proposal.approval_id)

            if decision.status == "approved":
                self._stage = "executing"
                outcome = await workflow.execute_activity_method(
                    AssessmentActivities.execute_action,
                    task,
                    **DB_ACTIVITY,  # type: ignore[arg-type]
                )
                return self._finish(
                    params,
                    outcome.outcome,
                    task_id=proposal.task_id,
                    approval_id=proposal.approval_id,
                    event_id=proposal.case_event_id,
                    detail=outcome.detail,
                    usage=usage_total,
                )

            await workflow.execute_activity_method(
                AssessmentActivities.close_task,
                task,
                **DB_ACTIVITY,  # type: ignore[arg-type]
            )
            if decision.status == "rejected":
                return self._finish(
                    params,
                    "rejected",
                    task_id=proposal.task_id,
                    approval_id=proposal.approval_id,
                    event_id=proposal.case_event_id,
                    usage=usage_total,
                )
            if self._round > params.max_revisions:  # changes requested too many times
                return self._finish(
                    params,
                    "revision_limit",
                    task_id=proposal.task_id,
                    approval_id=proposal.approval_id,
                    usage=usage_total,
                )
            revision_of = proposal.task_id  # re-run with the reviewer's feedback

    def _finish(
        self,
        params: AssessCaseInput,
        outcome: str,
        *,
        task_id: UUID | None = None,
        approval_id: UUID | None = None,
        event_id: UUID | None = None,
        detail: str = "",
        usage: dict[str, int] | None = None,
    ) -> AssessCaseResult:
        self._stage = "done"
        return AssessCaseResult(
            case_id=params.case_id,
            outcome=outcome,  # type: ignore[arg-type]
            rounds=self._round,
            task_id=task_id,
            approval_id=approval_id,
            case_event_id=event_id,
            detail=detail,
            usage=usage or {},
        )
