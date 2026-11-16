"""Worker interceptors.

`ErrorClassificationInterceptor` makes our error taxonomy (app/core/errors.py) control
Temporal retries: any `PermanentBusinessError` (including subclasses) or `ConfigurationError`
raised by an activity
becomes a non-retryable failure, so Temporal stops immediately instead of retrying something
that can never succeed. Everything else follows the activity's retry policy.
"""

from __future__ import annotations

from typing import Any

from temporalio.exceptions import ApplicationError
from temporalio.worker import ActivityInboundInterceptor, ExecuteActivityInput, Interceptor

from app.core.errors import ConfigurationError, PermanentBusinessError


class _ClassifyActivityErrors(ActivityInboundInterceptor):
    async def execute_activity(self, input: ExecuteActivityInput) -> Any:
        try:
            return await super().execute_activity(input)
        except (PermanentBusinessError, ConfigurationError) as exc:
            raise ApplicationError(str(exc), type=type(exc).__name__, non_retryable=True) from None


class ErrorClassificationInterceptor(Interceptor):
    def intercept_activity(self, next: ActivityInboundInterceptor) -> ActivityInboundInterceptor:
        return _ClassifyActivityErrors(next)
