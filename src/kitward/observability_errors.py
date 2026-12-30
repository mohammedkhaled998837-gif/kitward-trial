"""Error tracking for Kitward: hooks, Sentry and capture payloads.

The tracking layer under :mod:`kitward.observability`, which
re-exports these names. Error tracking is opt-in via hooks and
Sentry. The DSN is the only secret Kitward reads; it is resolved
through :mod:`kitward.secrets`, so an operator can keep it in the
operating system keyring, a mounted secret-file directory, the
owner-only file named by ``KITWARD_SENTRY_DSN_FILE``, or plain
``KITWARD_SENTRY_DSN``. It is never logged or included in an error
payload, and with no DSN configured nothing leaves the machine.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from typing import Any

import structlog

from kitward.errors import KitwardError, ValidationError
from kitward.observability_render import EventDict
from kitward.secrets import get_secret

__all__ = [
    "SENTRY_DSN_ENV",
    "SENTRY_DSN_FILE_ENV",
    "ErrorHook",
    "capture_error",
    "clear_error_hooks",
    "init_error_tracking",
    "register_error_hook",
]

SENTRY_DSN_ENV = "KITWARD_SENTRY_DSN"
SENTRY_DSN_FILE_ENV = "KITWARD_SENTRY_DSN_FILE"
# A DSN is a short URL; anything longer is not one, whatever backend
# produced it. This keeps the bound the mounted-file reader enforced
# before resolution moved to kitward.secrets.
_MAX_DSN_LENGTH = 4096

ErrorHook = Callable[[EventDict], None]

_error_hooks: list[ErrorHook] = []
_sentry_enabled = False


def register_error_hook(hook: ErrorHook) -> ErrorHook:
    """Register a callable offered every captured error payload.

    Hooks run in order; a raising hook is logged and skipped so a broken
    tracker cannot mask the original error. Returns the hook (decorator).
    """
    if not callable(hook):
        raise ValidationError("error hook must be callable", code="bad_error_hook")
    _error_hooks.append(hook)
    return hook


def clear_error_hooks() -> None:
    """Drop every registered error hook (mainly for tests and shutdown)."""
    _error_hooks.clear()


def _resolve_dsn(dsn: str | None) -> str:
    """The configured DSN: argument, else the secret-backend chain.

    An explicit argument wins and no backend is consulted, so a blank
    argument still disables tracking outright. Otherwise the DSN is
    resolved by :func:`kitward.secrets.get_secret` through the
    configured backends (keyring, mounted secret-file directory, then
    the environment, where ``KITWARD_SENTRY_DSN_FILE`` and
    ``KITWARD_SENTRY_DSN`` remain mutually exclusive). A configured
    but unusable backend raises its typed error rather than falling
    back. Whatever a backend returns must still be one short DSN:
    a mounted file holding two values or prose was refused before
    this wiring and stays refused, without echoing the secret.
    """
    if dsn is not None:
        if not isinstance(dsn, str):
            raise ValidationError(f"{SENTRY_DSN_ENV} must be text", code="bad_error_tracking")
        return dsn.strip()
    secret = get_secret(SENTRY_DSN_ENV)
    if secret is None:
        return ""
    chosen = secret.reveal()
    if len(chosen) > _MAX_DSN_LENGTH or any(character.isspace() for character in chosen):
        raise ValidationError(
            "the configured Sentry DSN is not a single DSN",
            code="bad_error_tracking",
        )
    return chosen


def init_error_tracking(dsn: str | None = None) -> bool:
    """Initialise Sentry error tracking when a DSN is configured.

    DSN from the argument or, through :mod:`kitward.secrets`, the
    configured secret backends (keyring, mounted secret-file
    directory, ``KITWARD_SENTRY_DSN_FILE``, ``KITWARD_SENTRY_DSN``);
    with none this is a no-op returning ``False`` and ``sentry-sdk``
    is never imported. With one, the SDK is lazily imported and
    initialised with tracing and PII collection off. A DSN without
    the SDK installed is an error. The DSN is resolved on each call,
    so a rotated secret takes effect when the process next
    initialises.
    """
    global _sentry_enabled
    try:
        chosen = _resolve_dsn(dsn)
    except ValidationError:
        _sentry_enabled = False
        raise
    if not chosen:
        _sentry_enabled = False
        return False
    try:
        import sentry_sdk
    except ImportError as exc:
        _sentry_enabled = False
        raise ValidationError(
            "a Sentry DSN is configured but sentry-sdk is not installed",
            code="bad_error_tracking",
        ) from exc
    # sentry-sdk 3: tracing off is traces_sample_rate=None, and PII
    # collection is restricted via data_collection (send_default_pii
    # was removed). An invalid DSN is a typed error, and the SDK's
    # complaint is never echoed: it can contain the DSN secret.
    options: dict[str, Any] = {
        "traces_sample_rate": None,
        "data_collection": {"user_info": False, "http_bodies": []},
    }
    try:
        sentry_sdk.init(dsn=chosen, **options)
    except Exception as exc:
        _sentry_enabled = False
        raise ValidationError(
            "the configured Sentry DSN could not initialise error tracking",
            code="bad_error_tracking",
        ) from exc
    _sentry_enabled = True
    return True


def capture_error(
    error: BaseException,
    context: Mapping[str, Any] | None = None,
    *,
    logger: logging.Logger | None = None,
    quiet: bool = False,
) -> EventDict:
    """Record an error for tracking: structured log plus registered hooks.

    Payload carries stable ``error_code``/``exit_status`` for typed errors,
    merged over ``context`` (context never overrides the error's fields);
    it is logged at ERROR with traceback, offered to hooks, forwarded to
    Sentry when enabled, and returned. Nothing leaves the process unless
    Sentry or a hook sends it.
    """
    if not isinstance(error, BaseException):
        raise ValidationError("error must be an exception", code="bad_error")
    if context is not None and not isinstance(context, Mapping):
        raise ValidationError("error context must be a mapping", code="bad_context")
    if context is not None and not all(isinstance(key, str) for key in context):
        raise ValidationError("error context keys must be text", code="bad_context")
    payload: EventDict = dict(context or {})
    # Context is caller decoration; it must not spoof the error's own
    # fields or the log line's base fields, and an exc_info entry would
    # collide with the real traceback passed below.
    for reserved in ("exit_status", "exc_info", "level", "timestamp", "logger", "exception"):
        payload.pop(reserved, None)
    if isinstance(error, KitwardError):
        message = error.message
    else:
        try:
            message = str(error)
        except Exception:  # an absurd argument must not mask the error
            message = f"<unprintable {type(error).__name__}>"
    payload.update(
        event="error_captured",
        error_type=type(error).__name__,
        error_code=error.code if isinstance(error, KitwardError) else "unexpected",
        message=message,
    )
    if isinstance(error, KitwardError):
        payload["exit_status"] = error.exit_status
    if not quiet:
        target = logger if logger is not None else logging.getLogger("kitward.observability")
        fields = {key: value for key, value in payload.items() if key != "event"}
        structlog.get_logger(target.name).error(
            "error_captured",
            **fields,
            exc_info=(type(error), error, error.__traceback__),
        )
    for hook in list(_error_hooks):
        try:
            hook(dict(payload))
        except Exception:  # a broken tracker must not mask the real error
            if not quiet:
                structlog.get_logger("kitward.observability").warning(
                    "error_hook_failed", hook=repr(hook), exc_info=True
                )
    if _sentry_enabled:
        try:
            import sentry_sdk

            with sentry_sdk.new_scope() as scope:
                for key, value in payload.items():
                    scope.set_extra(key, value)
                sentry_sdk.capture_exception(error)
        except Exception:  # tracking must never mask the real error
            if not quiet:
                structlog.get_logger("kitward.observability").warning(
                    "error_tracking_failed", exc_info=True
                )
    return payload
