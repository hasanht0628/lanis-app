"""Active review time: how long a person actually had an approval open (and visible).

The web app measures it on the approval page and reports it when the person leaves or decides.
Stored append-only in `audit_events` (action `approval.reviewed`), one row per viewing, so the
stats can show people's time next to the wait time (requested -> decided).
"""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import NotFoundError
from app.db.models import Approval, AuditEvent

REVIEW_ACTION = "approval.reviewed"
MAX_SECONDS_PER_VIEW = 2 * 60 * 60  # a tab left open overnight is not two hours of review


async def record_review_time(
    session: AsyncSession, *, approval_id: UUID, user_id: UUID, active_seconds: int
) -> int:
    """Store one viewing; returns the seconds kept (capped). Caller commits."""
    approval = await session.get(Approval, approval_id)
    if approval is None:
        raise NotFoundError(f"Approval {approval_id} not found")
    kept = max(0, min(active_seconds, MAX_SECONDS_PER_VIEW))
    session.add(
        AuditEvent(
            case_id=approval.case_id,
            actor_type="human",
            actor_id=user_id,
            action=REVIEW_ACTION,
            entity_type="approval",
            entity_id=approval.id,
            metadata_={
                "active_seconds": kept,
                "reported_seconds": active_seconds,
                "approval_status": approval.status,
                "source": "web",
            },
        )
    )
    return kept
