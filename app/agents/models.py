"""Builds the LLM for agents from LlmSettings - the ONLY module that knows about providers.

Switching provider or model is a configuration change (LLM_PROVIDER / LLM_MODEL / LLM_EFFORT).
To add a provider (e.g. Amazon Bedrock once AWS access exists): extend LlmSettings.provider and add
a branch to `build_model` and `build_model_settings`; agents and services stay unchanged.
"""

from __future__ import annotations

from typing import Any

from pydantic_ai.models import Model
from pydantic_ai.models.anthropic import AnthropicModel, AnthropicModelSettings
from pydantic_ai.providers.anthropic import AnthropicProvider
from pydantic_ai.settings import ModelSettings

from app.core.config import LlmSettings
from app.core.errors import ConfigurationError


def build_model(settings: LlmSettings) -> Model:
    if settings.provider == "anthropic":
        if settings.anthropic_api_key is None:
            raise ConfigurationError("ANTHROPIC_API_KEY is not set - add it to .env")
        provider = AnthropicProvider(api_key=settings.anthropic_api_key.get_secret_value())
        return AnthropicModel(settings.model, provider=provider)
    raise ConfigurationError(f"Unsupported LLM_PROVIDER {settings.provider!r}")


def build_model_settings(settings: LlmSettings) -> ModelSettings:
    if settings.provider == "anthropic":
        return AnthropicModelSettings(
            anthropic_effort=settings.effort,
            max_tokens=settings.max_output_tokens,
            request_timeout=settings.request_timeout_seconds,
        )
    raise ConfigurationError(f"Unsupported LLM_PROVIDER {settings.provider!r}")


def describe_model(settings: LlmSettings) -> dict[str, Any]:
    """What ran - stored with every result so it is clear which model produced it."""
    return {"provider": settings.provider, "model": settings.model, "effort": settings.effort}
