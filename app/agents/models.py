"""Builds the LLM for agents from LlmSettings - the ONLY module that knows about providers.

Switching provider or model is a configuration change (LLM_PROVIDER / LLM_MODEL / LLM_EFFORT).
To add a provider (e.g. Amazon Bedrock once AWS access exists): extend LlmSettings.provider and add
a branch to `build_model` and `build_model_settings`; agents and services stay unchanged.

Durable runs (Temporal): every agent is constructed with the model ID `LANIS_MODEL_ID`. PydanticAI
sends that string across the workflow/activity boundary and `resolve_model` (a `ResolveModelId`
capability) turns it into the configured model on the worker. Per the PydanticAI docs the resolver
must be deterministic and do no I/O, so the model is built once per process (`warm_up`) and cached.
Temporal is the single retry owner for durable model calls: the SDK's own retries are disabled.
"""

from __future__ import annotations

from typing import Any

from anthropic import AsyncAnthropic
from pydantic_ai.models import Model, ModelResolutionContext
from pydantic_ai.models.anthropic import AnthropicModel, AnthropicModelSettings
from pydantic_ai.providers.anthropic import AnthropicProvider
from pydantic_ai.settings import ModelSettings

from app.core.config import LlmSettings, get_settings
from app.core.errors import ConfigurationError

LANIS_MODEL_ID = "lanis:llm"

_durable_model: Model | None = None
# Test hook: agent name -> model (e.g. a PydanticAI FunctionModel). Process-global on purpose:
# workflows import agent modules "passed through" the sandbox, so they see the same objects.
_overrides: dict[str, Model] = {}


def build_model(settings: LlmSettings, *, sdk_retries: bool = True) -> Model:
    if settings.provider == "anthropic":
        if settings.anthropic_api_key is None:
            raise ConfigurationError("ANTHROPIC_API_KEY is not set - add it to .env")
        key = settings.anthropic_api_key.get_secret_value()
        provider = (
            AnthropicProvider(api_key=key)
            if sdk_retries
            else AnthropicProvider(anthropic_client=AsyncAnthropic(api_key=key, max_retries=0))
        )
        return AnthropicModel(settings.model, provider=provider)
    raise ConfigurationError(f"Unsupported LLM_PROVIDER {settings.provider!r}")


def build_model_settings(settings: LlmSettings, *, durable: bool = False) -> ModelSettings:
    if settings.provider == "anthropic":
        model_settings = AnthropicModelSettings(
            anthropic_effort=settings.effort,
            max_tokens=settings.max_output_tokens,
            request_timeout=settings.request_timeout_seconds,
        )
        if durable:
            model_settings["max_retries"] = 0  # Temporal retries the model activity instead
        return model_settings
    raise ConfigurationError(f"Unsupported LLM_PROVIDER {settings.provider!r}")


def describe_model(settings: LlmSettings) -> dict[str, Any]:
    """What ran - stored with every result so it is clear which model produced it."""
    return {"provider": settings.provider, "model": settings.model, "effort": settings.effort}


# ---------------------------------------------------------------- durable (Temporal) resolution


def warm_up(settings: LlmSettings | None = None) -> Model:
    """Build the durable model once, at worker start (so resolution itself does no I/O)."""
    global _durable_model
    if _durable_model is None:
        _durable_model = build_model(settings or get_settings().llm, sdk_retries=False)
    return _durable_model


def resolve_model(ctx: ModelResolutionContext[Any], model_id: str) -> Model | None:
    """ResolveModelId resolver: LANIS_MODEL_ID -> the configured (or test override) model."""
    if model_id != LANIS_MODEL_ID:
        return None
    override = _overrides.get(ctx.agent.name or "")
    return override if override is not None else warm_up()


def set_model_override(agent_name: str, model: Model | None) -> None:
    """Tests only: make `agent_name` use `model` (None removes the override)."""
    if model is None:
        _overrides.pop(agent_name, None)
    else:
        _overrides[agent_name] = model
