"""Structured logging for the API, the worker and scripts.

Everything - our own structlog loggers AND third-party stdlib loggers (uvicorn, temporalio,
sqlalchemy) - goes through one formatter, so redaction is applied to all of it.

Usage:
    log = structlog.get_logger(__name__)
    log.info("case.assessed", case_id=str(case_id))   # event name + IDs, never PII

Later (Langfuse phase), trace/span IDs get added here so logs and traces correlate.
"""

from __future__ import annotations

import logging
import sys

import structlog

from app.core.config import LoggingSettings
from app.observability.redaction import redact_event_dict

_NOISY_LOGGERS = {
    # We log every request ourselves (with request_id) in app/api/middleware.py.
    "uvicorn.access": logging.WARNING,
    # Engine logs can contain SQL; parameters are hidden at the engine level too.
    "sqlalchemy.engine": logging.WARNING,
    "asyncio": logging.WARNING,
}


def configure_logging(settings: LoggingSettings) -> None:
    shared_processors: list[structlog.typing.Processor] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_logger_name,
        structlog.stdlib.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
    ]

    renderer: structlog.typing.Processor
    if settings.format == "json":
        renderer = structlog.processors.JSONRenderer()
    else:
        renderer = structlog.dev.ConsoleRenderer(colors=sys.stdout.isatty())

    structlog.configure(
        processors=[
            *shared_processors,
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )

    formatter = structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=[*shared_processors, structlog.stdlib.ExtraAdder()],
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            structlog.processors.format_exc_info,  # tracebacks become strings...
            redact_event_dict,  # ...so they get redacted too
            renderer,
        ],
    )

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(formatter)

    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(settings.level)

    # Uvicorn installs its own handlers; route its loggers through ours instead.
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        uv_logger = logging.getLogger(name)
        uv_logger.handlers.clear()
        uv_logger.propagate = True

    for name, level in _NOISY_LOGGERS.items():
        logging.getLogger(name).setLevel(level)
