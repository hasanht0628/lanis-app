"""InboundDocumentWorkflow: one incoming document, from its text to a person's decision.

    extract_text -> the inbound_document agent (durable) -> process_extraction (citations
    checked, case matched, proposal, verification task) -> report_protective (the protective
    events reported UNVERIFIED, so their holds open now - D40, D78) -> wait for a person
    (Update `decide`), escalating once when the firm rule's time runs out (D79) -> done.

The agent decides nothing (D74): its output is data for code; only the person's decision
reports a verified event (through the case lifecycle's own `report_event`). Workflow id
`inbound-<item uuid>`: no PII in ids or metadata.
"""

from __future__ import annotations

import contextlib
from datetime import timedelta
from typing import Any

from pydantic_ai.durable_exec.temporal import PydanticAIWorkflow
from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError

with workflow.unsafe.imports_passed_through():
    from pydantic_ai.exceptions import AgentRunError
    from pydantic_ai.usage import RunUsage

    from app.activities.inbound import InboundActivities
    from app.agents.errors import agent_error_code
    from app.agents.inbound_document.agent import (
        InboundDeps,
        build_document_prompt,
        inbound_document_agent,
    )
    from app.agents.usage import usage_dict
    from app.workflows.contracts.inbound import (
        DecideActivityInput,
        InboundDecisionInput,
        InboundInput,
        InboundProgress,
        InboundResult,
        PrepareInboundInput,
        ProcessInput,
    )

ACTIVITY: dict[str, Any] = {
    "start_to_close_timeout": timedelta(minutes=2),
    "retry_policy": RetryPolicy(
        initial_interval=timedelta(seconds=1),
        maximum_interval=timedelta(seconds=30),
        maximum_attempts=5,
    ),
}


def inbound_workflow_id(item_id: object) -> str:
    return f"inbound-{item_id}"


@workflow.defn(name="InboundDocumentWorkflow")
class InboundDocumentWorkflow(PydanticAIWorkflow):
    __pydantic_ai_agents__ = [inbound_document_agent]  # noqa: RUF012

    def __init__(self) -> None:
        self._item_id: Any = None
        self._state: str = "starting"
        self._due_at: Any = None
        self._escalated = False
        self._deciding = False
        self._decision: dict[str, Any] | None = None

    @workflow.query
    def progress(self) -> InboundProgress:
        return InboundProgress(
            item_id=self._item_id,
            state=self._state,  # type: ignore[arg-type]
            due_at=self._due_at,
            escalated=self._escalated,
            decision=(self._decision or {}).get("action"),
        )

    @workflow.update
    async def decide(self, decision: InboundDecisionInput) -> dict[str, Any]:
        self._deciding = True
        try:
            result: dict[str, Any] = await workflow.execute_activity_method(
                InboundActivities.decide,
                DecideActivityInput(item_id=self._item_id, decision=decision),
                **ACTIVITY,
            )
        finally:
            self._deciding = False
        self._decision = result
        return result

    @decide.validator
    def _validate_decide(self, decision: InboundDecisionInput) -> None:
        if self._state != "waiting":
            raise ValueError(f"This document is not waiting for a decision ({self._state})")
        if self._deciding or self._decision is not None:
            raise ValueError("A decision for this document is already being recorded")

    @workflow.run
    async def run(self, params: InboundInput) -> InboundResult:
        self._item_id = params.item_id
        self._state = "reading"
        readable = await workflow.execute_activity_method(
            InboundActivities.extract_text, params.item_id, **ACTIVITY
        )
        process = ProcessInput(item_id=params.item_id)
        if readable:  # a document with no text layer is never sent to the model
            execution_id = workflow.uuid4()
            prepared = await workflow.execute_activity_method(
                InboundActivities.prepare_agent,
                PrepareInboundInput(item_id=params.item_id, execution_id=execution_id),
                **ACTIVITY,
            )
            spent = RunUsage()
            output, error = None, None
            try:
                run = await inbound_document_agent.run(
                    build_document_prompt(prepared.pages),
                    deps=InboundDeps(pages=tuple(prepared.pages)),
                    instructions=prepared.system_prompt,
                    model_settings=prepared.model_settings,  # type: ignore[arg-type]
                    usage=spent,
                )
                output = run.output.model_dump(mode="json")
            except (AgentRunError, ActivityError) as exc:
                error = agent_error_code(exc)[0]
            process = ProcessInput(
                item_id=params.item_id,
                execution_id=execution_id,
                output=output,
                error_code=error,
                usage=usage_dict(spent),
            )
        processed = await workflow.execute_activity_method(
            InboundActivities.process_extraction, process, **ACTIVITY
        )
        await workflow.execute_activity_method(
            InboundActivities.report_protective, params.item_id, **ACTIVITY
        )
        self._state, self._due_at = "waiting", processed.due_at
        remaining = processed.due_at - workflow.now()
        if remaining > timedelta(0):
            with contextlib.suppress(TimeoutError):
                await workflow.wait_condition(lambda: self._decision is not None, timeout=remaining)
        if self._decision is None and not self._deciding:
            await workflow.execute_activity_method(
                InboundActivities.escalate_overdue, params.item_id, **ACTIVITY
            )
            self._escalated = True
        await workflow.wait_condition(lambda: self._decision is not None)
        self._state = "decided"
        await workflow.wait_condition(workflow.all_handlers_finished)
        assert self._decision is not None
        return InboundResult(item_id=params.item_id, decision=str(self._decision["action"]))
