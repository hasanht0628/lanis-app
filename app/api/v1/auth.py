"""Sign-in. `dev` mode (local/test only): pick a seeded staff user and get a token. `oidc` mode:
the browser signs in with the firm's identity provider and sends its token; nothing to do here
except tell the browser where to sign in."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy import select

from app.api.deps import PrincipalDep, SessionDep, SettingsDep
from app.auth.permissions import STAFF
from app.auth.principal import Principal, resolve_principal
from app.auth.tokens import AuthenticationError, Claims, issue_dev_token
from app.core.config import Settings
from app.core.errors import NotFoundError
from app.db.models import User

router = APIRouter(tags=["auth"])


class OidcConfig(BaseModel):
    issuer: str
    client_id: str | None


class AuthConfig(BaseModel):
    mode: Literal["dev", "oidc"]
    oidc: OidcConfig | None


class Me(BaseModel):
    id: str
    email: str
    display_name: str
    roles: list[str]


class DevUser(BaseModel):
    email: str
    display_name: str
    roles: list[str]


class DevLogin(BaseModel):
    email: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_at: datetime
    user: Me


def _me(principal: Principal) -> Me:
    return Me(
        id=str(principal.user_id),
        email=principal.email,
        display_name=principal.display_name,
        roles=sorted(principal.roles),
    )


@router.get("/auth/config", response_model=AuthConfig)
async def auth_config(settings: SettingsDep) -> AuthConfig:
    auth = settings.auth
    oidc = OidcConfig(issuer=auth.oidc_issuer, client_id=auth.oidc_client_id) if (
        auth.mode == "oidc" and auth.oidc_issuer
    ) else None  # fmt: skip
    return AuthConfig(mode=auth.mode, oidc=oidc)


@router.get("/auth/dev-users", response_model=list[DevUser])
async def dev_users(settings: SettingsDep, session: SessionDep) -> list[DevUser]:
    """Local dev sign-in only: the active staff users to choose from."""
    _require_dev(settings)
    users = await session.scalars(select(User).where(User.status == "active").order_by(User.email))
    return [
        DevUser(email=u.email, display_name=u.display_name, roles=list(u.roles or []))
        for u in users
        if set(u.roles or []) & STAFF
    ]


@router.post("/auth/dev-login", response_model=TokenResponse)
async def dev_login(body: DevLogin, settings: SettingsDep, session: SessionDep) -> TokenResponse:
    """Local dev sign-in only: a token for a seeded staff user (no password - never in prod)."""
    _require_dev(settings)
    user = await session.scalar(select(User).where(User.email == body.email.lower()))
    if user is None:
        raise AuthenticationError("No such user")
    principal = await resolve_principal(session, Claims(subject=str(user.id), email=user.email,
                                                        user_id=user.id))  # fmt: skip
    if not principal.has_any(STAFF):
        raise AuthenticationError("Not a staff user")
    token, expires = issue_dev_token(settings.auth, user_id=user.id, email=user.email)
    return TokenResponse(access_token=token, expires_at=expires, user=_me(principal))


@router.get("/me", response_model=Me)
async def me(principal: PrincipalDep) -> Me:
    return _me(principal)


def _require_dev(settings: Settings) -> None:
    if settings.auth.mode != "dev" or not settings.is_local:
        raise NotFoundError("Not available")
