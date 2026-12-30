"""Support layer for kit utilization: window checks and interval math.

Boundary checks (whole-second instants, window shape, limit bounds),
exact half-up presentation, and the merged/intersected booked-time
arithmetic behind :mod:`kitward.kit_utilization`. Nothing here
touches the store.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from fractions import Fraction

from kitward.errors import ValidationError
from kitward.timeparse import parse_instant
from kitward.trend_support import checked_limit as checked_limit
from kitward.trend_support import rounded as rounded

Instant = datetime | str

UTC = timezone.utc

MAX_WINDOW = timedelta(days=3660)
FRACTIONAL = re.compile(r"[Tt ]\d{2}:\d{2}:\d{2}\.\d+")
UNRENTABLE = ("retired", "lost")


def instant(value: Instant, *, field: str) -> datetime:
    """An aware whole-second instant; fractional seconds are refused."""
    if isinstance(value, str):
        if FRACTIONAL.search(value):
            raise ValidationError(f"{field} must be a whole second", code="bad_time")
        return parse_instant(value, field=field)
    if isinstance(value, datetime):
        if value.tzinfo is None:
            raise ValidationError(
                f"{field} needs an explicit offset, for example 2026-02-02T09:00:00Z",
                code="bad_time",
            )
        if value.microsecond:
            raise ValidationError(f"{field} must be a whole second", code="bad_time")
        return value.astimezone(UTC)
    raise ValidationError(f"{field} must be an ISO-8601 instant", code="bad_time")


def window(starts_at: Instant, ends_at: Instant) -> tuple[datetime, datetime]:
    start = instant(starts_at, field="starts_at")
    end = instant(ends_at, field="ends_at")
    if end <= start:
        raise ValidationError("window must end after it starts", code="bad_window")
    if end - start > MAX_WINDOW:
        raise ValidationError("window is longer than 3660 days", code="bad_window")
    return start, end


def present(value: Fraction | None) -> float | None:
    return rounded(value) if value is not None else None


def merge(stretches: list[tuple[datetime, datetime]]) -> list[tuple[datetime, datetime]]:
    merged: list[list[datetime]] = []
    for start, end in sorted(stretches):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return [(start, end) for start, end in merged]


def seconds(stretches: list[tuple[datetime, datetime]]) -> int:
    return sum(int((end - start).total_seconds()) for start, end in stretches)


def intersect(
    left: list[tuple[datetime, datetime]], right: list[tuple[datetime, datetime]]
) -> list[tuple[datetime, datetime]]:
    result: list[tuple[datetime, datetime]] = []
    i = j = 0
    while i < len(left) and j < len(right):
        start = max(left[i][0], right[j][0])
        end = min(left[i][1], right[j][1])
        if end > start:
            result.append((start, end))
        if left[i][1] <= right[j][1]:
            i += 1
        else:
            j += 1
    return result


def peak(stretches_by_asset: list[list[tuple[datetime, datetime]]]) -> int:
    """Most components booked at one instant; touching never overlaps."""
    events: list[tuple[datetime, int]] = []
    for stretches in stretches_by_asset:
        for start, end in stretches:
            events.append((start, 1))
            events.append((end, -1))
    current = peak = 0
    for _, delta in sorted(events, key=lambda event: (event[0], event[1])):
        current += delta
        peak = max(peak, current)
    return peak
