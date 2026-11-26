"""Deadlines for `wait` and `await` steps: opened from a firm rule, counted by the shared deadline
math (app/lifecycle/calendar.py), never left open (decision D37).

Every `case_deadlines` row records how its date was reached: `approved_rule_ref` (rule@version),
`jurisdiction_timezone`, `source_event_id` (the counting start) and `calculation_inputs` (rule
and calendar versions, the counting parameters, the explanation lines, the step's task id and,
for an await, the events it waits for). A row is opened once per step run (task id): a later
visit of the same step opens a new one.

Case events: `deadline.opened`, then `deadline.elapsed` (completed) or `deadline.cancelled`
(an awaited event came first, or a hold interrupted the step).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ConfigurationError, PermanentBusinessError
from app.db.models import CaseDeadline, CaseEvent
from app.db.session import Database
from app.documents.case_data import case_timezone
from app.lifecycle.calendar import Calendar, CountingError, CountingRule, DueDate, due_date
from app.rules.repository import Rule, RuleSet, load_rule_set
from app.services.lifecycle import _event
from app.workflows.contracts.lifecycle import (
    AwaitInput,
    AwaitOpened,
    CloseDeadlineInput,
    DeadlineInfo,
    DeadlineInput,
    SeenEvent,
)


def counting(rules: RuleSet, rule: Rule) -> tuple[CountingRule, Calendar | None]:
    """The rule's counting parameters and the holiday calendar it names (in force now)."""
    try:
        parsed = CountingRule.from_parameters(rule.ref, rule.parameters)
        calendar = None
        if parsed.calendar:
            found = rules.get(parsed.calendar)
            if found is None:
                raise ConfigurationError(f"{rule.ref}: no calendar {parsed.calendar} in force")
            calendar = Calendar.from_parameters(found.rule_key, found.ref, found.parameters)
    except CountingError as exc:
        raise ConfigurationError(str(exc)) from None
    return parsed, calendar


async def _open(
    session: AsyncSession, case_id: UUID, task_id: UUID, rule_key: str, events: list[str]
) -> tuple[DeadlineInfo, CaseEvent]:
    rules = await load_rule_set(session)
    rule = rules.get(rule_key)
    if rule is None or rule.enforcement_type != "deadline_check":
        raise ConfigurationError(f"No deadline rule {rule_key!r} in force")
    from_event = rule.parameters.get("from_event")
    if not from_event:
        raise ConfigurationError(f"{rule.ref}: a deadline rule needs from_event")
    source = await session.scalar(
        select(CaseEvent)
        .where(CaseEvent.case_id == case_id, CaseEvent.event_type == from_event)
        .order_by(CaseEvent.occurred_at.desc(), CaseEvent.recorded_at.desc())
        .limit(1)
    )
    if source is None:
        raise PermanentBusinessError(f"No {from_event} event to count {rule.ref} from")
    existing = await session.scalar(
        select(CaseDeadline).where(
            CaseDeadline.case_id == case_id,
            CaseDeadline.calculation_inputs["task_id"].astext == str(task_id),
        )
    )
    if existing is not None:  # repeated activity
        inputs = existing.calculation_inputs or {}
        info = DeadlineInfo(
            deadline_id=existing.id,
            due_at=existing.due_at,
            rule_ref=existing.approved_rule_ref or rule.ref,
            due_date=inputs.get("due_date"),
            explanation=list(inputs.get("explanation") or []),
        )
        return info, source
    parsed, calendar = counting(rules, rule)
    zone = await case_timezone(session, case_id)
    try:
        due: DueDate = due_date(
            source.occurred_at,
            parsed,
            zone,
            calendar,
            by_mail=bool((source.payload or {}).get("by_mail")),
            rule_ref=rule.ref,
            start_label=f"{from_event} ({source.id})",
        )
    except CountingError as exc:
        raise PermanentBusinessError(f"{rule.ref}: {exc}") from None
    deadline_type = rule.parameters.get("deadline_type") or rule_key
    deadline = CaseDeadline(
        case_id=case_id,
        deadline_type=deadline_type,
        due_at=due.due_at,
        jurisdiction_timezone=zone,
        source_event_id=source.id,
        approved_rule_ref=rule.ref,
        calculation_inputs={
            **due.inputs,
            "from_event": from_event,
            "task_id": str(task_id),
            "events": events,
            "explanation": list(due.explanation),
        },
    )
    session.add(deadline)
    await session.flush()
    session.add(
        _event(
            case_id,
            "deadline.opened",
            {
                "deadline_id": str(deadline.id),
                "deadline_type": deadline_type,
                "due_date": due.due_date.isoformat(),
                "due_at": due.due_at.isoformat(),
                "rule": rule.ref,
                "calendar": calendar.ref if calendar else None,
                "events": events,
            },
            correlation=task_id,
        )
    )
    info = DeadlineInfo(
        deadline_id=deadline.id,
        due_at=due.due_at,
        rule_ref=rule.ref,
        due_date=due.due_date,
        explanation=list(due.explanation),
    )
    return info, source


async def open_deadline(db: Database, params: DeadlineInput) -> DeadlineInfo:
    """A `wait` step's deadline."""
    async with db.session() as session:
        info, _ = await _open(session, params.case_id, params.task_id, params.rule_key, [])
        await session.commit()
    return info


async def open_await(db: Database, params: AwaitInput) -> AwaitOpened:
    """An `await` step's deadline, plus the first awaited event that already happened (verified,
    since the counting start, before the deadline) - so an early event is never missed."""
    async with db.session() as session:
        info, source = await _open(
            session, params.case_id, params.task_id, params.rule_key, params.events
        )
        already = await session.scalar(
            select(CaseEvent)
            .where(
                CaseEvent.case_id == params.case_id,
                CaseEvent.event_type.in_(params.events),
                CaseEvent.occurred_at >= source.occurred_at,
                CaseEvent.occurred_at < info.due_at,
                CaseEvent.payload["verified"].astext == "true",
            )
            .order_by(CaseEvent.occurred_at, CaseEvent.recorded_at)
            .limit(1)
        )
        await session.commit()
    seen = SeenEvent(event_id=already.id, event_type=already.event_type) if already else None
    return AwaitOpened(deadline=info, already=seen)


async def close_deadline(db: Database, params: CloseDeadlineInput) -> None:
    """Complete (elapsed) or cancel (an event came first / interrupted) an open deadline."""
    async with db.session() as session:
        deadline = await session.get(CaseDeadline, params.deadline_id)
        if deadline is None or deadline.status != "open":  # repeated activity
            return
        await session.execute(
            update(CaseDeadline)
            .where(CaseDeadline.id == deadline.id, CaseDeadline.status == "open")
            .values(status=params.status, completed_at=func.now())
        )
        payload: dict[str, Any] = {"deadline_id": str(deadline.id), "reason": params.reason}
        if params.event is not None:
            payload |= {"event_id": str(params.event.event_id), "event": params.event.event_type}
        session.add(
            _event(
                deadline.case_id,
                "deadline.elapsed" if params.status == "completed" else "deadline.cancelled",
                payload,
            )
        )
        await session.commit()


async def complete_deadline(db: Database, deadline_id: UUID) -> None:
    await close_deadline(
        db, CloseDeadlineInput(deadline_id=deadline_id, status="completed", reason="elapsed")
    )


async def open_deadlines(db: Database, case_id: UUID) -> list[dict[str, Any]]:
    """Open deadlines of a case with their due date and explanation (for case-status)."""
    async with db.session() as session:
        rows = await session.scalars(
            select(CaseDeadline)
            .where(CaseDeadline.case_id == case_id, CaseDeadline.status == "open")
            .order_by(CaseDeadline.due_at)
        )
        return [
            {
                "id": row.id,
                "type": row.deadline_type,
                "due_at": row.due_at,
                "due_date": (row.calculation_inputs or {}).get("due_date"),
                "timezone": row.jurisdiction_timezone,
                "rule": row.approved_rule_ref,
                "explanation": (row.calculation_inputs or {}).get("explanation") or [],
            }
            for row in rows
        ]


async def late_for_deadline(
    session: AsyncSession, case_id: UUID, event_type: str, occurred_at: datetime
) -> CaseDeadline | None:
    """D33: an elapsed await deadline that was waiting for this event, which (by its real date)
    happened on or before the deadline - reported too late to count."""
    return await session.scalar(
        select(CaseDeadline)
        .where(
            CaseDeadline.case_id == case_id,
            CaseDeadline.status == "completed",
            CaseDeadline.due_at > occurred_at,
            CaseDeadline.calculation_inputs["events"].contains([event_type]),
        )
        .order_by(CaseDeadline.due_at.desc())
        .limit(1)
    )
