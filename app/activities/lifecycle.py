"""Case lifecycle activities: thin wrappers over app/services/lifecycle*.py (all idempotent)."""

from __future__ import annotations

from uuid import UUID

from temporalio import activity

from app.core.config import Settings
from app.db.session import Database
from app.services import (
    approvals,
    deadlines,
    document_approvals,
    events,
    lifecycle,
    lifecycle_steps,
)
from app.workflows.contracts.approvals import DecisionInput, DecisionRecorded
from app.workflows.contracts.lifecycle import (
    AwaitInput,
    AwaitOpened,
    BackgroundClock,
    BackgroundElapsedInput,
    BackgroundInput,
    BeginStepInput,
    CloseDeadlineInput,
    DeadlineInfo,
    DeadlineInput,
    DocumentApprovalInput,
    DocumentApprovalRequest,
    EscalateInput,
    EventRecorded,
    FinishPlanInput,
    FinishStepInput,
    GateInput,
    GateResult,
    HoldRef,
    HoldReleased,
    OpenHoldInput,
    PlanStarted,
    PrepareAgentInput,
    PreparedAgent,
    RecordAgentFailureInput,
    RecordAgentResultInput,
    RecordEventInput,
    RecordResumeInput,
    ReleaseHoldRequest,
    RequestApprovalInput,
    ResumeRecorded,
    StartPlanInput,
    StepInput,
    StepResult,
)


class LifecycleActivities:
    def __init__(self, db: Database, settings: Settings) -> None:
        self._db = db
        self._settings = settings

    # ------------------------------------------------------------ plan / steps / gate

    @activity.defn(name="lifecycle.start_plan")
    async def start_plan(self, params: StartPlanInput) -> PlanStarted:
        return await lifecycle.start_plan(self._db, params, workflow_id=activity.info().workflow_id)

    @activity.defn(name="lifecycle.begin_step")
    async def begin_step(self, params: BeginStepInput) -> None:
        await lifecycle.begin_step(self._db, params)

    @activity.defn(name="lifecycle.finish_step")
    async def finish_step(self, params: FinishStepInput) -> None:
        await lifecycle.finish_step(self._db, params)

    @activity.defn(name="lifecycle.can_act")
    async def can_act(self, params: GateInput) -> GateResult:
        return await lifecycle.can_act(self._db, params)

    @activity.defn(name="lifecycle.finish_plan")
    async def finish_plan(self, params: FinishPlanInput) -> None:
        await lifecycle.finish_plan(self._db, params)

    # ------------------------------------------------------------ step kinds

    @activity.defn(name="lifecycle.run_check")
    async def run_check(self, params: StepInput) -> StepResult:
        return await lifecycle_steps.run_check(self._db, params)

    @activity.defn(name="lifecycle.call_integration")
    async def call_integration(self, params: StepInput) -> StepResult:
        return await lifecycle_steps.call_integration(self._db, self._settings, params)

    @activity.defn(name="lifecycle.generate_document")
    async def generate_document(self, params: StepInput) -> StepResult:
        return await lifecycle_steps.generate_document(self._db, self._settings, params)

    @activity.defn(name="lifecycle.run_action")
    async def run_action(self, params: StepInput) -> StepResult:
        return await lifecycle_steps.run_action(self._db, params)

    @activity.defn(name="lifecycle.open_deadline")
    async def open_deadline(self, params: DeadlineInput) -> DeadlineInfo:
        return await lifecycle_steps.open_deadline(self._db, params)

    @activity.defn(name="lifecycle.complete_deadline")
    async def complete_deadline(self, deadline_id: UUID) -> None:
        await lifecycle_steps.complete_deadline(self._db, deadline_id)

    # ------------------------------------------------------------ approvals

    @activity.defn(name="lifecycle.request_approval")
    async def request_approval(self, params: RequestApprovalInput) -> UUID:
        return await lifecycle.request_approval(self._db, params)

    @activity.defn(name="lifecycle.open_await")
    async def open_await(self, params: AwaitInput) -> AwaitOpened:
        return await deadlines.open_await(self._db, params)

    @activity.defn(name="lifecycle.close_deadline")
    async def close_deadline(self, params: CloseDeadlineInput) -> None:
        await deadlines.close_deadline(self._db, params)

    @activity.defn(name="lifecycle.open_background")
    async def open_background(self, params: BackgroundInput) -> BackgroundClock:
        return await deadlines.open_background(self._db, params)

    @activity.defn(name="lifecycle.background_elapsed")
    async def background_elapsed(self, params: BackgroundElapsedInput) -> None:
        await deadlines.background_elapsed(self._db, params)

    @activity.defn(name="lifecycle.record_event")
    async def record_event(self, params: RecordEventInput) -> EventRecorded:
        return await events.record_event(self._db, params)

    @activity.defn(name="lifecycle.request_document_approval")
    async def request_document_approval(
        self, params: DocumentApprovalInput
    ) -> DocumentApprovalRequest:
        return await document_approvals.request_document_approval(self._db, self._settings, params)

    @activity.defn(name="lifecycle.withdraw_approval")
    async def withdraw_approval(self, approval_id: UUID) -> None:
        await lifecycle.withdraw_approval(self._db, approval_id)

    @activity.defn(name="lifecycle.record_decision")
    async def record_decision(self, params: DecisionInput) -> DecisionRecorded:
        return await approvals.record_decision(self._db, params, settings=self._settings)

    # ------------------------------------------------------------ holds / escalation

    @activity.defn(name="lifecycle.open_hold")
    async def open_hold(self, params: OpenHoldInput) -> HoldRef:
        return await lifecycle.open_hold(self._db, params)

    @activity.defn(name="lifecycle.active_holds")
    async def active_holds(self, case_id: UUID) -> list[HoldRef]:
        return await lifecycle.active_holds(self._db, case_id)

    @activity.defn(name="lifecycle.release_hold")
    async def release_hold(self, params: ReleaseHoldRequest) -> HoldReleased:
        return await lifecycle.release_hold(self._db, params)

    @activity.defn(name="lifecycle.escalate")
    async def escalate(self, params: EscalateInput) -> None:
        await lifecycle.escalate(self._db, params)

    @activity.defn(name="lifecycle.record_resume")
    async def record_resume(self, params: RecordResumeInput) -> ResumeRecorded:
        return await lifecycle.record_resume(self._db, params)

    # ------------------------------------------------------------ agent steps

    @activity.defn(name="lifecycle.prepare_agent")
    async def prepare_agent(self, params: PrepareAgentInput) -> PreparedAgent:
        return await lifecycle.prepare_agent(
            self._db, params, llm=self._settings.llm, workflow_id=activity.info().workflow_id
        )

    @activity.defn(name="lifecycle.record_agent_result")
    async def record_agent_result(self, params: RecordAgentResultInput) -> StepResult:
        return await lifecycle.record_agent_result(self._db, params)

    @activity.defn(name="lifecycle.record_agent_failure")
    async def record_agent_failure(self, params: RecordAgentFailureInput) -> None:
        await lifecycle.record_agent_failure(self._db, params)

    def all(self) -> list[object]:
        return [
            self.start_plan,
            self.begin_step,
            self.finish_step,
            self.can_act,
            self.finish_plan,
            self.run_check,
            self.call_integration,
            self.generate_document,
            self.request_document_approval,
            self.open_await,
            self.close_deadline,
            self.open_background,
            self.background_elapsed,
            self.record_event,
            self.run_action,
            self.open_deadline,
            self.complete_deadline,
            self.request_approval,
            self.withdraw_approval,
            self.record_decision,
            self.open_hold,
            self.active_holds,
            self.release_hold,
            self.escalate,
            self.record_resume,
            self.prepare_agent,
            self.record_agent_result,
            self.record_agent_failure,
        ]
