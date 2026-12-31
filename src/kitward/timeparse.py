"""Instants are stored as UTC ISO-8601 text with second precision.

Input may carry an offset; it is converted to UTC. Naive input is refused
rather than silently assumed to be local time, because a booking window that
shifts by a timezone is a double booking waiting to happen. A bare date is
accepted only where a date is asked for.
"""

from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from kitward.errors import ValidationError

UTC = timezone.utc

Instant = datetime | str

WEEKDAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
MAX_MONTHS = 600

_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def month_labels(
    start: datetime,
    end: datetime,
    *,
    include_end_month: bool,
    max_months: int | None = None,
) -> list[str]:
    """``YYYY-MM`` labels from ``start``'s month through the last included.

    The caller decides whether ``end``'s own month counts, because each
    report's window law differs at the boundary; the walk, the label
    spelling and the span cap are the same everywhere.
    """
    last = (end.year, end.month)
    if not include_end_month:
        last = (end.year - 1, 12) if end.month == 1 else (end.year, end.month - 1)
    labels: list[str] = []
    year, month = start.year, start.month
    while (year, month) <= last:
        labels.append(f"{year:04d}-{month:02d}")
        month += 1
        if month > 12:
            year, month = year + 1, 1
        if max_months is not None and len(labels) > max_months:
            raise ValidationError(f"window spans more than {max_months} months", code="bad_window")
    return labels


def _clean(text: str) -> str:
    """Stripped text, or blank for non-text; callers refuse blank their own way."""
    return text.strip() if isinstance(text, str) else ""


def _canonical(moment: datetime) -> datetime:
    """UTC at second precision; naive or offset-less input is refused.

    A tzinfo whose ``utcoffset()`` returns None is naive in effect, and
    ``astimezone`` would silently read it as local time, so it is refused
    with the same typed error as a plain naive datetime.
    """
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValidationError("cannot format a naive datetime", code="bad_time")
    return moment.astimezone(UTC).replace(microsecond=0)


def parse_instant(text: str, *, field: str = "time") -> datetime:
    """Parse an ISO-8601 instant with an explicit offset, returned in UTC."""
    candidate = _clean(text)
    if not candidate:
        raise ValidationError(f"{field} must be an ISO-8601 instant", code="bad_time")
    if candidate.endswith(("Z", "z")):
        candidate = candidate[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError as exc:
        raise ValidationError(
            f"{field} is not an ISO-8601 instant: {text!r}", code="bad_time"
        ) from exc
    if parsed.tzinfo is None:
        raise ValidationError(
            f"{field} needs an explicit offset, for example 2026-01-05T09:00:00Z", code="bad_time"
        )
    return _canonical(parsed)


_FRACTIONAL = re.compile(r"\.\d")
_FRACTIONAL_TIME = re.compile(r"[Tt ]\d{2}:\d{2}:\d{2}\.\d+")


def aware_instant(value: datetime | str, *, field: str, fractional: str) -> datetime:
    """One aware instant from ISO text or a datetime, per caller policy.

    ``fractional`` keeps each report's historical handling: ``refuse``
    and ``whole`` refuse fractional text and microseconds (their own
    wording), ``refuse_keep`` refuses but returns the datetime as
    given, ``whole_datetime`` refuses only a fractional datetime,
    ``truncate`` drops microseconds, and ``keep`` passes the datetime
    through untouched. Naive input is always refused by name.
    """
    if isinstance(value, str):
        if fractional in ("refuse", "refuse_keep", "refuse_short_offset"):
            if _FRACTIONAL.search(value):
                raise ValidationError(f"{field} must not carry fractional seconds", code="bad_time")
        elif fractional == "whole" and _FRACTIONAL_TIME.search(value):
            raise ValidationError(f"{field} must be a whole second", code="bad_time")
        return parse_instant(value, field=field)
    if isinstance(value, datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            example = (
                ""
                if fractional == "refuse_short_offset"
                else (", for example 2026-01-05T09:00:00Z")
            )
            raise ValidationError(f"{field} needs an explicit offset{example}", code="bad_time")
        if value.microsecond and fractional in ("refuse", "refuse_keep", "refuse_short_offset"):
            raise ValidationError(f"{field} must not carry fractional seconds", code="bad_time")
        if value.microsecond and fractional in ("whole", "whole_datetime"):
            raise ValidationError(f"{field} must be a whole second", code="bad_time")
        if fractional in ("refuse_keep", "keep"):
            return value
        return value.astimezone(UTC).replace(microsecond=0)
    raise ValidationError(f"{field} must be an ISO-8601 instant", code="bad_time")


def format_instant(moment: datetime) -> str:
    """Render an aware datetime as canonical UTC text ending in ``Z``."""
    return _canonical(moment).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_date(text: str, *, field: str = "date") -> date:
    cleaned = _clean(text)
    if not _DATE.match(cleaned):
        raise ValidationError(f"{field} must be a date like 2026-01-05", code="bad_date")
    try:
        return date.fromisoformat(cleaned)
    except ValueError as exc:
        raise ValidationError(f"{field} is not a real date: {text!r}", code="bad_date") from exc


def require_day(value: date | str, *, field: str = "date") -> date:
    """A calendar day, as a ``date`` or ``YYYY-MM-DD`` text; never a datetime."""
    if isinstance(value, str):
        return parse_date(value, field=field)
    if isinstance(value, datetime) or not isinstance(value, date):
        raise ValidationError(f"{field} must be a date like 2026-01-05", code="bad_date")
    return value


def zone_or_refuse(name: str, message: str, *, code: str = "bad_timezone") -> ZoneInfo:
    """An IANA zone by name, refused by name when unknown.

    ``message`` may name ``{name}``.
    """
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, KeyError) as exc:
        raise ValidationError(message.format(name=name), code=code) from exc


def require_window(start: datetime, end: datetime, *, field: str = "window") -> None:
    """A window must end strictly after it starts; zero-length is an error."""
    if end <= start:
        raise ValidationError(
            f"{field} must end after it starts ({format_instant(start)} to {format_instant(end)})",
            code="bad_window",
        )


def overlaps(a_start: datetime, a_end: datetime, b_start: datetime, b_end: datetime) -> bool:
    """Half-open overlap: back-to-back windows that only touch do not clash."""
    return a_start < b_end and b_start < a_end


def _whole_days(elapsed: timedelta, *, grace: timedelta) -> int:
    """Whole days in ``elapsed``; a remainder past ``grace`` starts another."""
    days, remainder = divmod(elapsed, timedelta(days=1))
    if remainder > grace:
        days += 1
    return days


def billable_days(start: datetime, end: datetime, *, grace: timedelta) -> int:
    """Whole rental days for a window, with a grace period on the last day.

    A window of exactly 24 hours bills one day. Returning within ``grace``
    after a whole number of days does not start another day; one second past
    the grace does.
    """
    if grace < timedelta(0):
        raise ValidationError("grace must not be negative", code="bad_window")
    require_window(start, end, field="rental window")
    return max(_whole_days(end - start, grace=grace), 1)


def late_days(due: datetime, returned: datetime, *, grace: timedelta) -> int:
    """Whole late days past the due instant and its grace; zero when on time."""
    if returned <= due + grace:
        return 0
    return _whole_days(returned - due - grace, grace=timedelta(0))


def day_window(day: date) -> tuple[str, str]:
    """Half-open UTC text bounds covering one calendar day."""
    start = datetime.combine(day, time.min, tzinfo=UTC)
    try:
        end = format_instant(start + timedelta(days=1))
    except OverflowError:
        # 9999-12-31 has no next day; a bound past its last second still
        # sorts after every stored instant that day.
        end = f"{day.isoformat()}T23:59:60Z"
    return format_instant(start), end
