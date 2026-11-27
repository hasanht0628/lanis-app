"""Token verification: dev tokens and OIDC tokens (with a locally generated provider key)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from pydantic import SecretStr, ValidationError

from app.auth import tokens
from app.auth.tokens import AuthenticationError, issue_dev_token, verify_token
from app.core.config import AuthSettings, Settings

ISSUER = "https://login.example.com/tenant/v2.0"
AUDIENCE = "api://lanis"


def dev_settings(key: str = "k" * 43) -> AuthSettings:
    return AuthSettings(mode="dev", dev_signing_key=SecretStr(key))


async def test_dev_tokens_round_trip_and_are_bound_to_their_key() -> None:
    user_id = uuid4()
    token, expires = issue_dev_token(dev_settings(), user_id=user_id, email="a@example.com")
    claims = await verify_token(dev_settings(), token)
    assert (claims.user_id, claims.email) == (user_id, "a@example.com")
    assert expires > datetime.now(UTC)
    with pytest.raises(AuthenticationError):
        await verify_token(dev_settings("x" * 43), token)  # another key
    with pytest.raises(AuthenticationError):
        await verify_token(dev_settings(), token + "x")  # tampered


async def test_expired_dev_tokens_are_refused() -> None:
    now = datetime.now(UTC)
    expired = jwt.encode(
        {"iss": tokens.DEV_ISSUER, "aud": tokens.DEV_AUDIENCE, "sub": str(uuid4()),
         "iat": now - timedelta(hours=2), "exp": now - timedelta(hours=1)},
        "k" * 43, algorithm="HS256",
    )  # fmt: skip
    with pytest.raises(AuthenticationError, match="ExpiredSignature"):
        await verify_token(dev_settings(), expired)


@pytest.fixture
def provider(monkeypatch: pytest.MonkeyPatch) -> Any:
    """A fake identity provider: our own RSA key served as its JWKS signing key."""
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    monkeypatch.setattr(
        tokens,
        "_jwks_client",
        lambda _url: SimpleNamespace(
            get_signing_key_from_jwt=lambda _t: SimpleNamespace(key=private.public_key())
        ),
    )

    def sign(**overrides: Any) -> str:
        now = datetime.now(UTC)
        claims = {
            "iss": ISSUER,
            "aud": AUDIENCE,
            "sub": "idp-subject-1",
            "email": "Attorney@Example.com",
            "iat": now,
            "exp": now + timedelta(hours=1),
        }
        return jwt.encode({**claims, **overrides}, private, algorithm="RS256")

    return sign


def oidc_settings() -> AuthSettings:
    return AuthSettings(
        mode="oidc", oidc_issuer=ISSUER, oidc_audience=AUDIENCE, oidc_jwks_url="https://keys"
    )


async def test_oidc_tokens_are_checked_for_signature_issuer_and_audience(provider: Any) -> None:
    claims = await verify_token(oidc_settings(), provider())
    assert (claims.subject, claims.email, claims.user_id) == (
        "idp-subject-1", "attorney@example.com", None)  # fmt: skip
    for bad in (provider(aud="api://other"), provider(iss="https://evil.example.com"),
                provider(exp=datetime.now(UTC) - timedelta(minutes=1))):  # fmt: skip
        with pytest.raises(AuthenticationError):
            await verify_token(oidc_settings(), bad)
    with pytest.raises(AuthenticationError):  # an HS256 token signed with a guessed secret
        forged = jwt.encode({"sub": "x"}, "guessed-secret" * 4, algorithm="HS256")
        await verify_token(oidc_settings(), forged)


def test_dev_sign_in_is_refused_outside_local_and_test() -> None:
    from app.core.errors import ConfigurationError
    from app.main import create_app

    with pytest.raises(ConfigurationError, match="only allowed when APP_ENV is local or test"):
        create_app(Settings(app_env="production", auth=dev_settings()))
    with pytest.raises(ConfigurationError, match="needs AUTH_OIDC_ISSUER"):
        create_app(Settings(app_env="production", auth=AuthSettings(mode="oidc")))
    assert create_app(Settings(app_env="production", auth=oidc_settings())) is not None


def test_settings_errors_never_echo_secrets() -> None:
    """A model-level settings error used to print every raw input value, keys included."""
    from app.core.config import TemporalSettings

    secret = "do-not-print-this-value"
    with pytest.raises(ValidationError) as caught:
        TemporalSettings(tls_client_cert_path="cert.pem", payload_encryption_key=secret)  # type: ignore[arg-type]
    assert "must be set together" in str(caught.value)
    assert "print-this-value" not in str(caught.value)  # pydantic shortens echoed input
