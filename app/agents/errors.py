"""Classifying agent/provider failures into stable, PII-free error codes.

Works for errors raised in-process (PydanticAI exceptions) and for the same errors after they
crossed a Temporal activity boundary (an `ActivityError` whose cause is an `ApplicationError`
carrying the original exception class name in `.type`).
"""

from __future__ import annotations

from pydantic_ai.exceptions import (
    ContentFilterError,
    ModelAPIError,
    ModelHTTPError,
    UnexpectedModelBehavior,
)
from temporalio.exceptions import ActivityError, ApplicationError

# Exception class names as they appear in ApplicationError.type after crossing an activity.
_BY_TYPE_NAME = {
    "ContentFilterError": ("model_refusal", False),
    "UnexpectedModelBehavior": ("invalid_output", False),
    "ModelRequestRejectedError": ("provider_rejected", False),
    "ModelHTTPError": ("provider_http_error", True),
    "ModelAPIError": ("provider_unavailable", True),
}


def agent_error_code(exc: BaseException) -> tuple[str, bool]:
    """(error_code, transient). Transient = the same request may succeed later."""
    if isinstance(exc, ActivityError) and isinstance(exc.cause, ApplicationError):
        return _BY_TYPE_NAME.get(exc.cause.type or "", ("activity_failed", False))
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
