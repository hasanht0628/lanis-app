"""Bearer tokens: issue (dev mode only) and verify (dev or OIDC).

A verified token yields `Claims` (subject + email). The caller then resolves the staff member
from the `users` table (principal.py) - a valid token for someone who is not a user gets nothing.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from uuid import UUID

import httpx
import jwt
from jwt import PyJWKClient

from app.core.config import AuthSettings
from app.core.errors import ConfigurationError, LanisError

DEV_ISSUER = "lanis-dev"
DEV_AUDIENCE = "lanis-api"
DEV_ALGORITHM = "HS256"
OIDC_ALGORITHMS = ["RS256", "ES256"]


class AuthenticationError(LanisError):
    """No valid credentials (HTTP 401). The message never contains the token."""


@dataclass(frozen=True)
class Claims:
    subject: str
    email: str | None
    user_id: UUID | None = None  # dev tokens carry the user id directly


def issue_dev_token(settings: AuthSettings, *, user_id: UUID, email: str) -> tuple[str, datetime]:
    if settings.mode != "dev" or settings.dev_signing_key is None:
        raise ConfigurationError("Dev sign-in is disabled (AUTH_MODE / AUTH_DEV_SIGNING_KEY)")
    now = datetime.now(UTC)
    expires = now + timedelta(minutes=settings.token_ttl_minutes)
    token = jwt.encode(
        {
            "iss": DEV_ISSUER,
            "aud": DEV_AUDIENCE,
            "sub": str(user_id),
            "email": email,
            "iat": now,
            "exp": expires,
        },
        settings.dev_signing_key.get_secret_value(),
        algorithm=DEV_ALGORITHM,
    )
    return token, expires


async def verify_token(settings: AuthSettings, token: str) -> Claims:
    try:
        if settings.mode == "dev":
            return _verify_dev(settings, token)
        return await _verify_oidc(settings, token)
    except jwt.PyJWTError as exc:
        raise AuthenticationError(f"Invalid token ({type(exc).__name__})") from None


def _verify_dev(settings: AuthSettings, token: str) -> Claims:
    if settings.dev_signing_key is None:
        raise ConfigurationError("AUTH_DEV_SIGNING_KEY is not set - run `make setup`")
    data = jwt.decode(
        token,
        settings.dev_signing_key.get_secret_value(),
        algorithms=[DEV_ALGORITHM],
        audience=DEV_AUDIENCE,
        issuer=DEV_ISSUER,
        options={"require": ["exp", "sub", "iss", "aud"]},
    )
    return Claims(subject=data["sub"], email=data.get("email"), user_id=UUID(data["sub"]))


async def _verify_oidc(settings: AuthSettings, token: str) -> Claims:
    assert settings.oidc_issuer and settings.oidc_audience
    jwks_url = settings.oidc_jwks_url or await _discover_jwks_url(settings.oidc_issuer)
    client = _jwks_client(jwks_url)
    # PyJWKClient fetches (and caches) keys synchronously: keep it off the event loop.
    signing_key = await asyncio.to_thread(client.get_signing_key_from_jwt, token)
    data = jwt.decode(
        token,
        signing_key.key,
        algorithms=OIDC_ALGORITHMS,
        audience=settings.oidc_audience,
        issuer=settings.oidc_issuer,
        options={"require": ["exp", "sub", "iss", "aud"]},
    )
    email = data.get(settings.oidc_email_claim)
    return Claims(subject=str(data["sub"]), email=str(email).lower() if email else None)


@lru_cache(maxsize=4)
def _jwks_client(url: str) -> PyJWKClient:
    return PyJWKClient(url, cache_keys=True, lifespan=3600)


_DISCOVERED: dict[str, str] = {}


async def _discover_jwks_url(issuer: str) -> str:
    if issuer not in _DISCOVERED:
        url = issuer.rstrip("/") + "/.well-known/openid-configuration"
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                response = await client.get(url)
                response.raise_for_status()
                _DISCOVERED[issuer] = str(response.json()["jwks_uri"])
        except (httpx.HTTPError, KeyError, ValueError) as exc:
            raise AuthenticationError(
                f"Cannot reach the identity provider ({type(exc).__name__})"
            ) from None
    return _DISCOVERED[issuer]
