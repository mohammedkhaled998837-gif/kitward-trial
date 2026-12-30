"""Support layer for the weekly kit utilization trend report.

Boundary checks (whole-second instants, bounded counts), exact
arithmetic (half-up rounding, percents, least-squares slopes), and
interval merging, clipping, and intersection shared by the per-kit
entry shaping and the fleet totals. The report module owns loading
and assembly; nothing here reads the store.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from fractions import Fraction

from kitward.errors import ValidationError
from kitward.kit_utilization_support import intersect as intersect
from kitward.kit_utilization_support import merge as merge
from kitward.kit_utilization_support import present as present
from kitward.kit_utilization_support import seconds as seconds
from kitward.timeparse import parse_instant
from kitward.trend_support import rounded as rounded

Instant = datetime | str

UTC = timezone.utc
WEEK = timedelta(days=7)
SECONDS_PER_WEEK = 7 * 24 * 60 * 60
UNRENTABLE = ("retired", "lost")
FRACTIONAL = re.compile(r"[Tt ]\d{2}:\d{2}:\d{2}\.\d+")


def instant(value: Instant, *, field: str) -> datetime:
    if isinstance(value, str):
        if FRACTIONAL.search(value):
            raise ValidationError(f"{field} must be a whole second", code="bad_time")
        return parse_instant(value, field=field)
    if isinstance(value, datetime):
        if value.tzinfo is None or value.tzinfo.utcoffset(value) is None:
            raise ValidationError(
                f"{field} needs an explicit offset, for example 2026-02-02T09:00:00Z",
                code="bad_time",
            )
        if value.microsecond:
            raise ValidationError(f"{field} must be a whole second", code="bad_time")
        return value.astimezone(UTC)
    raise ValidationError(f"{field} must be an ISO-8601 instant", code="bad_time")


def checked_int(value: int, *, field: str, minimum: int, maximum: int) -> int:
    # Never render the value: absurd digit counts must refuse typed.
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{field} must be a whole number", code="bad_int")
    if value < minimum or value > maximum:
        raise ValidationError(f"{field} must be from {minimum} to {maximum}", code="bad_int")
    return value


def slope(series: list[Fraction]) -> Fraction | None:
    count = len(series)
    if count < 2:
        return None
    mean_x = Fraction(count - 1, 2)
    mean_y = sum(series, Fraction(0)) / count
    numerator = sum(
        ((Fraction(i) - mean_x) * (v - mean_y) for i, v in enumerate(series)), Fraction(0)
    )
    denominator = sum(((Fraction(i) - mean_x) ** 2 for i in range(count)), Fraction(0))
    return numerator / denominator


def direction(delta: Fraction | None) -> str | None:
    if delta is None:
        return None
    return "up" if delta > 0 else "down" if delta < 0 else "flat"


def clip(
    stretches: list[tuple[datetime, datetime]], start: datetime, end: datetime
) -> list[tuple[datetime, datetime]]:
    return [(max(s, start), min(e, end)) for s, e in stretches if min(e, end) > max(s, start)]
