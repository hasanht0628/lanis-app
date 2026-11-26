"""Which roles may use which part of the staff API (v1 is firm staff only).

These are the API's own checks. Decisions are checked again where they are made: the firm rule
of each approval step names its approver roles (and the approvals trigger requires an attorney
for attorney approvals); hold release roles come from the workflow definition; resuming needs
attorney / reviewer / firm_admin (app/services/lifecycle.py).
"""

from __future__ import annotations

from app.db.models import UserRole

STAFF: frozenset[str] = frozenset(
    {UserRole.FIRM_ADMIN, UserRole.ATTORNEY, UserRole.REVIEWER, UserRole.OPERATOR}
)
DECIDERS: frozenset[str] = frozenset({UserRole.FIRM_ADMIN, UserRole.ATTORNEY, UserRole.REVIEWER})
