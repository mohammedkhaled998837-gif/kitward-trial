"""Support helpers for the fleet mix report.

Boundary checks, exact presentation, interval demand readings and
the scenario/capital arithmetic the report assembly shares.
"""

from __future__ import annotations

from fractions import Fraction
from typing import Any

from kitward.asset_report_support import DAY_SECONDS as DAY_SECONDS
from kitward.asset_report_support import RENTABLE as RENTABLE
from kitward.asset_report_support import checked_int as checked_int
from kitward.timeparse import Instant as Instant
from kitward.trend_support import MAX_LIMIT as MAX_LIMIT
from kitward.trend_support import ceil_fraction as ceil  # noqa: F401  (re-exported)
from kitward.trend_support import fraction_percent as percent
from kitward.trend_support import merged_seconds as merged_seconds
from kitward.trend_support import peak_concurrent
from kitward.trend_support import rounded as rounded

peak = peak_concurrent


def scenario(size: int, demand: int, peak_demand: int, window: int, target: int) -> dict[str, Any]:
    utilisation = None if size == 0 else percent(Fraction(demand), Fraction(size * window))
    return {
        "fleet_size": size,
        "utilisation_percent": utilisation,
        "peak_shortfall": max(0, peak_demand - size),
        "meets_target": size > 0 and Fraction(demand, size * window) <= Fraction(target, 100)
        if demand
        else size == 0,
        "meets_peak": size >= peak_demand,
    }


def capital_delta(delta: int, replacement: int, fleet: int) -> int:
    """Delta valued at average replacement cost, half away from zero."""
    value = Fraction(delta * replacement, fleet)
    sign = -1 if value < 0 else 1
    magnitude = abs(value)
    return sign * ((2 * magnitude.numerator + magnitude.denominator) // (2 * magnitude.denominator))
