"""Maps application errors to consistent JSON responses.

Shape: {"error": {"code": "...", "message": "...", "request_id": "..."}}
Unexpected errors never leak internals - details go to the (redacted) log only.
"""

from __future__ import annotations

import structlog
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.auth.tokens import AuthenticationError
from app.core.errors import (
    ConflictError,
    NotFoundError,
    PermanentBusinessError,
    PermissionDeniedError,
    TransientError,
)

log = structlog.get_logger(__name__)


def _error_response(status_code: int, code: str, message: str) -> JSONResponse:
    request_id = structlog.contextvars.get_contextvars().get("request_id")
    return JSONResponse(
        status_code=status_code,
        content={"error": {"code": code, "message": message, "request_id": request_id}},
    )


async def _unauthenticated(_request: Request, exc: Exception) -> JSONResponse:
    response = _error_response(401, "unauthenticated", str(exc))
    response.headers["WWW-Authenticate"] = "Bearer"
    return response


async def _not_found(_request: Request, exc: Exception) -> JSONResponse:
    return _error_response(404, "not_found", str(exc))


async def _conflict(_request: Request, exc: Exception) -> JSONResponse:
    return _error_response(409, "conflict", str(exc))


async def _permission_denied(_request: Request, exc: Exception) -> JSONResponse:
    return _error_response(403, "forbidden", str(exc))


async def _business_error(_request: Request, exc: Exception) -> JSONResponse:
    return _error_response(422, "business_rule_violation", str(exc))


async def _transient_error(_request: Request, exc: Exception) -> JSONResponse:
    log.warning("http.transient_error", error=type(exc).__name__, detail=str(exc))
    return _error_response(503, "temporarily_unavailable", str(exc))


async def _unexpected_error(_request: Request, exc: Exception) -> JSONResponse:
    log.error("http.unhandled_error", exc_info=exc)
    return _error_response(500, "internal_error", "An unexpected error occurred.")


def register_error_handlers(app: FastAPI) -> None:
    # Starlette picks the most specific handler by the exception's MRO, not registration order.
    app.add_exception_handler(AuthenticationError, _unauthenticated)
    app.add_exception_handler(NotFoundError, _not_found)
    app.add_exception_handler(PermissionDeniedError, _permission_denied)
    app.add_exception_handler(ConflictError, _conflict)
    app.add_exception_handler(PermanentBusinessError, _business_error)
    app.add_exception_handler(TransientError, _transient_error)
    app.add_exception_handler(Exception, _unexpected_error)
