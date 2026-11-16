"""CaseAssessmentWorkflow: one durable Case Assessment Agent run for one case.

prepare (activity) -> agent run (each model call = Temporal activity, retried by Temporal)
-> record success / failure (activity). The run id comes from `workflow.uuid4()` (deterministic),
so retries and replays never create a second run record or a second assessment.
Workflow id: `assess-<case uuid>` - Temporal refuses a second concurrent assessment of a case.
"""

from __future__ import annotations

from datetime import timedelta

from pydantic_ai.durable_exec.temporal import PydanticAIWorkflow
from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError

with workflow.unsafe.imports_passed_through():
    from pydantic_ai.exceptions import AgentRunError

    from app.activities.assessment import AssessmentActivities
    from app.agents.case_assessment.agent import (
        AssessmentDeps,
        build_user_prompt,
        case_assessment_agent,
    )
    from app.agents.errors import agent_error_code
    from app.workflows.contracts.assessment import (
        AssessCaseInput,
        AssessCaseResult,
        PrepareAssessmentInput,
        RecordFailureInput,
        RecordSuccessInput,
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

    @workflow.run
    async def run(self, params: AssessCaseInput) -> AssessCaseResult:
        execution_id = workflow.uuid4()
        prepared = await workflow.execute_activity_method(
            AssessmentActivities.prepare,
            PrepareAssessmentInput(case_id=params.case_id, execution_id=execution_id),
            **DB_ACTIVITY,  # type: ignore[arg-type]
        )
        if prepared.completed_event_id is not None:
            return AssessCaseResult(
                case_id=params.case_id,
                status="completed",
                execution_id=execution_id,
                case_event_id=prepared.completed_event_id,
            )

        try:
            run = await case_assessment_agent.run(
                build_user_prompt(prepared.context),
                deps=AssessmentDeps(context=prepared.context),
                instructions=prepared.system_prompt,
                model_settings=prepared.model_settings,  # type: ignore[arg-type]
            )
        # Refusal, invalid output, or model errors after Temporal's retries (an ActivityError when
        # the error crossed the model activity boundary).
        except (AgentRunError, ActivityError) as exc:
            error_code, _ = agent_error_code(exc)
            await workflow.execute_activity_method(
                AssessmentActivities.record_failure,
                RecordFailureInput(prepared=prepared, error_code=error_code),
                **DB_ACTIVITY,  # type: ignore[arg-type]
            )
            return AssessCaseResult(
                case_id=params.case_id,
                status="failed",
                execution_id=execution_id,
                error_code=error_code,
            )

        usage = {
            "input_tokens": run.usage.input_tokens,
            "output_tokens": run.usage.output_tokens,
            "requests": run.usage.requests,
        }
        event_id = await workflow.execute_activity_method(
            AssessmentActivities.record_success,
            RecordSuccessInput(prepared=prepared, assessment=run.output, usage=usage),
            **DB_ACTIVITY,  # type: ignore[arg-type]
        )
        return AssessCaseResult(
            case_id=params.case_id,
            status="completed",
            execution_id=execution_id,
            case_event_id=event_id,
            usage=usage,
        )
