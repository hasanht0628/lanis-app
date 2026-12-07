"""Deadlines for `wait` and `await` steps: opened from a firm rule, counted by the shared deadline
math (app/lifecycle/calendar.py), never left open (decision D37).

Every `case_deadlines` row records how its date was reached: `approved_rule_ref` (rule@version),
`jurisdiction_timezone`, `source_event_id` (the counting start) and `calculation_inputs` (rule
and calendar versions, the counting parameters, the explanation lines, the step's task id and,
for an await, the events it waits for). A row is opened once per step run (task id): a later
visit of the same step opens a new one.

Case events: `deadline.opened`, then `deadline.elapsed` (completed) or `deadline.cancelled`
(an awaited event came first, or a hold interrupted the step).

Background deadlines (docs/litigation.md c) are the same rows, tagged `background: <name>` in
`calculation_inputs`, counted from the event that started them; when one runs out the case also
gets a `<name>.elapsed` event.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import func, or_, select, update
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
    BackgroundClock,
    BackgroundElapsedInput,
    BackgroundInput,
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


def _require_await_deadline(rule: CountingRule, ref: str) -> None:
    """An await's window is `start day <= occurred_on <= due date`. That is an end-of-day rule."""
    if rule.takes_effect != "end_of_day":
        raise ConfigurationError(
            f"{ref}: an await deadline must run out at the end of the due date"
        )


def _local_day(moment: datetime, timezone: str) -> date:
    """The calendar day of `moment` in `timezone`. `due_date` counts from this day."""
    return moment.astimezone(ZoneInfo(timezone)).date()


def served_by_mail(payload: Mapping[str, Any] | None) -> bool:
    """Whether the counting-start event was service by mail.

    Reported fields live under `details` (`served_by_mail: yes` on counterclaim_filed). A
    top-level `by_mail` is still honored for events recorded that way.
    """
    body = payload or {}
    details = body.get("details")
    if not isinstance(details, Mapping):
        details = {}
    if body.get("by_mail") or details.get("by_mail"):
        return True
    return details.get("served_by_mail") == "yes"


def _seen_event(event: CaseEvent) -> SeenEvent:
    raw = (event.payload or {}).get("occurred_on")
    occurred_on = date.fromisoformat(raw) if isinstance(raw, str) else None
    return SeenEvent(event_id=event.id, event_type=event.event_type, occurred_on=occurred_on)


async def _open(
    session: AsyncSession,
    case_id: UUID,
    task_id: UUID,
    rule_key: str,
    events: list[str],
    *,
    source_event_id: UUID | None = None,
    background: str | None = None,
) -> tuple[DeadlineInfo, CaseEvent, str]:
    rules = await load_rule_set(session)
    rule = rules.get(rule_key)
    if rule is None or rule.enforcement_type != "deadline_check":
        raise ConfigurationError(f"No deadline rule {rule_key!r} in force")
    configured = rule.parameters.get("from_event")
    if not configured:
        raise ConfigurationError(f"{rule.ref}: a deadline rule needs from_event")
    # One event type, or a list: counting starts at the LATEST of them (e.g. D43: the later of
    # the notice mailing and a dispute response mailing).
    from_events = [configured] if isinstance(configured, str) else list(configured)
    if source_event_id is not None:  # a background deadline: counted from what started it
        source = await session.get(CaseEvent, source_event_id)
        if source is not None and (
            source.case_id != case_id or source.event_type not in from_events
        ):
            raise ConfigurationError(f"{rule.ref} does not count from {source.event_type}")
    else:
        # A reported event with verified:false (a vendor return nobody has confirmed) does not
        # start the clock. System events such as validation_notice.mailed have no such flag.
        verified = CaseEvent.payload["verified"].astext
        source = await session.scalar(
            select(CaseEvent)
            .where(
                CaseEvent.case_id == case_id,
                CaseEvent.event_type.in_(from_events),
                or_(verified.is_(None), verified != "false"),
            )
            .order_by(CaseEvent.occurred_at.desc(), CaseEvent.recorded_at.desc())
            .limit(1)
        )
    if source is None:
        names = " / ".join(from_events)
        raise PermanentBusinessError(f"No verified {names} event to count {rule.ref} from")
    from_event = source.event_type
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
        return info, source, existing.jurisdiction_timezone
    parsed, calendar = counting(rules, rule)
    if events:
        _require_await_deadline(parsed, rule.ref)
    zone = await case_timezone(session, case_id)
    try:
        due: DueDate = due_date(
            source.occurred_at,
            parsed,
            zone,
            calendar,
            by_mail=served_by_mail(source.payload),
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
            **({"background": background} if background else {}),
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
                **({"background": background} if background else {}),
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
    return info, source, zone


async def open_deadline(db: Database, params: DeadlineInput) -> DeadlineInfo:
    """A `wait` step's deadline."""
    async with db.session() as session:
        info, _, _ = await _open(session, params.case_id, params.task_id, params.rule_key, [])
        await session.commit()
    return info


async def open_await(db: Database, params: AwaitInput) -> AwaitOpened:
    """An `await` step's deadline, plus the first awaited event that already happened (verified,
    dated from the counting start's local day through the due date) - so an early event is
    never missed."""
    async with db.session() as session:
        info, source, zone = await _open(
            session, params.case_id, params.task_id, params.rule_key, params.events
        )
        if info.due_date is None:
            raise ConfigurationError(f"{info.rule_ref}: the deadline has no due date")
        start_on = _local_day(source.occurred_at, zone)
        opened = await session.get(CaseDeadline, info.deadline_id)
        assert opened is not None
        consumed = await _consumed_event_ids(session, params.case_id, opened.deadline_type)
        occurred_on = CaseEvent.payload["occurred_on"].astext
        filters = [
            CaseEvent.case_id == params.case_id,
            CaseEvent.event_type.in_(params.events),
            occurred_on >= start_on.isoformat(),
            occurred_on <= info.due_date.isoformat(),
            CaseEvent.payload["verified"].astext == "true",
        ]
        if consumed:
            filters.append(CaseEvent.id.notin_(consumed))
        already = await session.scalar(
            select(CaseEvent)
            .where(*filters)
            .order_by(CaseEvent.occurred_at, CaseEvent.recorded_at)
            .limit(1)
        )
        await session.commit()
    seen = _seen_event(already) if already else None
    return AwaitOpened(deadline=info, already=seen, start_on=start_on, consumed=sorted(consumed))


async def open_background(db: Database, params: BackgroundInput) -> BackgroundClock:
    """A background deadline, started by a verified event (counted from that event)."""
    async with db.session() as session:
        info, _, _ = await _open(
            session,
            params.case_id,
            params.request_id,
            params.rule_key,
            params.closed_by,
            source_event_id=params.started_by_event_id,
            background=params.name,
        )
        await session.commit()
    return BackgroundClock(deadline_id=info.deadline_id, due_at=info.due_at, rule_ref=info.rule_ref)


async def background_elapsed(db: Database, params: BackgroundElapsedInput) -> None:
    """It ran out: `deadline.elapsed` and a `<name>.elapsed` case event (once)."""
    await close_deadline(
        db, CloseDeadlineInput(deadline_id=params.deadline_id, status="completed", reason="elapsed")
    )
    async with db.session() as session:
        exists = await session.scalar(
            select(CaseEvent.id).where(
                CaseEvent.case_id == params.case_id,
                CaseEvent.event_type == f"{params.name}.elapsed",
                CaseEvent.correlation_id == params.deadline_id,
            )
        )
        if exists is None:
            session.add(
                _event(
                    params.case_id,
                    f"{params.name}.elapsed",
                    {"deadline_id": str(params.deadline_id), "background": params.name},
                    correlation=params.deadline_id,
                )
            )
            await session.commit()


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
    happened on or before the deadline and on or after the counting start - reported too late
    to count. An event dated before the counting start is not late for that deadline."""
    rows = await session.scalars(
        select(CaseDeadline)
        .where(
            CaseDeadline.case_id == case_id,
            CaseDeadline.status == "completed",
            CaseDeadline.due_at > occurred_at,
            CaseDeadline.calculation_inputs["events"].contains([event_type]),
        )
        .order_by(CaseDeadline.due_at.desc())
    )
    return next((row for row in rows if _on_or_after_start(row, occurred_at)), None)


def _on_or_after_start(deadline: CaseDeadline, occurred_at: datetime) -> bool:
    """The event's local day is on or after the counting start's local day."""
    inputs = deadline.calculation_inputs or {}
    start_raw = inputs.get("start")
    zone = deadline.jurisdiction_timezone
    if not start_raw or not zone:
        return True
    start = datetime.fromisoformat(str(start_raw))
    return _local_day(occurred_at, zone) >= _local_day(start, zone)


async def _consumed_event_ids(
    session: AsyncSession, case_id: UUID, deadline_type: str
) -> set[UUID]:
    """Events that already cancelled a deadline of this type (an earlier run of the step)."""
    cancelled = (
        await session.scalars(
            select(CaseEvent).where(
                CaseEvent.case_id == case_id,
                CaseEvent.event_type == "deadline.cancelled",
                CaseEvent.payload["reason"].astext == "event",
            )
        )
    ).all()
    pairs: list[tuple[UUID, UUID]] = []
    for row in cancelled:
        payload = row.payload or {}
        event_id, deadline_id = _uuid(payload.get("event_id")), _uuid(payload.get("deadline_id"))
        if event_id is not None and deadline_id is not None:
            pairs.append((event_id, deadline_id))
    if not pairs:
        return set()
    rows = (
        await session.scalars(
            select(CaseDeadline).where(
                CaseDeadline.id.in_([deadline_id for _, deadline_id in pairs])
            )
        )
    ).all()
    same = {row.id for row in rows if row.deadline_type == deadline_type}
    return {event_id for event_id, deadline_id in pairs if deadline_id in same}


def _uuid(value: Any) -> UUID | None:
    try:
        return UUID(str(value))
    except (TypeError, ValueError):
        return None
