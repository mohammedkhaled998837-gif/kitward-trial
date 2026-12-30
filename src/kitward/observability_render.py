"""Log field sanitising and rendering for Kitward.

The processor layer under :mod:`kitward.observability`: base fields
are stamped last so event fields cannot spoof level or origin, every
field is made renderable before a formatter sees it (absurd integers,
non-finite floats, circular containers and unprintable objects become
placeholders rather than losing the whole line), and the human text
renderer escapes line breaks so a value cannot forge a second log
line.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

import structlog

UTC = timezone.utc

ROOT_LOGGER = "kitward"
BASE_FIELDS = frozenset({"timestamp", "level", "logger", "message", "event"})

EventDict = dict[str, Any]


def normalise_base_fields(
    logger: logging.Logger | None, method_name: str, event_dict: EventDict
) -> EventDict:
    """Stamp the base fields last, so event fields cannot spoof them."""
    event = str(event_dict.get("event", ""))
    event_dict["timestamp"] = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    event_dict["level"] = str(event_dict.get("level", method_name)).upper()
    record = event_dict.get("_record")
    if logger is not None:
        event_dict["logger"] = logger.name
    elif isinstance(record, logging.LogRecord):
        event_dict["logger"] = record.name
    else:
        event_dict["logger"] = str(event_dict.get("logger", ROOT_LOGGER))
    event_dict["message"] = event
    event_dict["event"] = event
    return event_dict


def one_line(text: str) -> str:
    """Escape line breaks so a value cannot forge a second log line."""
    return text.replace("\\", "\\\\").replace("\r", "\\r").replace("\n", "\\n")


def clean_text(text: str) -> str:
    """Replace lone surrogates, which no UTF-8 stream can encode."""
    return text.encode("utf-8", "replace").decode("utf-8")


def safe_key(key: Any) -> str:
    if isinstance(key, str):
        return clean_text(key)
    if isinstance(key, int) and not isinstance(key, bool) and key.bit_length() > 4096:
        return "<integer too large to log>"
    try:
        return clean_text(str(key))
    except Exception:
        return f"<unprintable {type(key).__name__} key>"


def safe_value(value: Any, seen: frozenset[int], depth: int) -> Any:
    """A renderable copy of a field value.

    Absurd integers, non-finite floats, circular containers and objects
    whose ``__str__`` raises must not lose the whole log line to a
    logging error (or emit non-standard JSON); they become placeholders.
    """
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, str):
        return clean_text(value)
    if isinstance(value, int):
        return value if value.bit_length() <= 4096 else "<integer too large to log>"
    if isinstance(value, float):
        return value if math.isfinite(value) else repr(value)
    if depth > 20:
        return "<too deeply nested to log>"
    if isinstance(value, Mapping):
        if id(value) in seen:
            return "<circular reference>"
        inner = seen | {id(value)}
        return {safe_key(key): safe_value(item, inner, depth + 1) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        if id(value) in seen:
            return "<circular reference>"
        inner = seen | {id(value)}
        items = [safe_value(item, inner, depth + 1) for item in value]
        if isinstance(value, (set, frozenset)):
            items.sort(key=repr)
        return items
    try:
        return clean_text(str(value))
    except Exception:
        return f"<unprintable {type(value).__name__}>"


def sanitise_fields(
    logger: logging.Logger | None, method_name: str, event_dict: EventDict
) -> EventDict:
    """Make every field renderable before the formatter sees it."""
    return {
        safe_key(key): (
            value
            if key in {"_record", "_from_structlog"}
            or (key == "exception" and isinstance(value, str))
            else safe_value(value, frozenset(), 0)
        )
        for key, value in event_dict.items()
    }


def render_text(logger: logging.Logger | None, method_name: str, event_dict: EventDict) -> str:
    """Human line, with event fields appended as ``key=value`` pairs."""
    timestamp = str(event_dict.get("timestamp", ""))[:19] + "Z"
    line = (
        f"{timestamp} {one_line(str(event_dict['level']))} "
        f"{one_line(str(event_dict['logger']))} {one_line(str(event_dict['message']))}"
    )
    fields = {key: value for key, value in event_dict.items() if key not in BASE_FIELDS}
    exception = fields.pop("exception", None)
    if fields:
        rendered = " ".join(f"{one_line(key)}={fields[key]!r}" for key in sorted(fields))
        line = f"{line} {rendered}"
    if exception:
        line = f"{line}\n{exception}"
    return line


def shared_processors() -> list[Any]:
    return [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_logger_name,
        structlog.stdlib.add_log_level,
        structlog.processors.format_exc_info,
        normalise_base_fields,
        sanitise_fields,
    ]
