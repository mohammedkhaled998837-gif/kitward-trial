"""Structured logging and error tracking for Kitward.

The configuration layer: the one place reading ``KITWARD_LOG_LEVEL`` /
``KITWARD_LOG_FORMAT``. Logging runs on structlog over the standard
library; records from :func:`log_event` and plain ``logging`` calls pass
the same processor chain and render as JSON lines or human text. Base
fields always win over event fields, so nothing can spoof level or origin.
Error tracking is opt-in via hooks and Sentry. The DSN is the only
secret Kitward reads; it is resolved through
:mod:`kitward.secrets`, so an operator can keep it in the operating
system keyring, a mounted secret-file directory, the owner-only file
named by ``KITWARD_SENTRY_DSN_FILE``, or plain
``KITWARD_SENTRY_DSN``. It is never logged or included in an error
payload, and with no DSN configured nothing leaves the machine.
Field sanitising and rendering live in
:mod:`kitward.observability_render`; error tracking lives in
:mod:`kitward.observability_errors`; health and metrics live in
:mod:`kitward.health_metrics` and are re-exported here.
"""

from __future__ import annotations

import logging
import os
import sys
from typing import Any, TextIO

import structlog

from kitward.errors import ValidationError
from kitward.health_metrics import health as health
from kitward.health_metrics import health_check as health_check
from kitward.health_metrics import metrics as metrics
from kitward.health_metrics import metrics_prometheus as metrics_prometheus
from kitward.observability_errors import SENTRY_DSN_ENV as SENTRY_DSN_ENV
from kitward.observability_errors import SENTRY_DSN_FILE_ENV as SENTRY_DSN_FILE_ENV
from kitward.observability_errors import ErrorHook as ErrorHook
from kitward.observability_errors import capture_error as capture_error
from kitward.observability_errors import clear_error_hooks as clear_error_hooks
from kitward.observability_errors import init_error_tracking as init_error_tracking
from kitward.observability_errors import register_error_hook as register_error_hook
from kitward.observability_render import ROOT_LOGGER as ROOT_LOGGER
from kitward.observability_render import UTC as UTC
from kitward.observability_render import EventDict as EventDict
from kitward.observability_render import render_text as _render_text
from kitward.observability_render import shared_processors as _shared_processors
from kitward.validation import require_text

__all__ = [
    "FORMAT_ENV",
    "LEVEL_ENV",
    "ROOT_LOGGER",
    "SENTRY_DSN_ENV",
    "SENTRY_DSN_FILE_ENV",
    "UTC",
    "ErrorHook",
    "EventDict",
    "capture_error",
    "clear_error_hooks",
    "configure_logging",
    "get_logger",
    "health",
    "health_check",
    "init_error_tracking",
    "log_event",
    "metrics",
    "metrics_prometheus",
    "register_error_hook",
]

LEVEL_ENV = "KITWARD_LOG_LEVEL"
FORMAT_ENV = "KITWARD_LOG_FORMAT"

_LEVELS = {
    name: getattr(logging, name) for name in ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
}
_FORMATS = {"text": "text", "plain": "text", "json": "json"}


def _resolve_choice(
    value: str | None,
    env: str,
    choices: dict[str, Any],
    default: Any,
    *,
    upper: bool,
    code: str,
    label: str,
) -> Any:
    if value is not None and not isinstance(value, str):
        raise ValidationError(f"{label} must be text", code=code)
    raw = value if value is not None else os.environ.get(env, "")
    if not raw.strip():
        return default
    key = raw.strip().upper() if upper else raw.strip().lower()
    if key not in choices:
        shown = raw.strip()
        if len(shown) > 40:
            shown = shown[:40] + "…"
        raise ValidationError(
            f"{label} must be one of {', '.join(choices)}, got {shown!r}", code=code
        )
    return choices[key]


def configure_logging(
    level: str | None = None, fmt: str | None = None, *, stream: TextIO | None = None
) -> logging.Logger:
    """Configure structured logging for the ``kitward`` tree; return its root.

    Level/format default to ``KITWARD_LOG_LEVEL`` / ``KITWARD_LOG_FORMAT``
    (INFO/text when unset). Output goes to stderr unless ``stream`` is
    given; reconfiguring replaces our previous handler, never stacks.
    """
    resolved_level = _resolve_choice(
        level, LEVEL_ENV, _LEVELS, logging.INFO, upper=True, code="bad_log_level", label="log level"
    )
    resolved_format = _resolve_choice(
        fmt, FORMAT_ENV, _FORMATS, "text", upper=False, code="bad_log_format", label="log format"
    )
    wrap = structlog.stdlib.ProcessorFormatter.wrap_for_formatter
    structlog.configure(
        processors=[*_shared_processors(), wrap],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=False,
    )
    renderer: Any = (
        structlog.processors.JSONRenderer(sort_keys=True, default=str)
        if resolved_format == "json"
        else _render_text
    )
    handler = logging.StreamHandler(stream if stream is not None else sys.stderr)
    handler.setLevel(resolved_level)
    handler.setFormatter(
        structlog.stdlib.ProcessorFormatter(
            processors=[
                structlog.stdlib.ProcessorFormatter.remove_processors_meta,
                renderer,
            ],
            foreign_pre_chain=_shared_processors(),
        )
    )
    handler.kitward_handler = True  # type: ignore[attr-defined]

    logger = logging.getLogger(ROOT_LOGGER)
    for existing in list(logger.handlers):
        if getattr(existing, "kitward_handler", False):
            logger.removeHandler(existing)
            existing.close()
    logger.addHandler(handler)
    logger.setLevel(resolved_level)
    # Records are handled here; propagating to the root logger as well would
    # print every line twice under a default logging setup.
    logger.propagate = False
    return logger


def get_logger(name: str) -> logging.Logger:
    """Logger under the ``kitward`` tree; bare names are prefixed."""
    cleaned = require_text(name, field="logger name", max_length=120)
    if cleaned == ROOT_LOGGER or cleaned.startswith(f"{ROOT_LOGGER}."):
        return logging.getLogger(cleaned)
    return logging.getLogger(f"{ROOT_LOGGER}.{cleaned}")


def log_event(logger: logging.Logger, event: str, /, **fields: Any) -> None:
    """Log a named event at INFO with structured fields attached.

    The event name is the message; a field named ``event`` is dropped.
    """
    cleaned = require_text(event, field="event", max_length=120)
    fields.pop("event", None)
    structlog.get_logger(logger.name).info(cleaned, **fields)
