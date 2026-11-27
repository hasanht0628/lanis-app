"""Agent and oversight statistics for a period: what ran, what failed, what is waiting for a
person, what the work cost, and how often oversight stepped in.

Everything comes from rows the system already writes; nothing is estimated:

* runs       - `agent_executions` (+ the case event each run wrote, for its token usage)
* steps      - `agent_tasks` of lifecycle plans (outcome per step, escalations)
* waiting    - pending `approvals`, waiting escalation tasks, active `case_holds`,
               documents in review (a snapshot of now, not of the period)
* approvals  - per approval rule: decided / approved / changes requested / rejected; approval
               rate = approved / decided (withdrawn and pending are not decisions); wait time
               (requested -> decided); active review time (`audit_events` approval.reviewed,
               reported by the web app); split by workflow version for before/after comparisons
* oversight  - people's interventions recorded as case events (`actor_type = 'human'`)
* cost       - tokens (failed runs included since they are recorded) and people's time.
               No money: there is no price list or hourly rate yet, so none is shown.
"""

from __future__ import annotations

import statistics
from collections import Counter, defaultdict
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    AgentDefinition,
    AgentExecution,
    AgentPlan,
    AgentTask,
    Approval,
    AuditEvent,
    CaseEvent,
    CaseHold,
    Document,
)
from app.queries.agents import _results
from app.queries.approvals import _TASK_OF_APPROVAL
from app.services.review_time import REVIEW_ACTION

DECIDED = ("approved", "rejected", "changes_requested")
# Human case events that change what the automation would otherwise have done.
INTERVENTIONS = {
    "approval.changes_requested": "Changes requested",
    "approval.rejected": "Rejected",
    "lifecycle.resumed": "Escalated case resumed by a person",
    "hold.released": "Hold released by a person",
    "hold.opened": "Event reported by a person (hold opened)",
}


# ---------------------------------------------------------------- shapes


class Tokens(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0
    requests: int = 0

    def add(self, usage: dict[str, Any]) -> None:
        self.input_tokens += int(usage.get("input_tokens") or 0)
        self.output_tokens += int(usage.get("output_tokens") or 0)
        self.requests += int(usage.get("requests") or 0)


class AgentRunStats(BaseModel):
    agent: str
    version: int
    runs: int
    completed: int
    failed: int
    in_progress: int
    success_rate: float | None  # completed / (completed + failed)
    median_duration_ms: int | None
    tokens: Tokens
    failed_run_tokens: Tokens


class DayCount(BaseModel):
    day: date
    completed: int
    failed: int


class StepStats(BaseModel):
    stage: str | None
    step: str
    kind: str | None
    runs: int
    outcomes: dict[str, int]
    failed: int


class Waiting(BaseModel):
    approvals: int
    oldest_approval_at: datetime | None
    escalations: int
    oldest_escalation_at: datetime | None
    active_holds: int
    holds_by_type: dict[str, int]
    documents_in_review: int
    agent_runs_in_progress: int


class VersionRate(BaseModel):
    workflow_version: int | None
    decided: int
    approved: int
    approval_rate: float | None


class ApprovalStats(BaseModel):
    rule: str
    title: str
    kind: str  # step | document
    requested: int
    pending: int
    withdrawn: int
    decided: int
    approved: int
    changes_requested: int
    rejected: int
    approval_rate: float | None  # approved / decided
    median_wait_seconds: int | None  # requested -> decided
    median_active_review_seconds: int | None  # per approval, summed over its viewings
    reviews_tracked: int  # approvals with any active review time recorded
    by_workflow_version: list[VersionRate]


class Oversight(BaseModel):
    interventions: int
    by_type: dict[str, int]
    decisions: int
    steps_run: int
    intervention_rate: float | None  # interventions / lifecycle steps run


class Cost(BaseModel):
    tokens: Tokens
    failed_run_tokens: Tokens
    approval_wait_seconds: int  # sum of requested -> decided
    active_review_seconds: int  # sum of reported active review time
    money: None = None  # no price list or hourly rates yet


class AgentStats(BaseModel):
    since: datetime
    until: datetime
    workflow_version: int | None
    runs_by_agent: list[AgentRunStats]
    runs_by_day: list[DayCount]
    steps: list[StepStats]
    waiting: Waiting
    approvals: list[ApprovalStats]
    oversight: Oversight
    cost: Cost


# ---------------------------------------------------------------- query


async def agent_stats(
    session: AsyncSession, *, days: int = 30, workflow_version: int | None = None
) -> AgentStats:
    until = datetime.now(UTC)
    since = until - timedelta(days=days)
    plan_version = AgentPlan.plan["workflow_version"].as_integer()

    # -- runs
    run_query = (
        select(AgentExecution, AgentDefinition.stable_name, AgentDefinition.version)
        .join(AgentDefinition, AgentDefinition.id == AgentExecution.agent_definition_id)
        .where(AgentExecution.created_at >= since)
    )
    if workflow_version is not None:  # only lifecycle agents belong to a workflow version
        run_query = (
            run_query.join(AgentTask, AgentTask.id == AgentExecution.task_id)
            .join(AgentPlan, AgentPlan.id == AgentTask.plan_id)
            .where(plan_version == workflow_version)
        )
    runs = (await session.execute(run_query)).all()
    usage_events = await _results(session, [e.id for e, *_ in runs])
    by_agent: dict[tuple[str, int], list[tuple[AgentExecution, dict[str, Any]]]] = defaultdict(list)
    daily: dict[date, Counter[str]] = defaultdict(Counter)
    cost_tokens, failed_tokens = Tokens(), Tokens()
    for execution, name, version in runs:
        event = usage_events.get(execution.id)
        payload = event.payload if event is not None else {}
        usage = payload.get("usage") or (payload.get("extraction") or {}).get("usage") or {}
        by_agent[(name, version)].append((execution, usage))
        daily[execution.created_at.astimezone(UTC).date()][execution.status] += 1
        cost_tokens.add(usage)
        if execution.status == "failed":
            failed_tokens.add(usage)

    runs_by_agent = [
        _agent_stats(name, version, rows) for (name, version), rows in sorted(by_agent.items())
    ]
    runs_by_day = [
        DayCount(day=d, completed=daily[d]["completed"], failed=daily[d]["failed"])
        for d in (since.date() + timedelta(days=i) for i in range(days + 1))
        if d <= until.date()
    ]

    # -- lifecycle steps
    step_query = (
        select(AgentTask)
        .join(AgentPlan, AgentPlan.id == AgentTask.plan_id)
        .where(AgentTask.created_at >= since, AgentTask.input_refs.has_key("step"))
    )
    if workflow_version is not None:
        step_query = step_query.where(plan_version == workflow_version)
    tasks = (await session.scalars(step_query)).all()
    step_rows: dict[tuple[str | None, str, str | None], Counter[str]] = defaultdict(Counter)
    for task in tasks:
        inputs = task.input_refs or {}
        outcome = (task.result_refs or {}).get("outcome") or task.status
        step_rows[(inputs.get("stage"), inputs["step"], inputs.get("kind"))][outcome] += 1
    steps = [
        StepStats(
            stage=stage,
            step=step,
            kind=kind,
            runs=sum(c.values()),
            outcomes=dict(c),
            failed=c.get("failed", 0),
        )
        for (stage, step, kind), c in sorted(step_rows.items(), key=lambda kv: -sum(kv[1].values()))
    ]

    approvals, wait_total, review_total = await _approval_stats(session, since, workflow_version)
    oversight = await _oversight(session, since, workflow_version, len(tasks))
    return AgentStats(
        since=since,
        until=until,
        workflow_version=workflow_version,
        runs_by_agent=runs_by_agent,
        runs_by_day=runs_by_day,
        steps=steps,
        waiting=await _waiting(session),
        approvals=approvals,
        oversight=oversight,
        cost=Cost(
            tokens=cost_tokens,
            failed_run_tokens=failed_tokens,
            approval_wait_seconds=wait_total,
            active_review_seconds=review_total,
        ),
    )


def _agent_stats(
    name: str, version: int, rows: list[tuple[AgentExecution, dict[str, Any]]]
) -> AgentRunStats:
    statuses = Counter(e.status for e, _ in rows)
    durations = [
        int((e.finished_at - e.started_at).total_seconds() * 1000)
        for e, _ in rows
        if e.status == "completed" and e.started_at and e.finished_at
    ]
    tokens, failed = Tokens(), Tokens()
    for execution, usage in rows:
        tokens.add(usage)
        if execution.status == "failed":
            failed.add(usage)
    finished = statuses["completed"] + statuses["failed"]
    return AgentRunStats(
        agent=name,
        version=version,
        runs=len(rows),
        completed=statuses["completed"],
        failed=statuses["failed"],
        in_progress=sum(statuses[s] for s in ("queued", "running", "waiting")),
        success_rate=statuses["completed"] / finished if finished else None,
        median_duration_ms=int(statistics.median(durations)) if durations else None,
        tokens=tokens,
        failed_run_tokens=failed,
    )


async def _waiting(session: AsyncSession) -> Waiting:
    pending = (
        await session.execute(
            select(func.count(), func.min(Approval.requested_at)).where(
                Approval.status == "pending"
            )
        )
    ).one()
    escalations = (
        await session.execute(
            select(func.count(), func.min(AgentTask.created_at)).where(
                AgentTask.status == "waiting", AgentTask.input_refs.has_key("reason")
            )
        )
    ).one()
    holds = dict(
        (
            await session.execute(
                select(CaseHold.hold_type, func.count())
                .where(CaseHold.status == "active")
                .group_by(CaseHold.hold_type)
            )
        ).all()
    )
    return Waiting(
        approvals=pending[0],
        oldest_approval_at=pending[1],
        escalations=escalations[0],
        oldest_escalation_at=escalations[1],
        active_holds=sum(holds.values()),
        holds_by_type=holds,
        documents_in_review=await session.scalar(
            select(func.count()).where(Document.status == "review")
        )
        or 0,
        agent_runs_in_progress=await session.scalar(
            select(func.count()).where(AgentExecution.status.in_(("queued", "running")))
        )
        or 0,
    )


async def _approval_stats(
    session: AsyncSession, since: datetime, workflow_version: int | None
) -> tuple[list[ApprovalStats], int, int]:
    """Per-rule approval stats, plus total wait seconds and total active review seconds."""
    plan_version = AgentPlan.plan["workflow_version"].as_integer()
    query = (
        select(Approval, AgentTask, plan_version)
        .outerjoin(AgentTask, _TASK_OF_APPROVAL)
        .outerjoin(AgentPlan, AgentPlan.id == AgentTask.plan_id)
        .where(Approval.requested_at >= since)
    )
    if workflow_version is not None:
        query = query.where(plan_version == workflow_version)
    rows = (await session.execute(query)).all()
    review = await _review_seconds(session, [a.id for a, *_ in rows])

    groups: dict[str, list[tuple[Approval, AgentTask | None, int | None]]] = defaultdict(list)
    for approval, task, version in rows:
        rule = ((task.result_refs or {}).get("approval_rule") if task else None) or (
            f"({approval.approval_type})"
        )
        groups[rule].append((approval, task, version))

    out: list[ApprovalStats] = []
    wait_total = review_total = 0
    for rule, items in sorted(groups.items()):
        statuses = Counter(a.status for a, *_ in items)
        decided = [a for a, *_ in items if a.status in DECIDED]
        waits = [int((a.decided_at - a.requested_at).total_seconds()) for a in decided
                 if a.decided_at]  # fmt: skip
        reviews = [review[a.id] for a, *_ in items if a.id in review]
        versions: dict[int | None, Counter[str]] = defaultdict(Counter)
        for approval, _task, version in items:
            if approval.status in DECIDED:
                versions[version][approval.status] += 1
        first_task = next((t for _, t, _ in items if t is not None), None)
        title = ((first_task.result_refs or {}).get("step") if first_task else None) or rule
        stats = ApprovalStats(
            rule=rule,
            title=title,
            kind="document" if items[0][0].target_type == "document" else "step",
            requested=len(items),
            pending=statuses["pending"],
            withdrawn=statuses["withdrawn"],
            decided=len(decided),
            approved=statuses["approved"],
            changes_requested=statuses["changes_requested"],
            rejected=statuses["rejected"],
            approval_rate=statuses["approved"] / len(decided) if decided else None,
            median_wait_seconds=int(statistics.median(waits)) if waits else None,
            median_active_review_seconds=int(statistics.median(reviews)) if reviews else None,
            reviews_tracked=len(reviews),
            by_workflow_version=[
                VersionRate(
                    workflow_version=v,
                    decided=sum(c.values()),
                    approved=c["approved"],
                    approval_rate=c["approved"] / sum(c.values()),
                )
                for v, c in sorted(versions.items(), key=lambda kv: (kv[0] is None, kv[0]))
            ],
        )
        wait_total += sum(waits)
        review_total += sum(reviews)
        out.append(stats)
    return out, wait_total, review_total


async def _review_seconds(session: AsyncSession, approval_ids: list[UUID]) -> dict[UUID, int]:
    """Active review seconds per approval, summed over every viewing."""
    if not approval_ids:
        return {}
    rows = await session.execute(
        select(AuditEvent.entity_id, AuditEvent.metadata_["active_seconds"].as_integer()).where(
            AuditEvent.action == REVIEW_ACTION, AuditEvent.entity_id.in_(approval_ids)
        )
    )
    totals: Counter[UUID] = Counter()
    for approval_id, seconds in rows.all():
        totals[approval_id] += int(seconds or 0)
    return dict(totals)


async def _oversight(
    session: AsyncSession, since: datetime, workflow_version: int | None, steps_run: int
) -> Oversight:
    query = (
        select(CaseEvent.event_type, func.count())
        .where(
            CaseEvent.actor_type == "human",
            CaseEvent.occurred_at >= since,
            CaseEvent.event_type.in_([*INTERVENTIONS, "approval.approved"]),
        )
        .group_by(CaseEvent.event_type)
    )
    if workflow_version is not None:  # cases whose newest plan runs that version
        versioned = select(AgentPlan.case_id).where(
            AgentPlan.plan["workflow_version"].as_integer() == workflow_version
        )
        query = query.where(CaseEvent.case_id.in_(versioned))
    counts = dict((await session.execute(query)).all())
    by_type = {label: counts.get(event, 0) for event, label in INTERVENTIONS.items()}
    interventions = sum(by_type.values())
    decision_events = ("approval.approved", "approval.changes_requested", "approval.rejected")
    decisions = sum(counts.get(e, 0) for e in decision_events)
    return Oversight(
        interventions=interventions,
        by_type=by_type,
        decisions=decisions,
        steps_run=steps_run,
        intervention_rate=interventions / steps_run if steps_run else None,
    )
