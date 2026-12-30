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

from kitward.kit_utilization_support import instant as instant
from kitward.kit_utilization_support import intersect as intersect
from kitward.kit_utilization_support import merge as merge
from kitward.kit_utilization_support import present as present
from kitward.kit_utilization_support import seconds as seconds
from kitward.trend_support import Instant as Instant
from kitward.trend_support import rounded as rounded
from kitward.trend_support import slope_values
from kitward.validation import bounded_whole

UTC = timezone.utc
WEEK = timedelta(days=7)
SECONDS_PER_WEEK = 7 * 24 * 60 * 60
UNRENTABLE = ("retired", "lost")
FRACTIONAL = re.compile(r"[Tt ]\d{2}:\d{2}:\d{2}\.\d+")


def checked_int(value: int, *, field: str, minimum: int, maximum: int) -> int:
    # Never render the value: absurd digit counts must refuse typed.
    return bounded_whole(
        value,
        field=field,
        minimum=minimum,
        maximum=maximum,
        range_message=f"{field} must be from {minimum} to {maximum}",
    )


def slope(series: list[Fraction]) -> Fraction | None:
    return slope_values(series) if len(series) >= 2 else None


def direction(delta: Fraction | None) -> str | None:
    if delta is None:
        return None
    return "up" if delta > 0 else "down" if delta < 0 else "flat"


def clip(
    stretches: list[tuple[datetime, datetime]], start: datetime, end: datetime
) -> list[tuple[datetime, datetime]]:
    return [(max(s, start), min(e, end)) for s, e in stretches if min(e, end) > max(s, start)]
