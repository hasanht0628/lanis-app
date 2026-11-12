"""Role assignment rules (service layer).

The database guarantees users.roles is well-formed (valid_user_roles_v12 + active-has-role
check). It cannot know WHO is changing roles - that is enforced here, and every user-management
API must go through `authorize_role_assignment` (schema_decisions_v1_2.md #21).
"""

from __future__ import annotations

from collections.abc import Iterable

from app.core.errors import PermanentBusinessError, PermissionDeniedError
from app.db.models.core import UserRole

# Only firm administrators may grant or revoke roles.
ROLE_ADMINISTRATORS = frozenset({UserRole.FIRM_ADMIN})


def validate_roles(roles: Iterable[str], *, active: bool = True) -> list[UserRole]:
    """Normalise and validate a role list, mirroring the database rules with clear errors."""
    validated: list[UserRole] = []
    for role in roles:
        try:
            parsed = UserRole(role)
        except ValueError:
            raise PermanentBusinessError(f"Unknown role {role!r}") from None
        if parsed in validated:
            raise PermanentBusinessError(f"Duplicate role {role!r}")
        validated.append(parsed)
    if active and not validated:
        raise PermanentBusinessError("An active user must have at least one role")
    return validated


def authorize_role_assignment(
    *,
    actor_roles: Iterable[str],
    actor_active: bool,
    new_roles: Iterable[str],
    target_active: bool = True,
) -> list[UserRole]:
    """Check the actor may assign roles, then return the validated role list to store."""
    if not actor_active or ROLE_ADMINISTRATORS.isdisjoint(set(actor_roles)):
        raise PermissionDeniedError("Only an active firm administrator can assign roles")
    return validate_roles(new_roles, active=target_active)
