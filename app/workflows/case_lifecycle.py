"""CaseLifecycleWorkflow: runs ONE case through a versioned workflow definition (an interpreter).

The definition (workflow_definitions/*.yaml -> `workflow_definitions`) is DATA, loaded once by an
activity and pinned for the whole run (its id is carried across continue-as-new), so editing the
YAML never changes a case that already started. This code is generic: it knows step KINDS, not
stages.

Per step:  begin (task row) -> gate (holds + sign-off rules, `can_act`) -> run -> outcome ->
           the definition's transition (next / step / stage / hold / end / escalate) -> finish.
Step kinds: check, integration (vendor), document (locked template), action, wait (durable timer
from a firm rule), approval (durable wait for a person, decision as a Temporal Update) and agent
(PydanticAI durable agent; the outcome is computed by code from its output).

People interact through Updates (each validated, then persisted by an activity):
  submit_decision  approve / reject / request changes on the pending approval
  report_event     something happened (dispute, bankruptcy notice...) -> opens a hold; a hold with
                   `on_open` interrupts the current step and routes the case
  release_hold     role-checked release (roles from the definition); blocked steps re-check
  resume           an escalated case continues where a person says
A step whose capabilities are restricted by an active hold WAITS (no worker held) until a hold is
released. A missing sign-off (`lifecycle.signoff.*` rules) or an unhandled failure escalates.
Background deadlines (`background:` in the definition, docs/litigation.md c) run beside the main
path as durable timers: a verified starting event opens one, a closing event cancels it, and if
it runs out it escalates (or opens a hold). They are carried across continue-as-new, and a
lifecycle that reaches an ending keeps running until its open background deadlines are closed
(one that runs out after the ending leaves a task for a person).
Workflow id `lifecycle-<case uuid>`: one lifecycle per case at a time.
"""

from __future__ import annotations

import asyncio
import contextlib
from datetime import date, timedelta
from typing import Any
from uuid import UUID

from pydantic_ai.durable_exec.temporal import PydanticAIWorkflow
from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError

with workflow.unsafe.imports_passed_through():
    from pydantic_ai.exceptions import AgentRunError
    from pydantic_ai.usage import RunUsage

    from app.activities.lifecycle import LifecycleActivities
    from app.agents.errors import agent_error_code
    from app.agents.pre_demand.agent import (
        build_checklist_prompt,
        build_instructions,
        pre_demand_checklist_agent,
    )
    from app.agents.pre_demand.contracts import ChecklistDeps
    from app.agents.usage import usage_dict
    from app.lifecycle.catalog import ELAPSED, SYSTEM_FAILURE
    from app.lifecycle.definition import (
        Step,
        Target,
        WorkflowSpec,
        after_hold,
        parse_transition,
    )
    from app.workflows.contracts.approvals import DecisionInput, DecisionRecorded
    from app.workflows.contracts.lifecycle import (
        INTERRUPTED,
        AwaitInput,
        BackgroundClock,
        BackgroundElapsedInput,
        BackgroundInput,
        BeginStepInput,
        CloseDeadlineInput,
        DeadlineInput,
        DocumentApprovalInput,
        EscalateInput,
        EventRecorded,
        EventReported,
        FinishPlanInput,
        FinishStepInput,
        GateInput,
        HoldReleased,
        LifecycleInput,
        LifecycleProgress,
        LifecycleResult,
        LifecycleState,
        OpenHoldInput,
        PlanStarted,
        PrepareAgentInput,
        RecordAgentFailureInput,
        RecordAgentResultInput,
        RecordEventInput,
        RecordResumeInput,
        ReleaseHoldInput,
        ReleaseHoldRequest,
        ReportEventInput,
        RequestApprovalInput,
        ResumeInput,
        ResumeRecorded,
        SeenEvent,
        StartPlanInput,
        StepInput,
        StepResult,
    )

ACTIVITY: dict[str, Any] = {
    "start_to_close_timeout": timedelta(minutes=2),
    "retry_policy": RetryPolicy(
        initial_interval=timedelta(seconds=1),
        maximum_interval=timedelta(seconds=30),
        maximum_attempts=5,
    ),
}
# A blocked step re-checks its holds at least this often (holds can also change outside it).
HOLD_RECHECK = timedelta(hours=24)


def lifecycle_workflow_id(case_id: object) -> str:
    return f"lifecycle-{case_id}"


@workflow.defn(name="CaseLifecycleWorkflow")
class CaseLifecycleWorkflow(PydanticAIWorkflow):
    __pydantic_ai_agents__ = [pre_demand_checklist_agent]  # noqa: RUF012

    def __init__(self) -> None:
        self._case_id: UUID | None = None
        self._plan: PlanStarted | None = None
        self._spec: WorkflowSpec | None = None
        self._state: LifecycleState = "starting"
        self._stage: str | None = None
        self._step: str | None = None
        self._visits: dict[str, int] = {}
        self._steps_run = 0
        self._previous_task_id: UUID | None = None
        # approvals
        self._pending_approval_id: UUID | None = None
        self._decision: DecisionRecorded | None = None
        self._decision_notes: str | None = None
        self._deciding = False
        self._feedback: str | None = None
        self._last_reviewer_id: UUID | None = None
        # holds / interrupts / waiting
        self._interrupt: Target | None = None
        self._interrupt_reason: str | None = None
        self._interrupt_returns = False  # the routing hold's side stage ends with `return`
        self._return_to: Target | None = None  # where `return` goes (D43)
        self._holds_version = 0
        self._blocked_by: list[str] = []
        self._waiting_until: Any = None
        # reported events (await steps look at the ones after the step began)
        self._event_seq = 0
        self._reported: list[tuple[int, SeenEvent]] = []
        # escalation
        self._escalation_reason: str | None = None
        self._escalation_task_id: UUID | None = None
        self._resume: Target | None = None
        self._ending: str | None = None
        # background deadlines: name -> the open clock; their timer tasks
        self._background: dict[str, BackgroundClock] = {}
        self._background_closed: dict[str, SeenEvent] = {}  # a close that arrived while opening
        self._timers: list[asyncio.Task[None]] = []

    # ------------------------------------------------------------ queries

    @workflow.query
    def progress(self) -> LifecycleProgress:
        return LifecycleProgress(
            workflow_key=self._plan.workflow_key if self._plan else None,
            version=self._plan.version if self._plan else None,
            plan_id=self._plan.plan_id if self._plan else None,
            state=self._state,
            stage=self._stage,
            step=self._step,
            pending_approval_id=self._pending_approval_id,
            waiting_until=self._waiting_until,
            blocked_by=list(self._blocked_by),
            escalation_reason=self._escalation_reason,
            ending=self._ending,
            steps_run=self._steps_run,
            background={
                name: clock.due_at for name, clock in self._background.items() if not clock.opening
            },
        )

    # ------------------------------------------------------------ updates (people)

    def _require_running(self) -> WorkflowSpec:
        if self._spec is None:
            raise ValueError("The lifecycle is still starting")
        if self._state == "ended":
            raise ValueError("The lifecycle has ended")
        return self._spec

    @workflow.update
    async def submit_decision(self, decision: DecisionInput) -> DecisionRecorded:
        self._deciding = True
        try:
            recorded = await workflow.execute_activity_method(
                LifecycleActivities.record_decision, decision, **ACTIVITY
            )
        finally:
            self._deciding = False
        self._decision_notes = decision.notes
        self._decision = recorded
        return recorded

    @submit_decision.validator
    def _validate_decision(self, decision: DecisionInput) -> None:
        self._require_running()
        if self._pending_approval_id is None:
            raise ValueError("No approval is pending for this case")
        if decision.approval_id != self._pending_approval_id:
            raise ValueError("This approval is not the one pending for this case")
        if self._decision is not None or self._deciding:
            raise ValueError("A decision for this approval was already submitted")

    def _closes_background(self, event_type: str) -> bool:
        assert self._spec is not None
        return any(
            event_type in clock.closed_by and name in self._background
            for name, clock in self._spec.background.items()
        )

    def _spec_for_event(self, event_type: str) -> WorkflowSpec:
        """After an ending only an event that closes an open background deadline is taken."""
        if (
            self._spec is not None
            and self._state == "ended"
            and self._closes_background(event_type)
        ):
            return self._spec
        return self._require_running()

    @workflow.update
    async def report_event(self, event: ReportEventInput) -> EventReported:
        spec = self._spec_for_event(event.event_type)
        ended = self._state == "ended"
        definition = spec.events[event.event_type]
        assert self._case_id is not None
        recorded: EventRecorded | None = None
        late_reason: str | None = None
        if workflow.patched("record-reported-events"):
            # Every report is a case event named after the event (who may report it is checked
            # there); an await step can then find it. Unverified reports resolve nothing (D35).
            recorded = await workflow.execute_activity_method(
                LifecycleActivities.record_event,
                RecordEventInput(
                    case_id=self._case_id,
                    request_id=workflow.uuid4(),
                    event_type=event.event_type,
                    title=definition.title,
                    reported_by_roles=list(definition.reported_by),
                    needs_verification=definition.needs_verification,
                    dated=definition.dated,
                    source=event.source,
                    reported_by_user_id=event.reported_by_user_id,
                    source_reference=event.source_reference,
                    occurred_on=event.occurred_on,
                    note=event.note,
                    details=event.details,
                    court=definition.court,
                    confirms_event_id=event.confirms_event_id,
                ),
                **ACTIVITY,
            )
            if recorded.verified:
                self._event_seq += 1
                seen = SeenEvent(
                    event_id=recorded.event_id,
                    event_type=event.event_type,
                    occurred_on=event.occurred_on,
                )
                self._reported.append((self._event_seq, seen))
                # D40: only a verified report starts or closes a background deadline
                touches = [
                    name
                    for name, clock in spec.background.items()
                    if event.event_type in (clock.started_by, *clock.closed_by)
                ]
                if touches and workflow.patched("background-deadlines"):
                    await self._background_on_event(spec, seen)
            # D33: it happened before a deadline that has already run out: a person decides.
            # Applied after hold routing so a hold opened by the same report cannot drop it.
            late_reason = None
            if recorded.late_for_deadline and self._state != "ended":
                late_reason = (
                    f"{event.event_type} happened on or before deadline "
                    f"{recorded.late_for_deadline}, but was reported after it ran out"
                )
            # D40: an unverified report can make a case safer, never move it forward - it still
            # opens its hold (a hold only stops actions), but it resolves no await (above).
            # An ended case only records the event (it may close a background deadline).
            if definition.hold is None or ended:
                self._prefer_late_escalation(spec, late_reason)
                return EventReported(
                    event_type=event.event_type,
                    event_id=recorded.event_id,
                    verified=recorded.verified,
                )
        hold_type = definition.hold
        assert hold_type is not None
        hold_spec = spec.holds[hold_type]
        hold = await workflow.execute_activity_method(
            LifecycleActivities.open_hold,
            OpenHoldInput(
                case_id=self._case_id,
                request_id=workflow.uuid4(),
                hold_type=hold_type,
                title=hold_spec.title,
                restricts=list(hold_spec.restricts),
                source="event",
                event_type=event.event_type,
                reported_by_user_id=event.reported_by_user_id,
                reported_by_roles=list(definition.reported_by),
                note=event.note
                if recorded is None or recorded.verified
                else f"(unverified {event.source} report) {event.note or ''}".strip(),
                reported_event_id=recorded.event_id if recorded else None,
                reuse_for_event_id=event.confirms_event_id,  # a confirmation keeps one hold
            ),
            **ACTIVITY,
        )
        self._holds_version += 1
        if hold_spec.on_open is not None and self._state != "ended":
            route = parse_transition(hold_spec.on_open, spec, self._stage or spec.start_stage, None)
            unverified = recorded is not None and not recorded.verified
            if hold_spec.returns and (
                unverified  # D44: only verified reports
                or self._stage == route.stage  # already in the side stage: it answers all
            ):
                route = None  # the hold is open (safer, D40); the case is not routed
            elif unverified and workflow.patched("route-only-verified"):
                route = None  # D75: no hold routes the case on an unverified report
            if route is not None:
                self._interrupt = route
                self._interrupt_returns = hold_spec.returns
                self._interrupt_reason = f"{hold_type} hold opened ({event.event_type})"
        if recorded is not None:
            self._prefer_late_escalation(spec, late_reason)
        return EventReported(
            event_type=event.event_type,
            hold=hold,
            event_id=recorded.event_id if recorded else None,
            verified=recorded.verified if recorded else True,
        )

    @report_event.validator
    def _validate_event(self, event: ReportEventInput) -> None:
        spec = self._spec_for_event(event.event_type)
        if event.event_type not in spec.events:
            raise ValueError(f"Unknown event {event.event_type!r}; known: {sorted(spec.events)}")
        if event.source == "person" and event.reported_by_user_id is None:
            raise ValueError("A person reporting an event must be named")
        if spec.events[event.event_type].dated and event.occurred_on is None:
            raise ValueError(f"{event.event_type} needs occurred_on (the date it happened)")
        problems = spec.events[event.event_type].detail_problems(
            event.details, partial=event.source != "person"
        )
        if problems:
            raise ValueError(f"{event.event_type}: " + "; ".join(problems))

    @workflow.update
    async def release_hold(self, request: ReleaseHoldInput) -> HoldReleased:
        spec = self._require_running()
        assert self._case_id is not None
        released = await workflow.execute_activity_method(
            LifecycleActivities.release_hold,
            ReleaseHoldRequest(
                case_id=self._case_id,
                hold_id=request.hold_id,
                user_id=request.user_id,
                notes=request.notes,
                release_roles={k: list(h.release_roles) for k, h in spec.holds.items()},
                default_release_roles=list(spec.default_release_roles),
            ),
            **ACTIVITY,
        )
        self._holds_version += 1
        return released

    @release_hold.validator
    def _validate_release(self, request: ReleaseHoldInput) -> None:
        self._require_running()

    @workflow.update
    async def resume(self, request: ResumeInput) -> ResumeRecorded:
        spec = self._require_running()
        assert self._case_id is not None and self._escalation_task_id is not None
        target = parse_transition(request.target, spec, self._stage or spec.start_stage, None)
        recorded = await workflow.execute_activity_method(
            LifecycleActivities.record_resume,
            RecordResumeInput(
                case_id=self._case_id,
                task_id=self._escalation_task_id,
                target=request.target,
                user_id=request.user_id,
                notes=request.notes,
            ),
            **ACTIVITY,
        )
        self._resume = target
        # Resuming out of this stage drops the side stage's return point, so a later dispute
        # cannot send the case back to the step it interrupted. Staying in the stage (resume
        # the review) still returns there when the stage ends (D43).
        if target.kind != "return" and target.stage != self._stage:
            self._return_to = None
        return recorded

    @resume.validator
    def _validate_resume(self, request: ResumeInput) -> None:
        spec = self._require_running()
        if self._state != "escalated" or self._resume is not None:
            raise ValueError("The case is not waiting for a person to resume it")
        try:
            target = parse_transition(request.target, spec, self._stage or spec.start_stage, None)
        except (ValueError, KeyError) as exc:
            raise ValueError(f"Invalid target {request.target!r}: {exc}") from None
        if target.kind not in ("step", "end", "return"):
            raise ValueError("Resume to stage:<key>, step:<id>, end:<ending> or return")
        if target.kind == "return" and self._return_to is None:
            raise ValueError("There is no point to return to")

    # ------------------------------------------------------------ main loop

    @workflow.run
    async def run(self, params: LifecycleInput) -> LifecycleResult:
        self._case_id = params.case_id
        self._plan = await workflow.execute_activity_method(
            LifecycleActivities.start_plan,
            StartPlanInput(
                case_id=params.case_id,
                plan_id=params.plan_id or workflow.uuid4(),
                workflow_key=params.workflow_key,
                definition_id=params.definition_id,
            ),
            **ACTIVITY,
        )
        self._spec = WorkflowSpec.model_validate(self._plan.definition)
        self._visits = dict(params.visits)
        self._feedback = params.feedback
        self._last_reviewer_id = params.last_reviewer_id
        self._steps_run = params.steps_run
        if params.return_stage and params.return_step:
            self._return_to = Target("step", stage=params.return_stage, step=params.return_step)
        for name, clock in params.background.items():  # re-armed after continue-as-new
            if clock.opening:  # the opener finished before continue-as-new; drop a leftover
                continue
            self._background[name] = clock
            self._arm(name)
        if params.stage and params.step:  # continued-as-new
            self._stage = params.stage
            target = Target("step", stage=params.stage, step=params.step)
        else:
            start = self._spec.start_stage
            target = parse_transition(f"stage:{start}", self._spec, start, None)
            if workflow.patched("route-holds-opened-before-start"):
                await self._route_existing_holds()
        self._state = "running"
        result = await self._drive(params, target)
        await workflow.wait_condition(workflow.all_handlers_finished)
        return result

    async def _route_existing_holds(self) -> None:
        """Holds opened before the lifecycle started (at intake) route the case like any other:
        the first active hold whose type has `on_open` decides where the case begins."""
        assert self._spec is not None and self._case_id is not None
        holds = await workflow.execute_activity_method(
            LifecycleActivities.active_holds, self._case_id, **ACTIVITY
        )
        for hold in holds:
            hold_spec = self._spec.holds.get(hold.hold_type)
            if hold_spec is not None and hold_spec.on_open is not None:
                start = self._spec.start_stage
                self._interrupt = parse_transition(hold_spec.on_open, self._spec, start, None)
                self._interrupt_returns = hold_spec.returns
                self._interrupt_reason = f"{hold.hold_type} hold opened at intake"
                return

    async def _drive(self, params: LifecycleInput, target: Target) -> LifecycleResult:
        spec = self._spec
        assert spec is not None and self._plan is not None and self._case_id is not None
        escalation_reason = ""
        while True:
            if self._interrupt is not None:
                # A returning hold remembers the step it interrupted. Any other routing, including
                # a returning hold that arrives while the case is escalated, drops that point.
                if self._interrupt_returns and target.kind == "step":
                    self._return_to = target
                else:
                    self._return_to = None
                target, self._interrupt = self._interrupt, None
                self._interrupt_returns = False
                escalation_reason = self._interrupt_reason or "a hold routed the case"
                self._interrupt_reason = None
            if target.kind == "return":
                if self._return_to is None:
                    escalation_reason = "`return` with no point to return to"
                    target = Target("escalate")
                else:
                    returning = self._return_to
                    self._return_to = None
                    # D43 re-runs the interrupted step. That re-run is the dispute's return,
                    # not another visit toward the step's loop guard.
                    if returning.stage and returning.step:
                        self._visits.pop(f"{returning.stage}/{returning.step}", None)
                    target = returning
            if target.kind == "end":
                assert target.name is not None
                return await self._end(target.name)
            if target.kind == "escalate":
                target = await self._escalate(escalation_reason or "escalated")
                continue
            assert target.stage is not None and target.step is not None
            # Each entry to the dispute stage is a new dispute. Visits from the last one
            # would otherwise stop the next (the in-stage loop uses a high max_visits).
            if target.stage == "dispute_response" and target.stage != self._stage:
                for key in [k for k in self._visits if k.startswith("dispute_response/")]:
                    del self._visits[key]
            if workflow.info().is_continue_as_new_suggested():
                await workflow.wait_condition(workflow.all_handlers_finished)
                workflow.continue_as_new(
                    params.model_copy(
                        update={
                            "plan_id": self._plan.plan_id,
                            "definition_id": self._plan.definition_id,
                            "stage": target.stage,
                            "step": target.step,
                            "visits": dict(self._visits),
                            "feedback": self._feedback,
                            "last_reviewer_id": self._last_reviewer_id,
                            "steps_run": self._steps_run,
                            "return_stage": self._return_to.stage if self._return_to else None,
                            "return_step": self._return_to.step if self._return_to else None,
                            "background": dict(self._background),
                        }
                    )
                )

            step = spec.step(target.stage, target.step)
            key = f"{target.stage}/{step.id}"
            visit = self._visits.get(key, 0) + 1
            if visit > step.max_visits:
                escalation_reason = f"{key} reached its limit of {step.max_visits} runs"
                target = Target("escalate")
                continue
            self._visits[key] = visit
            stage_changed = target.stage != self._stage
            self._stage, self._step = target.stage, step.id
            self._state = "running"
            self._steps_run += 1
            task_id = workflow.uuid4()
            await workflow.execute_activity_method(
                LifecycleActivities.begin_step,
                BeginStepInput(
                    case_id=self._case_id,
                    plan_id=self._plan.plan_id,
                    task_id=task_id,
                    stage=target.stage,
                    step=step.id,
                    kind=step.kind,
                    title=step.title,
                    visit=visit,
                    stage_changed=stage_changed,
                ),
                **ACTIVITY,
            )

            denied = await self._gate(step)
            if denied == INTERRUPTED:
                await self._finish_step(task_id, "cancelled", INTERRUPTED, "interrupted by a hold")
                continue
            if denied is not None:
                await self._finish_step(task_id, "failed", "gate_denied", denied, "escalate")
                escalation_reason = f"{key}: {denied}"
                target = Target("escalate")
                continue

            try:
                result = await self._run_step(step, task_id)
            except ActivityError as exc:  # failed after its retries, or a permanent error
                result = StepResult(outcome=SYSTEM_FAILURE, detail=_cause(exc))
            if result.outcome == INTERRUPTED:
                await self._finish_step(task_id, "cancelled", INTERRUPTED, "interrupted by a hold")
                continue

            transition = step.outcomes.get(result.outcome, "escalate")
            following = parse_transition(transition, spec, target.stage, step.id)
            if following.kind == "hold":
                await self._open_hold(following.name or "", task_id)
                following = after_hold(spec, following)
            await self._finish_step(
                task_id,
                "failed" if result.outcome == SYSTEM_FAILURE else "completed",
                result.outcome,
                result.detail,
                transition,
                result.refs,
            )
            if following.kind == "escalate":
                escalation_reason = f"{key}: {result.outcome} ({result.detail})"[:400]
            self._previous_task_id = task_id
            target = following

    # ------------------------------------------------------------ helpers

    async def _finish_step(
        self,
        task_id: UUID,
        status: str,
        outcome: str,
        detail: str,
        transition: str = "",
        refs: dict[str, str] | None = None,
    ) -> None:
        assert self._case_id is not None
        await workflow.execute_activity_method(
            LifecycleActivities.finish_step,
            FinishStepInput(
                case_id=self._case_id,
                task_id=task_id,
                status=status,  # type: ignore[arg-type]
                outcome=outcome,
                detail=detail,
                transition=transition,
                refs=refs or {},
            ),
            **ACTIVITY,
        )

    async def _open_hold(self, hold_type: str, task_id: UUID) -> None:
        assert self._spec is not None and self._case_id is not None
        hold_spec = self._spec.holds[hold_type]
        await workflow.execute_activity_method(
            LifecycleActivities.open_hold,
            OpenHoldInput(
                case_id=self._case_id,
                request_id=workflow.uuid4(),
                hold_type=hold_type,
                title=hold_spec.title,
                restricts=list(hold_spec.restricts),
                source="step",
                source_task_id=task_id,
            ),
            **ACTIVITY,
        )
        self._holds_version += 1

    async def _gate(self, step: Step) -> str | None:
        """None: allowed. INTERRUPTED: a hold routed the case away. Else: why it is denied."""
        if not step.capabilities:
            return None
        assert self._case_id is not None and self._plan is not None
        while True:
            gate = await workflow.execute_activity_method(
                LifecycleActivities.can_act,
                GateInput(
                    case_id=self._case_id,
                    plan_id=self._plan.plan_id,
                    capabilities=list(step.capabilities),
                ),
                **ACTIVITY,
            )
            if gate.missing_signoffs:
                return "; ".join(gate.missing_signoffs)
            if gate.allowed:
                self._blocked_by = []
                self._state = "running"
                return None
            self._state = "blocked"
            self._blocked_by = [f"{h.hold_type} ({h.id})" for h in gate.blocking_holds]
            seen = self._holds_version
            with contextlib.suppress(TimeoutError):
                await workflow.wait_condition(
                    lambda seen=seen: self._holds_version != seen or self._interrupt is not None,  # type: ignore[misc]
                    timeout=HOLD_RECHECK,
                )
            if self._interrupt is not None:
                self._blocked_by = []
                return INTERRUPTED

    async def _run_step(self, step: Step, task_id: UUID) -> StepResult:
        assert self._case_id is not None and self._plan is not None
        common = {"case_id": self._case_id, "plan_id": self._plan.plan_id, "task_id": task_id}
        if step.kind == "check":
            return await workflow.execute_activity_method(
                LifecycleActivities.run_check,
                StepInput(**common, name=step.check or "", params=step.params),
                **ACTIVITY,
            )
        if step.kind == "integration":
            return await workflow.execute_activity_method(
                LifecycleActivities.call_integration,
                StepInput(
                    **common,
                    name=step.operation or "",
                    provider=step.provider,
                    params=step.params,
                    as_of=workflow.now(),  # the mail step compares it with the letter date
                ),
                **ACTIVITY,
            )
        if step.kind == "document":
            return await workflow.execute_activity_method(
                LifecycleActivities.generate_document,
                # as_of = when the gate let the step run (not when the task was created: a hold can
                # block the gate for days). Deterministic on replay; same value on activity retries.
                StepInput(
                    **common,
                    name=step.template or "",
                    params={
                        **step.params,
                        # D46: chosen at run time from an earlier step's result
                        **(
                            {"templates": step.templates, "template_from": step.template_from}
                            if step.templates
                            else {}
                        ),
                    },
                    as_of=workflow.now(),
                ),
                **ACTIVITY,
            )
        if step.kind == "action":
            return await workflow.execute_activity_method(
                LifecycleActivities.run_action,
                StepInput(
                    **common,
                    name=step.action or "",
                    params=step.params,
                    actor_user_id=self._last_reviewer_id,
                ),
                **ACTIVITY,
            )
        if step.kind == "wait":
            return await self._wait(step, task_id)
        if step.kind == "approval":
            return await self._approval(step, task_id)
        if step.kind == "document_approval":
            return await self._document_approval(step, task_id)
        if step.kind == "await":
            return await self._await(step, task_id)
        return await self._agent(step, task_id)

    async def _approval(self, step: Step, task_id: UUID) -> StepResult:
        assert self._case_id is not None and self._plan is not None
        approval_id = await workflow.execute_activity_method(
            LifecycleActivities.request_approval,
            RequestApprovalInput(
                case_id=self._case_id,
                plan_id=self._plan.plan_id,
                task_id=task_id,
                rule_key=step.approval_rule or "",
                title=step.title,
                context_task_id=self._previous_task_id,
                choices=step.choices,
            ),
            **ACTIVITY,
        )
        decision = await self._await_decision(approval_id)
        if decision is None:  # a hold routed the case elsewhere
            return StepResult(outcome=INTERRUPTED)
        if decision.status == "changes_requested":
            self._feedback = self._decision_notes
        return StepResult(
            outcome=decision.status,
            detail=f"{decision.status} by reviewer",
            refs={"approval_id": str(approval_id)},
        )

    async def _document_approval(self, step: Step, task_id: UUID) -> StepResult:
        """Approve the exact PDF an earlier step made. Who approves (or whether anyone must)
        comes from the template's approval class in the firm rules, not from the playbook."""
        assert self._case_id is not None and self._plan is not None
        request = await workflow.execute_activity_method(
            LifecycleActivities.request_document_approval,
            DocumentApprovalInput(
                case_id=self._case_id,
                plan_id=self._plan.plan_id,
                task_id=task_id,
                document_step=step.document_step or "",
                title=step.title,
            ),
            **ACTIVITY,
        )
        if request.not_required:
            return StepResult(outcome="not_required", detail=request.detail, refs=request.refs)
        assert request.approval_id is not None
        decision = await self._await_decision(request.approval_id)
        if decision is None:
            return StepResult(outcome=INTERRUPTED)
        return StepResult(
            outcome=decision.status,
            detail=f"{decision.status} by reviewer",
            refs={"approval_id": str(request.approval_id)},
        )

    async def _await_decision(self, approval_id: UUID) -> DecisionRecorded | None:
        """Durable wait for a person's decision: no worker is held; survives restarts; resumes
        on the Update. None (and the approval withdrawn) when a hold routed the case away."""
        self._state = "awaiting_approval"
        self._pending_approval_id = approval_id
        self._decision = None
        await workflow.wait_condition(
            lambda: (
                (self._decision is not None or self._interrupt is not None) and not self._deciding
            )
        )
        decision, self._decision = self._decision, None
        self._pending_approval_id = None
        self._state = "running"
        if decision is None:
            await workflow.execute_activity_method(
                LifecycleActivities.withdraw_approval, approval_id, **ACTIVITY
            )
            return None
        self._last_reviewer_id = decision.reviewer_user_id
        return decision

    async def _wait(self, step: Step, task_id: UUID) -> StepResult:
        assert self._case_id is not None
        info = await workflow.execute_activity_method(
            LifecycleActivities.open_deadline,
            DeadlineInput(case_id=self._case_id, task_id=task_id, rule_key=step.wait_rule or ""),
            **ACTIVITY,
        )
        self._state = "waiting"
        self._waiting_until = info.due_at
        remaining = info.due_at - workflow.now()
        if remaining > timedelta(0):
            # Durable timer: survives restarts, no worker held; a routing hold cuts it short.
            with contextlib.suppress(TimeoutError):
                await workflow.wait_condition(
                    lambda: self._interrupt is not None, timeout=remaining
                )
        self._waiting_until = None
        if self._interrupt is not None:
            if workflow.patched("cancel-deadline-on-interrupt"):  # D37: never left open
                await workflow.execute_activity_method(
                    LifecycleActivities.close_deadline,
                    CloseDeadlineInput(
                        deadline_id=info.deadline_id, status="cancelled", reason="interrupted"
                    ),
                    **ACTIVITY,
                )
            return StepResult(outcome=INTERRUPTED)
        await workflow.execute_activity_method(
            LifecycleActivities.complete_deadline, info.deadline_id, **ACTIVITY
        )
        return StepResult(
            outcome="elapsed",
            detail=f"until {info.due_at.isoformat()} ({info.rule_ref})",
            refs={"deadline_id": str(info.deadline_id)},
        )

    def _prefer_late_escalation(self, spec: Any, late_reason: str | None) -> None:
        """A late report escalates even when a hold route, or an earlier interrupt, is pending.

        The hold still opens. Its route is named in the escalation reason so it is not lost.
        """
        if late_reason is None or self._state == "ended":
            return
        previous = self._interrupt_reason if self._interrupt is not None else None
        self._interrupt = parse_transition("escalate", spec, self._stage or spec.start_stage, None)
        self._interrupt_returns = False
        self._interrupt_reason = late_reason if not previous else f"{late_reason}; {previous}"

    def _seen_since(
        self,
        events: list[str],
        seq: int,
        start_on: date,
        due_on: date,
        consumed: set[UUID] | None = None,
    ) -> SeenEvent | None:
        """The first verified awaited event reported after `seq` and dated inside the window.

        `consumed` are events an earlier run of this deadline already resolved on.
        """
        used = consumed or set()
        for number, seen in self._reported:
            if (
                number > seq
                and seen.event_id not in used
                and seen.event_type in events
                and seen.occurred_on is not None
                and start_on <= seen.occurred_on <= due_on
            ):
                return seen
        return None

    async def _await(self, step: Step, task_id: UUID) -> StepResult:
        """Wait for the first of `events` or the deadline, whichever comes first. Events reported
        before the step began (since the deadline's counting start) are found by open_await;
        events reported while it runs are in self._reported. A routing hold interrupts it.
        The deadline is always closed: cancelled (event / interrupt) or completed (elapsed)."""
        assert self._case_id is not None
        events = list(step.events or [])
        began = self._event_seq
        opened = await workflow.execute_activity_method(
            LifecycleActivities.open_await,
            AwaitInput(
                case_id=self._case_id,
                task_id=task_id,
                rule_key=step.deadline_rule or "",
                events=events,
            ),
            **ACTIVITY,
        )
        deadline = opened.deadline
        if deadline.due_date is None:
            raise RuntimeError(f"{deadline.rule_ref}: the deadline has no due date")
        consumed = set(opened.consumed)
        matched = opened.already or self._seen_since(
            events, began, opened.start_on, deadline.due_date, consumed
        )
        if matched is None and self._interrupt is None:
            self._state = "waiting"
            self._waiting_until = deadline.due_at
            remaining = deadline.due_at - workflow.now()
            if remaining > timedelta(0):
                # Durable timer; survives restarts; an awaited event or a routing hold ends it.
                with contextlib.suppress(TimeoutError):
                    await workflow.wait_condition(
                        lambda: (
                            self._interrupt is not None
                            or self._seen_since(
                                events, began, opened.start_on, deadline.due_date, consumed
                            )
                            is not None
                        ),
                        timeout=remaining,
                    )
            self._waiting_until = None
            self._state = "running"
            matched = self._seen_since(events, began, opened.start_on, deadline.due_date, consumed)
        if self._interrupt is not None:
            await self._close_deadline(deadline.deadline_id, "cancelled", "interrupted", None)
            return StepResult(outcome=INTERRUPTED)
        if matched is not None:
            await self._close_deadline(deadline.deadline_id, "cancelled", "event", matched)
            return self._event_result(deadline, matched)
        await self._close_deadline(deadline.deadline_id, "completed", "elapsed", None)
        # A report can land while that close is running. The deadline is already completed,
        # so look once more: an in-window event still decides the step.
        matched = self._seen_since(events, began, opened.start_on, deadline.due_date, consumed)
        if matched is not None:
            reason = self._interrupt_reason or ""
            if "reported after it ran out" in reason and "hold opened" not in reason:
                self._interrupt = None
                self._interrupt_reason = None
            return self._event_result(deadline, matched)
        return StepResult(
            outcome=ELAPSED,
            detail=f"no {', '.join(events)} by {deadline.due_at.isoformat()} ({deadline.rule_ref})",
            refs={"deadline_id": str(deadline.deadline_id)},
        )

    def _event_result(self, deadline: Any, matched: SeenEvent) -> StepResult:
        return StepResult(
            outcome=matched.event_type,
            detail=f"{matched.event_type} before {deadline.due_at.isoformat()}",
            refs={"deadline_id": str(deadline.deadline_id), "event_id": str(matched.event_id)},
        )

    async def _close_deadline(
        self, deadline_id: UUID, status: str, reason: str, event: SeenEvent | None
    ) -> None:
        await workflow.execute_activity_method(
            LifecycleActivities.close_deadline,
            CloseDeadlineInput(
                deadline_id=deadline_id,
                status=status,  # type: ignore[arg-type]
                reason=reason,
                event=event,
            ),
            **ACTIVITY,
        )

    async def _agent(self, step: Step, task_id: UUID) -> StepResult:
        assert self._case_id is not None
        if step.agent != "pre_demand_checklist":
            raise ValueError(f"No runner for agent {step.agent!r}")
        prepared = await workflow.execute_activity_method(
            LifecycleActivities.prepare_agent,
            PrepareAgentInput(
                case_id=self._case_id,
                task_id=task_id,
                agent=step.agent,
                execution_id=workflow.uuid4(),
            ),
            **ACTIVITY,
        )
        items = list(step.params["checklist"])
        usage = RunUsage()  # filled as the run goes, so a failed run's tokens are known too
        try:
            run = await pre_demand_checklist_agent.run(
                build_checklist_prompt(self._case_id, items),
                deps=ChecklistDeps(case_id=self._case_id, item_keys=tuple(i["key"] for i in items)),
                instructions=build_instructions(prepared.system_prompt, self._feedback),
                model_settings=prepared.model_settings,  # type: ignore[arg-type]
                usage=usage,
            )
        except (AgentRunError, ActivityError) as exc:
            error_code, _ = agent_error_code(exc)
            await workflow.execute_activity_method(
                LifecycleActivities.record_agent_failure,
                RecordAgentFailureInput(
                    case_id=self._case_id,
                    task_id=task_id,
                    prepared=prepared,
                    error_code=error_code,
                    usage=usage_dict(usage),
                ),
                **ACTIVITY,
            )
            return StepResult(outcome=SYSTEM_FAILURE, detail=error_code)
        self._feedback = None
        return await workflow.execute_activity_method(
            LifecycleActivities.record_agent_result,
            RecordAgentResultInput(
                case_id=self._case_id,
                task_id=task_id,
                prepared=prepared,
                output=run.output.model_dump(mode="json"),
                usage=usage_dict(run.usage),
            ),
            **ACTIVITY,
        )

    # ------------------------------------------------------------ background deadlines

    def _arm(self, name: str) -> None:
        self._timers.append(asyncio.create_task(self._time_background(name)))

    async def _background_on_event(self, spec: WorkflowSpec, seen: SeenEvent) -> None:
        assert self._case_id is not None
        for name, clock in spec.background.items():
            if seen.event_type in clock.closed_by and name in self._background:
                current = self._background[name]
                if current.opening:
                    # The clock is not stored until open_background returns. Remember the close
                    # and cancel it then, or the reply is lost and the clock escalates later.
                    self._background_closed[name] = seen
                else:
                    self._background.pop(name)  # its timer sees it gone and stops
                    await self._close_deadline(current.deadline_id, "cancelled", "event", seen)
            if (
                seen.event_type == clock.started_by
                and name not in self._background
                and self._state != "ended"
            ):
                self._background[name] = BackgroundClock(
                    deadline_id=workflow.uuid4(),
                    due_at=workflow.now(),
                    rule_ref=clock.deadline_rule,
                    opening=True,
                )
                try:
                    opened = await workflow.execute_activity_method(
                        LifecycleActivities.open_background,
                        BackgroundInput(
                            case_id=self._case_id,
                            request_id=workflow.uuid4(),
                            name=name,
                            rule_key=clock.deadline_rule,
                            started_by_event_id=seen.event_id,
                            closed_by=list(clock.closed_by),
                        ),
                        **ACTIVITY,
                    )
                except BaseException:
                    self._background.pop(name, None)
                    self._background_closed.pop(name, None)
                    raise
                arrived = self._background_closed.pop(name, None)
                if arrived is not None:
                    self._background.pop(name, None)
                    await self._close_deadline(opened.deadline_id, "cancelled", "event", arrived)
                elif self._background.get(name) is not None and self._background[name].opening:
                    self._background[name] = opened
                    self._arm(name)

    async def _time_background(self, name: str) -> None:
        """A durable timer beside the main path; a closing event (or the end) stops it."""
        clock = self._background[name]
        if clock.opening:  # the real clock replaces this before it is armed
            return
        remaining = clock.due_at - workflow.now()
        if remaining > timedelta(0):
            with contextlib.suppress(TimeoutError):
                await workflow.wait_condition(
                    lambda: self._background.get(name) is not clock, timeout=remaining
                )
        if self._background.get(name) is not clock:
            return
        assert self._spec is not None and self._case_id is not None and self._plan is not None
        await workflow.execute_activity_method(
            LifecycleActivities.background_elapsed,
            BackgroundElapsedInput(case_id=self._case_id, deadline_id=clock.deadline_id, name=name),
            **ACTIVITY,
        )
        on_elapsed = self._spec.background[name].on_elapsed
        reason = (
            f"background deadline {name} ran out ({clock.rule_ref}, due {clock.due_at.isoformat()})"
        )
        if on_elapsed.startswith("hold:"):
            hold_type = on_elapsed.removeprefix("hold:")
            hold_spec = self._spec.holds[hold_type]
            await workflow.execute_activity_method(
                LifecycleActivities.open_hold,
                OpenHoldInput(
                    case_id=self._case_id,
                    request_id=workflow.uuid4(),
                    hold_type=hold_type,
                    title=hold_spec.title,
                    restricts=list(hold_spec.restricts),
                    source="event",
                    event_type=f"{name}.elapsed",
                ),
                **ACTIVITY,
            )
            self._holds_version += 1
            if self._state == "ended":
                # The case has ended, so the hold routes nothing. A person still needs the task
                # the ending promised for a deadline that runs out afterwards.
                await self._background_attention(reason)
            elif hold_spec.on_open and self._interrupt is None:
                start = self._stage or self._spec.start_stage
                self._interrupt = parse_transition(hold_spec.on_open, self._spec, start, None)
                self._interrupt_returns = hold_spec.returns
                self._interrupt_reason = reason
        elif self._state == "ended" or self._interrupt is not None:
            # Ended, or another interrupt is already waiting: don't drop the deadline. A task
            # tells a person; replacing the pending interrupt would throw away the hold route.
            await self._background_attention(reason)
        else:
            self._interrupt = Target("escalate")
            self._interrupt_reason = reason
        self._background.pop(name, None)

    async def _background_attention(self, reason: str) -> None:
        assert self._case_id is not None and self._plan is not None
        await workflow.execute_activity_method(
            LifecycleActivities.escalate,
            EscalateInput(
                case_id=self._case_id,
                plan_id=self._plan.plan_id,
                task_id=workflow.uuid4(),
                reason=reason,
                stage=self._stage,
            ),
            **ACTIVITY,
        )

    async def _escalate(self, reason: str) -> Target:
        """Off the map: wait (durably) for a person to say where the case continues."""
        assert self._case_id is not None and self._plan is not None
        task_id = workflow.uuid4()
        self._state = "escalated"
        self._escalation_reason = reason
        self._escalation_task_id = task_id
        self._resume = None
        await workflow.execute_activity_method(
            LifecycleActivities.escalate,
            EscalateInput(
                case_id=self._case_id,
                plan_id=self._plan.plan_id,
                task_id=task_id,
                reason=reason,
                stage=self._stage,
            ),
            **ACTIVITY,
        )
        await workflow.wait_condition(
            lambda: self._resume is not None or self._interrupt is not None
        )
        target, self._resume = self._resume, None
        self._escalation_reason = None
        self._state = "running"
        return target or Target("escalate")  # an interrupt is picked up by the main loop

    async def _end(self, ending_name: str) -> LifecycleResult:
        assert self._spec is not None and self._plan is not None and self._case_id is not None
        ending = self._spec.endings[ending_name]
        await workflow.execute_activity_method(
            LifecycleActivities.finish_plan,
            FinishPlanInput(
                case_id=self._case_id,
                plan_id=self._plan.plan_id,
                ending=ending_name,
                title=ending.title,
                case_status=ending.case_status,
                closure_reason=ending.closure_reason,
            ),
            **ACTIVITY,
        )
        self._state = "ended"
        self._ending = ending_name
        if self._background:  # open court deadlines outlive the ending (docs/litigation.md c)
            await workflow.wait_condition(lambda: not self._background)
        return LifecycleResult(
            case_id=self._case_id,
            plan_id=self._plan.plan_id,
            ending=ending_name,
            final_stage=self._stage,
            steps_run=self._steps_run,
        )


def _cause(exc: BaseException) -> str:
    cause: BaseException | None = exc
    while getattr(cause, "cause", None) is not None:
        cause = cause.cause  # type: ignore[union-attr]
    return (getattr(cause, "message", None) or str(cause))[:300]
