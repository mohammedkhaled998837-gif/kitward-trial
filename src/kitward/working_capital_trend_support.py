"""Support layer for the working capital trend report.

Boundary checks, exact half-up presentation, calendar period
framing, and the slope/streak readings the report assembly in
:mod:`kitward.working_capital_trend` builds on.
"""

from __future__ import annotations

import calendar
from datetime import datetime, timedelta, timezone
from fractions import Fraction

from kitward import markers
from kitward.errors import ValidationError
from kitward.trend_support import two_decimals as two_decimals

Instant = datetime | str

UTC = timezone.utc
SECOND = timedelta(seconds=1)


def moment(value: Instant | None) -> datetime:
    if isinstance(value, str) and "." in value:
        raise ValidationError("as_of must not carry fractional seconds", code="bad_time")
    if isinstance(value, datetime) and value.tzinfo is not None and value.utcoffset() is None:
        # A tzinfo whose offset is None is naive in effect; without
        # this guard it would be read as local time downstream.
        raise ValidationError("as_of must carry a UTC offset", code="bad_time")
    return markers.stored_moment(value, field="as_of")


def change_percent(change: int, base: int) -> float | None:
    if base == 0:
        return None
    return two_decimals(Fraction(change * 100, abs(base)))


def periods(as_of: datetime, months: int) -> list[tuple[datetime, datetime, bool]]:
    """``(start, closing, complete)`` for the last ``months`` months.

    The final period is the month containing ``as_of`` and closes
    at ``as_of`` itself unless that is the month-end instant.
    """
    year, month = as_of.year, as_of.month
    starts: list[tuple[int, int]] = []
    for _ in range(months):
        starts.append((year, month))
        month -= 1
        if month == 0:
            month = 12
            year -= 1
    result: list[tuple[datetime, datetime, bool]] = []
    for period_year, period_month in reversed(starts):
        start = datetime(period_year, period_month, 1, tzinfo=UTC)
        last_day = calendar.monthrange(period_year, period_month)[1]
        month_end = datetime(period_year, period_month, last_day, 23, 59, 59, tzinfo=UTC)
        closing = min(month_end, as_of)
        result.append((start, closing, closing == month_end))
    return result


def slope(values: list[int]) -> Fraction | None:
    """Least-squares slope per step, exact; ``None`` under two points."""
    count = len(values)
    if count < 2:
        return None
    mean_x = Fraction(count - 1, 2)
    mean_y = Fraction(sum(values), count)
    numerator = sum(
        ((Fraction(index) - mean_x) * (value - mean_y) for index, value in enumerate(values)),
        Fraction(0),
    )
    denominator = sum(((Fraction(index) - mean_x) ** 2 for index in range(count)), Fraction(0))
    return numerator / denominator


def streaks(changes: list[int]) -> tuple[int, int]:
    """Longest run of positive and of negative monthly changes."""
    best_positive = best_negative = run_positive = run_negative = 0
    for change in changes:
        run_positive = run_positive + 1 if change > 0 else 0
        run_negative = run_negative + 1 if change < 0 else 0
        best_positive = max(best_positive, run_positive)
        best_negative = max(best_negative, run_negative)
    return best_positive, best_negative
