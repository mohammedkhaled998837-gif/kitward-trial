"""Validation and exact arithmetic for the capacity plan.

Whole-second instants, bounded whole numbers, half-up presentation,
interval merging/overlap and peak concurrency for
``capacity_planning``; the report module keeps loading and assembly.
"""

from __future__ import annotations

from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward.asset_report_support import RENTABLE as RENTABLE
from kitward.asset_report_support import WEEK as WEEK
from kitward.asset_report_support import selected_rows as selected  # noqa: F401  (re-exported)
from kitward.errors import ValidationError
from kitward.scoped_trend_support import UTC as UTC
from kitward.scoped_trend_support import merged_intervals as merged  # noqa: F401
from kitward.timeparse import parse_instant
from kitward.trend_support import Instant as Instant
from kitward.trend_support import ceil_fraction as ceiling  # noqa: F401  (re-exported)
from kitward.trend_support import peak_concurrent as peak  # noqa: F401  (re-exported)
from kitward.trend_support import rounded as rounded
from kitward.validation import bounded_check

WEEK_SECONDS = 7 * 86_400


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


checked = bounded_check("{field} must be a whole number from {low} to {high}")


def percent(part: Fraction, whole: Fraction) -> float | None:
    return None if whole <= 0 else rounded(part * 100 / whole)


def overlap(start: datetime, end: datetime, low: datetime, high: datetime) -> int:
    return max(0, int((min(end, high) - max(start, low)).total_seconds()))


def orders(horizon: int) -> dict[str, Any]:
    return dict(by_week=[0] * horizon, overdue=0, undated=0, after_horizon=0, cost_cents=0)


def capital(units: int, average: Fraction) -> int:
    value = units * average
    return (2 * value.numerator + value.denominator) // (2 * value.denominator)
