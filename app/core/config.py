"""Typed configuration loaded from environment variables and the project `.env` file.

Each concern has its own settings class and env prefix, so moving from local to AWS
(RDS, self-hosted Temporal with mTLS) is a matter of changing environment variables.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]
ENV_FILE = PROJECT_ROOT / ".env"


def _settings_config(prefix: str = "") -> SettingsConfigDict:
    return SettingsConfigDict(
        env_prefix=prefix,
        env_file=ENV_FILE,
        env_file_encoding="utf-8",
        env_ignore_empty=True,  # `FOO=` in .env means "use the default"
        extra="ignore",
        # Validation errors must never echo the input: it holds passwords and keys.
        hide_input_in_errors=True,
    )


class DatabaseSettings(BaseSettings):
    model_config = _settings_config("DATABASE_")

    # SecretStr so the password never shows up in repr(), logs or error messages.
    url: SecretStr
    ssl_mode: Literal["disable", "require", "verify-full"] = "disable"
    ssl_root_cert: Path | None = None
    pool_size: int = Field(default=5, ge=1)
    max_overflow: int = Field(default=5, ge=0)
    connect_timeout_seconds: float = Field(default=5.0, gt=0)
    # SQL statement logging. Bound parameters are always hidden (they can contain PII).
    echo: bool = False

    @model_validator(mode="after")
    def _verify_full_needs_ca(self) -> DatabaseSettings:
        if self.ssl_mode == "verify-full" and self.ssl_root_cert is None:
            raise ValueError(
                "DATABASE_SSL_ROOT_CERT is required when DATABASE_SSL_MODE=verify-full"
            )
        return self


class TemporalSettings(BaseSettings):
    model_config = _settings_config("TEMPORAL_")

    address: str = "localhost:7233"
    namespace: str = "default"
    task_queue: str = "lanis-main"
    ui_url: str = "http://localhost:8233"
    connect_timeout_seconds: float = Field(default=5.0, gt=0)

    # Self-hosted Temporal with mTLS
    tls_enabled: bool = False
    tls_server_ca_path: Path | None = None
    tls_client_cert_path: Path | None = None
    tls_client_key_path: Path | None = None
    tls_server_name: str | None = None
    # API-key auth (Temporal Cloud style). Implies TLS.
    api_key: SecretStr | None = None
    # base64 of 32 random bytes: encrypts every payload Temporal stores (orchestration/codec.py).
    payload_encryption_key: SecretStr | None = None

    @model_validator(mode="after")
    def _client_cert_and_key_together(self) -> TemporalSettings:
        if (self.tls_client_cert_path is None) != (self.tls_client_key_path is None):
            raise ValueError(
                "TEMPORAL_TLS_CLIENT_CERT_PATH and TEMPORAL_TLS_CLIENT_KEY_PATH "
                "must be set together"
            )
        return self


class LlmSettings(BaseSettings):
    """Which LLM the agents use. Switching provider/model is a configuration change only
    (app/agents/models.py builds the model from these settings)."""

    model_config = _settings_config("LLM_")

    provider: Literal["anthropic"] = "anthropic"  # bedrock: added once AWS access exists
    model: str = "claude-opus-5-5"
    effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    max_output_tokens: int = Field(default=16000, ge=1024)
    request_timeout_seconds: float = Field(default=180.0, gt=0)
    # Standard Anthropic variable name (no LLM_ prefix). Never logged (SecretStr).
    anthropic_api_key: SecretStr | None = Field(default=None, validation_alias="ANTHROPIC_API_KEY")


class AuthSettings(BaseSettings):
    """Who is calling the API (app/auth). `dev`: local-only sign-in as a seeded user, tokens
    signed with AUTH_DEV_SIGNING_KEY. `oidc`: tokens issued by the firm's identity provider,
    verified against its published signing keys (JWKS)."""

    model_config = _settings_config("AUTH_")

    mode: Literal["dev", "oidc"] = "dev"
    dev_signing_key: SecretStr | None = None
    token_ttl_minutes: int = Field(default=480, ge=5, le=1440)
    oidc_issuer: str | None = None  # e.g. https://login.microsoftonline.com/<tenant>/v2.0
    oidc_audience: str | None = None  # the API's client id / audience
    oidc_client_id: str | None = None  # the web app's client id (sent to the browser)
    oidc_jwks_url: str | None = None  # default: discovered from the issuer
    oidc_email_claim: str = "email"


class LoggingSettings(BaseSettings):
    model_config = _settings_config("LOG_")

    level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    format: Literal["console", "json"] = "json"


class Settings(BaseSettings):
    model_config = _settings_config()

    app_env: Literal["local", "test", "staging", "production"] = "local"
    health_check_timeout_seconds: float = Field(default=3.0, gt=0)
    # base64 of 32 random bytes; encrypts SSNs at rest (app/core/pii.py). Interim until AWS KMS.
    pii_encryption_key: SecretStr | None = None
    # Local object storage (documents, vendor responses), encrypted with PII_ENCRYPTION_KEY.
    # Interim until S3 + KMS.
    storage_dir: Path = PROJECT_ROOT / ".data" / "objects"
    # Gotenberg (compose service): turns filled document templates into PDFs.
    gotenberg_url: str = "http://localhost:3000"
    gotenberg_timeout_seconds: float = Field(default=60.0, gt=0)

    database: DatabaseSettings = Field(default_factory=DatabaseSettings)  # type: ignore[arg-type]
    temporal: TemporalSettings = Field(default_factory=TemporalSettings)
    logging: LoggingSettings = Field(default_factory=LoggingSettings)
    llm: LlmSettings = Field(default_factory=LlmSettings)
    auth: AuthSettings = Field(default_factory=AuthSettings)

    def auth_problem(self) -> str | None:
        """Why this sign-in configuration must not serve requests (checked at API start-up)."""
        if self.auth.mode == "dev" and not self.is_local:
            return "AUTH_MODE=dev is only allowed when APP_ENV is local or test"
        if self.auth.mode == "oidc" and not (self.auth.oidc_issuer and self.auth.oidc_audience):
            return "AUTH_MODE=oidc needs AUTH_OIDC_ISSUER and AUTH_OIDC_AUDIENCE"
        return None

    @property
    def is_local(self) -> bool:
        return self.app_env in ("local", "test")


@lru_cache
def get_settings() -> Settings:
    return Settings()
