"""Validation and exact arithmetic for the capacity plan.

Whole-second instants, bounded whole numbers, half-up presentation,
interval merging/overlap and peak concurrency for
``capacity_planning``; the report module keeps loading and assembly.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from fractions import Fraction
from typing import Any

from kitward.errors import NotFoundError, ValidationError
from kitward.scoped_trend_support import merged_intervals as merged  # noqa: F401
from kitward.timeparse import parse_instant
from kitward.trend_support import rounded as rounded
from kitward.validation import require_code

Instant = datetime | str
UTC = timezone.utc
WEEK = timedelta(days=7)
WEEK_SECONDS = 7 * 86_400
RENTABLE = ("available", "maintenance")


def moment(value: Instant, *, field: str) -> datetime:
    if isinstance(value, str):
        time_part = value.strip().partition("T")[2] or value.strip().partition(" ")[2]
        if "." in time_part or "," in time_part:
            raise ValidationError(f"{field} must be a whole-second instant", code="bad_time")
        return parse_instant(value, field=field)
    if isinstance(value, datetime):
        if value.tzinfo is None or value.tzinfo.utcoffset(value) is None:
            raise ValidationError(f"{field} needs an explicit offset", code="bad_time")
        if value.microsecond:
            raise ValidationError(f"{field} must be a whole-second instant", code="bad_time")
        return value.astimezone(UTC)
    raise ValidationError(f"{field} must be an ISO-8601 instant", code="bad_time")


def checked(value: int, *, field: str, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValidationError(
            f"{field} must be a whole number from {low} to {high}", code="bad_int"
        )
    return value


def percent(part: Fraction, whole: Fraction) -> float | None:
    return None if whole <= 0 else rounded(part * 100 / whole)


def ceiling(value: Fraction) -> int:
    return -(-value.numerator // value.denominator)


def overlap(start: datetime, end: datetime, low: datetime, high: datetime) -> int:
    return max(0, int((min(end, high) - max(start, low)).total_seconds()))


def peak(intervals: list[tuple[datetime, datetime]]) -> int:
    events = sorted(
        [(s, 1) for s, _ in intervals] + [(e, -1) for _, e in intervals],
        key=lambda event: (event[0], event[1]),
    )
    running = highest = 0
    for _, delta in events:
        running += delta
        highest = max(highest, running)
    return highest


def selected(rows: list[dict[str, Any]], code: str | None, label: str) -> list[dict[str, Any]]:
    if code is None:
        return rows
    wanted = require_code(code, field=f"{label}_code")
    chosen = [row for row in rows if row["code"] == wanted]
    if not chosen:
        raise NotFoundError(f"no {label} with code {wanted!r}", code=f"{label}_not_found")
    return chosen


def orders(horizon: int) -> dict[str, Any]:
    return dict(by_week=[0] * horizon, overdue=0, undated=0, after_horizon=0, cost_cents=0)


def capital(units: int, average: Fraction) -> int:
    value = units * average
    return (2 * value.numerator + value.denominator) // (2 * value.denominator)
