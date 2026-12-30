"""Scoring depot load: exact presentation, intervals, bands, balance.

The report module loads busy intervals and assembles rows; everything
that turns those figures into a judgement lives here. Presentation is
exact rational arithmetic rounded half-up (away from zero) at two
decimals, so a presented percent or day count never drifts from the
fraction behind it. Busy time is the union of booked and maintenance
intervals, merged so overlaps never double-count, and peak concurrency
lets an end and a start touch without counting both. A depot's band
reads its load index against fixed thresholds, idle and unrated kept
distinct. The balance block measures dispersion across rated depots:
the excess busy time above fair share behind the imbalance percent
and verdict, median/spread of the indices, and Gini and coefficient
of variation over busy time and busy rates.
"""

from __future__ import annotations

from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal, getcontext
from fractions import Fraction
from typing import Any

from kitward.depot_growth_support import moment as moment
from kitward.scoped_trend_support import interval_seconds
from kitward.scoped_trend_support import merged_intervals as merged
from kitward.trend_support import percent as percent
from kitward.trend_support import rounded as two_decimals
from kitward.trend_support import threshold_band

Instant = datetime | str

SECONDS_PER_DAY = 86_400
MAX_WINDOW_DAYS = 3_660


def days(seconds: Fraction) -> float:
    return two_decimals(seconds / SECONDS_PER_DAY)


def merged_seconds(intervals: list[tuple[datetime, datetime]]) -> int:
    return interval_seconds(merged(intervals))


def peak(intervals: list[tuple[datetime, datetime]]) -> int:
    """Peak concurrent intervals; an end and a start may touch."""
    events = [(s, 1) for s, _e in intervals] + [(e, -1) for _s, e in intervals]
    running = highest = 0
    for _at, delta in sorted(events, key=lambda event: (event[0], event[1])):
        running += delta
        highest = max(highest, running)
    return highest


def band(index: Fraction | None, *, busy_seconds: int) -> str:
    if index is None:
        return "unrated"
    if busy_seconds == 0:
        return "idle"
    floors = ((125, "overloaded"), (110, "loaded"), (90, "balanced"), (75, "light"))
    return threshold_band(index, floors, "underloaded")


def balance(rated: list[tuple[Fraction, dict[str, Any]]], fleet_busy: int) -> dict[str, Any]:
    """Dispersion of load across rated depots, exact where it decides."""
    if not rated or fleet_busy == 0:
        empty: dict[str, Any] = dict.fromkeys(
            [
                "imbalance_percent",
                "median_load_index",
                "max_load_index",
                "min_load_index",
                "spread_points",
                "most_loaded_depot",
                "least_loaded_depot",
                "coefficient_of_variation_percent",
                "gini_percent",
            ]
        )
        empty.update(
            verdict="no_load",
            rated_depot_count=len(rated),
            shift_busy_days=0.0,
            overloaded_count=0,
            balanced_count=0,
            underloaded_count=0,
        )
        return empty
    indices = sorted(index for index, _entry in rated)
    count = len(indices)
    median = (
        indices[count // 2] if count % 2 else (indices[count // 2 - 1] + indices[count // 2]) / 2
    )
    positive_excess = sum(
        (entry["_excess"] for _index, entry in rated if entry["_excess"] > 0),
        Fraction(0),
    )
    imbalance = positive_excess * 100 / fleet_busy
    if imbalance <= 5:
        verdict = "balanced"
    elif imbalance <= 15:
        verdict = "uneven"
    else:
        verdict = "imbalanced"
    busy_values = [entry["busy_seconds"] for _index, entry in rated]
    gini_numerator = sum(abs(left - right) for left in busy_values for right in busy_values)
    gini = Fraction(gini_numerator * 100, 2 * count * fleet_busy)
    rates = [Fraction(entry["busy_seconds"], entry["capacity_seconds"]) for _index, entry in rated]
    mean_rate = sum(rates, Fraction(0)) / count
    variance = sum(((rate - mean_rate) ** 2 for rate in rates), Fraction(0)) / count
    coefficient: float | None = None
    if mean_rate > 0:
        getcontext().prec = 40
        spread = (Decimal(variance.numerator) / Decimal(variance.denominator)).sqrt()
        mean = Decimal(mean_rate.numerator) / Decimal(mean_rate.denominator)
        coefficient = float((spread / mean * 100).quantize(Decimal("0.01"), ROUND_HALF_UP))
    return {
        "verdict": verdict,
        "rated_depot_count": count,
        "imbalance_percent": two_decimals(imbalance),
        "shift_busy_days": days(positive_excess),
        "median_load_index": two_decimals(median),
        "max_load_index": two_decimals(indices[-1]),
        "min_load_index": two_decimals(indices[0]),
        "spread_points": two_decimals(indices[-1] - indices[0]),
        "most_loaded_depot": rated[0][1]["depot_code"],
        "least_loaded_depot": rated[-1][1]["depot_code"],
        "coefficient_of_variation_percent": coefficient,
        "gini_percent": two_decimals(gini),
        "overloaded_count": sum(1 for _i, e in rated if e["band"] == "overloaded"),
        "balanced_count": sum(1 for _i, e in rated if e["band"] == "balanced"),
        "underloaded_count": sum(1 for _i, e in rated if e["band"] in ("underloaded", "idle")),
    }
