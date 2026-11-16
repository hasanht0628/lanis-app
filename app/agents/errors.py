"""Classifying agent/provider failures into stable, PII-free error codes."""

from __future__ import annotations

from pydantic_ai.exceptions import (
    ContentFilterError,
    ModelAPIError,
    ModelHTTPError,
    UnexpectedModelBehavior,
)


def agent_error_code(exc: BaseException) -> tuple[str, bool]:
    """(error_code, transient). Transient = the same request may succeed later."""
    if isinstance(exc, ContentFilterError):
        return "model_refusal", False
    if isinstance(exc, UnexpectedModelBehavior):
        return "invalid_output", False
    if isinstance(exc, ModelHTTPError):
        transient = exc.status_code == 429 or exc.status_code >= 500
        return f"provider_http_{exc.status_code}", transient
    if isinstance(exc, ModelAPIError | TimeoutError):
        return "provider_unavailable", True
    return "internal_error", False
