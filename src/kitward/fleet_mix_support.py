"""Support helpers for the fleet mix report.

Boundary checks, exact presentation, interval demand readings and
the scenario/capital arithmetic the report assembly shares.
"""

from __future__ import annotations

from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward.asset_report_support import checked_int as checked_int
from kitward.trend_support import fraction_percent as percent
from kitward.trend_support import guarded_moment
from kitward.trend_support import merged_seconds as merged_seconds
from kitward.trend_support import rounded as rounded

Instant = datetime | str

DAY_SECONDS = 86_400
MAX_LIMIT = 1000
RENTABLE = ("available", "maintenance")


moment = guarded_moment


def ceil(value: Fraction) -> int:
    return -(-value.numerator // value.denominator)


def peak(intervals: list[tuple[datetime, datetime]]) -> int:
    # Ends sort before starts at one instant: touching hires never
    # count as concurrent demand.
    events = sorted(
        [(start, 1) for start, _ in intervals] + [(end, -1) for _, end in intervals],
        key=lambda event: (event[0], event[1]),
    )
    running = 0
    peak = 0
    for _, delta in events:
        running += delta
        peak = max(peak, running)
    return peak


def scenario(size: int, demand: int, peak: int, window: int, target: int) -> dict[str, Any]:
    utilisation = None if size == 0 else percent(Fraction(demand), Fraction(size * window))
    return {
        "fleet_size": size,
        "utilisation_percent": utilisation,
        "peak_shortfall": max(0, peak - size),
        "meets_target": size > 0 and Fraction(demand, size * window) <= Fraction(target, 100)
        if demand
        else size == 0,
        "meets_peak": size >= peak,
    }


def capital_delta(delta: int, replacement: int, fleet: int) -> int:
    """Delta valued at average replacement cost, half away from zero."""
    value = Fraction(delta * replacement, fleet)
    sign = -1 if value < 0 else 1
    magnitude = abs(value)
    return sign * ((2 * magnitude.numerator + magnitude.denominator) // (2 * magnitude.denominator))
