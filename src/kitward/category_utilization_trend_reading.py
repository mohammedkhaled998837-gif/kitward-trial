"""Reading a category utilisation series: intervals, months, slope.

Booked, maintenance and transfer intervals merge, clip to each
calendar month and subtract in priority order so a category-month's
exposure splits exactly. Percentages are exact fractions rounded
half-up only for reporting; the slope and band read the exact
values. The report module stays loading and assembly only.
"""

from __future__ import annotations

from datetime import datetime
from fractions import Fraction

from kitward import markers
from kitward.errors import ValidationError
from kitward.scoped_trend_support import cohort_blank_fn
from kitward.scoped_trend_support import merged_intervals as merged
from kitward.trend_support import checked_limit as checked_limit
from kitward.trend_support import rounded as rounded

Instant = datetime | str
Interval = tuple[datetime, datetime]
BANDS = ("high", "healthy", "moderate", "low", "idle", "unrated")
DIRECTIONS = ("improving", "stable", "declining", "insufficient_data")
SPLIT_KEYS = ("exposure", "booked", "maintenance", "transfer", "idle")


def moment(value: Instant, *, field: str) -> datetime:
    if isinstance(value, str) and "." in value:
        raise ValidationError(f"{field} must not carry fractional seconds", code="bad_time")
    if isinstance(value, datetime) and value.utcoffset() is None:
        raise ValidationError(f"{field} must carry an explicit offset", code="bad_time")
    return markers.stored_moment(value, field=field)


def percent(part: int, whole: int) -> Fraction | None:
    return None if whole <= 0 else Fraction(part * 100, whole)


def shown(value: Fraction | None) -> float | None:
    return rounded(value) if value is not None else None


def clipped(intervals: list[Interval], start: datetime, end: datetime) -> list[Interval]:
    return merged(
        [(max(s, start), min(e, end)) for s, e in intervals if min(e, end) > max(s, start)]
    )


def seconds(intervals: list[Interval]) -> int:
    return sum(int((end - start).total_seconds()) for start, end in intervals)


def subtract(intervals: list[Interval], blockers: list[Interval]) -> list[Interval]:
    """The parts of ``intervals`` not covered by merged ``blockers``."""
    pieces: list[Interval] = []
    for start, end in intervals:
        cursor = start
        for block_start, block_end in blockers:
            if block_end <= cursor:
                continue
            if block_start >= end:
                break
            if block_start > cursor:
                pieces.append((cursor, min(block_start, end)))
            cursor = max(cursor, block_end)
            if cursor >= end:
                break
        if cursor < end:
            pieces.append((cursor, end))
    return pieces


def months(start: datetime, end: datetime) -> list[tuple[str, datetime, datetime, bool]]:
    """Calendar months touched by the window, clipped, oldest first."""
    rows = []
    cursor = start.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    while cursor < end:
        following = (
            cursor.replace(year=cursor.year + 1, month=1)
            if cursor.month == 12
            else cursor.replace(month=cursor.month + 1)
        )
        segment = (max(start, cursor), min(end, following))
        rows.append(
            (f"{cursor.year:04d}-{cursor.month:02d}", *segment, segment == (cursor, following))
        )
        cursor = following
    return rows


def slope(series: list[tuple[int, Fraction]]) -> Fraction | None:
    """Least-squares slope against month index; None under two points."""
    if len(series) < 2:
        return None
    mean_x = Fraction(sum(index for index, _ in series), len(series))
    mean_y = sum((value for _, value in series), Fraction(0)) / len(series)
    numerator = sum(((Fraction(i) - mean_x) * (v - mean_y) for i, v in series), Fraction(0))
    denominator = sum(((Fraction(i) - mean_x) ** 2 for i, _ in series), Fraction(0))
    return numerator / denominator


def band(percent_value: Fraction | None, booked: int) -> str:
    if percent_value is None:
        return "unrated"
    if booked == 0:
        return "idle"
    for floor, name in ((70, "high"), (50, "healthy"), (30, "moderate")):
        if percent_value >= floor:
            return name
    return "low"


blank_month = cohort_blank_fn(
    ("zero", (f"{key}_seconds" for key in SPLIT_KEYS)),
    ("zero", "asset_count active_assets idle_assets reservation_lines"),
)
