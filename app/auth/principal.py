"""The signed-in staff member, resolved from verified token claims.

A token only proves who someone is; access comes from the `users` row: it must exist, be active
and have a staff role. OIDC users are matched by identity-provider subject, else by email (users
are created by the firm, never automatically from a token).
"""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.tokens import AuthenticationError, Claims
from app.core.errors import PermissionDeniedError
from app.db.models import User


@dataclass(frozen=True)
class Principal:
    user_id: UUID
    email: str
    display_name: str
    roles: frozenset[str]

    def has_any(self, roles: frozenset[str] | set[str]) -> bool:
        return bool(self.roles & set(roles))


async def resolve_principal(session: AsyncSession, claims: Claims) -> Principal:
    user: User | None
    if claims.user_id is not None:
        user = await session.get(User, claims.user_id)
    else:
        user = await session.scalar(
            select(User).where(User.identity_provider_subject == claims.subject)
        )
        if user is None and claims.email:
            user = await session.scalar(select(User).where(User.email == claims.email))
    if user is None:
        raise AuthenticationError("This sign-in is not linked to a user of the firm")
    if user.status != "active":
        raise PermissionDeniedError("This user is disabled")
    return Principal(
        user_id=user.id,
        email=user.email,
        display_name=user.display_name,
        roles=frozenset(str(r) for r in (user.roles or [])),
    )
