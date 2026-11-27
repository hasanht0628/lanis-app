"""Reported events (decisions D35, D36, D38).

Every reported event is written as a case event NAMED AFTER IT (`event_type = 'answer_filed'`),
whether or not it opens a hold, so an await step can find it later:

* who may report it comes from the definition's `reported_by` roles (a person must be active and
  have one of them);
* `occurred_at` is when it really happened: for a `dated` event the reported `occurred_on`, as
  the start of that day in the case's time zone (the report time stays in `recorded_at`); for
  other events, the moment it was reported;
* `payload.verified`: a person's report is verified. An agent or vendor report is unverified
  until piece 5 verifies it, even when `needs_verification` is left at its default.

If a dated event happened on or before an elapsed deadline that was waiting for it, the result
says so (`late_for_deadline`): the workflow escalates instead of ignoring it (D33).
Messages name ids, roles and event types only, never the note's text.
"""

from __future__ import annotations

from datetime import datetime, time
from zoneinfo import ZoneInfo

from sqlalchemy import func, select

from app.core.errors import PermanentBusinessError, PermissionDeniedError
from app.db.models import CaseEvent, User
from app.db.session import Database
from app.documents.case_data import case_timezone
from app.services import litigation
from app.services.deadlines import late_for_deadline
from app.services.lifecycle import _event
from app.workflows.contracts.lifecycle import EventRecorded, RecordEventInput


async def record_event(db: Database, params: RecordEventInput) -> EventRecorded:
    async with db.session() as session:
        existing = await session.get(CaseEvent, params.request_id)
        if existing is not None:  # repeated activity
            return _recorded(existing)
        actor_type, actor_id = "system", None
        if params.source == "person":
            if params.reported_by_user_id is None:
                raise PermissionDeniedError(f"{params.event_type}: a person must be named")
            user = await session.get(User, params.reported_by_user_id)
            if user is None or user.status != "active":
                raise PermissionDeniedError(f"{params.event_type}: the user must be active")
            if not set(params.reported_by_roles) & set(user.roles):
                raise PermissionDeniedError(
                    f"{params.event_type} may be reported by {sorted(params.reported_by_roles)}"
                )
            actor_type, actor_id = "human", user.id
        else:
            actor_type = "agent" if params.source == "agent" else "vendor"
        # Piece 5 is what verifies a feed. Until then a non-person report never counts as verified,
        # so a vendor return cannot resolve an await or start a deadline on its own.
        verified = params.source == "person"
        now = await session.scalar(select(func.now()))
        occurred_at = now
        if params.dated:
            if params.occurred_on is None:
                raise PermanentBusinessError(f"{params.event_type}: occurred_on is required")
            zone = await case_timezone(session, params.case_id)
            occurred_at = datetime.combine(params.occurred_on, time.min, ZoneInfo(zone))
            if occurred_at > now:
                raise PermanentBusinessError(f"{params.event_type}: occurred_on is in the future")
        late = None
        if verified and params.dated:
            found = await late_for_deadline(session, params.case_id, params.event_type, occurred_at)
            late = found
        event = _event(
            params.case_id,
            params.event_type,
            {
                "title": params.title,
                "source": params.source,
                "source_reference": params.source_reference,
                "verified": verified,
                "needs_verification": params.needs_verification,
                "occurred_on": params.occurred_on.isoformat() if params.occurred_on else None,
                "note": params.note,
                "details": params.details,
                "late_for_deadline": str(late.id) if late is not None else None,
            },
            actor_type=actor_type,
            actor_id=actor_id,
            event_id=params.request_id,
        )
        event.occurred_at = occurred_at
        session.add(event)
        if params.court:  # also a court_activities row; a verified one moves the lawsuit (D40)
            await litigation.record_court_event(
                session,
                params.case_id,
                event,
                verified=verified,
                details=params.details,
                actor_type=actor_type,
                actor_id=actor_id,
                source_reference=params.source_reference,
            )
        if late is not None:
            session.add(
                _event(
                    params.case_id,
                    "event.reported_late",
                    {
                        "event_id": str(params.request_id),
                        "event": params.event_type,
                        "deadline_id": str(late.id),
                        "due_at": late.due_at.isoformat(),
                    },
                )
            )
        await session.commit()
        return _recorded(event)


def _recorded(event: CaseEvent) -> EventRecorded:
    payload = event.payload or {}
    return EventRecorded(
        event_id=event.id,
        verified=bool(payload.get("verified")),
        occurred_at=event.occurred_at,
        late_for_deadline=payload.get("late_for_deadline"),
    )
