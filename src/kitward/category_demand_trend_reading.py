"""Reading a demand series: slope, direction, halves and flags.

The category demand trend report loads clipped demand seconds per
category-month; this layer turns one monthly series into its trend
figures. Trend is read on the monthly **rate** -- demand over exposure
seconds that month -- never raw monthly seconds, so short months are not
punished for being short. The slope is an exact least-squares fit of rate
against month index; direction compares it with the exposure-weighted
mean rate. Halves, recent momentum, volatility, peak and trough, and the
deterministic reason flags all derive from the same series, so the report
and the sibling trend reports that reuse this reading agree exactly.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from fractions import Fraction
from typing import Any

from kitward.scoped_trend_support import exact_slope as slope
from kitward.trend_support import growth_direction as _growth_direction
from kitward.trend_support import growth_reasons as _growth_reasons
from kitward.trend_support import peak_trough as _peak_trough
from kitward.trend_support import percent as percent
from kitward.trend_support import rounded_places as rounded

DIRECTIONS = (
    "strong_growth",
    "growing",
    "stable",
    "declining",
    "strong_decline",
    "insufficient_data",
    "no_demand",
)


def change_percent(new: Fraction, old: Fraction) -> float | None:
    return rounded((new - old) * 100 / old) if old > 0 else None


def direction(slope: Fraction, mean_rate: Fraction, months: int, total: int) -> str:
    return _growth_direction(slope, mean_rate, months, total, empty="no_demand")


def streaks(demand: list[int]) -> tuple[int, int]:
    best_active = best_silent = active = silent = 0
    for seconds in demand:
        active, silent = (active + 1, 0) if seconds > 0 else (0, silent + 1)
        best_active, best_silent = max(best_active, active), max(best_silent, silent)
    return best_active, best_silent


def trend(
    demand: list[int], exposure: list[int], fleet_demand: list[int], labels: list[str]
) -> dict[str, Any]:
    """Slope, direction, halves, momentum and volatility for one series."""
    total = sum(demand)
    rates = [Fraction(seconds, span) for seconds, span in zip(demand, exposure, strict=True)]
    mean_rate = Fraction(total, sum(exposure)) if exposure else Fraction(0)
    slope_rate, intercept = slope(rates) if rates else (Fraction(0), Fraction(0))
    half = len(demand) // 2
    first, second = list(range(half)), list(range(len(demand) - half, len(demand)))

    def rate_over(positions: list[int], series: list[int]) -> Fraction:
        span = sum(exposure[p] for p in positions)
        return Fraction(sum(series[p] for p in positions), span) if span else Fraction(0)

    def share_over(positions: list[int]) -> Fraction | None:
        fleet = sum(fleet_demand[p] for p in positions)
        if not positions or fleet <= 0:
            return None
        return Fraction(sum(demand[p] for p in positions) * 100, fleet)

    first_rate, second_rate = rate_over(first, demand), rate_over(second, demand)
    first_share, second_share = share_over(first), share_over(second)
    share_shift = (
        second_share - first_share if first_share is not None and second_share is not None else None
    )
    momentum = None
    if len(demand) >= 6:
        recent = rate_over(list(range(len(demand) - 3, len(demand))), demand)
        prior = rate_over(list(range(len(demand) - 6, len(demand) - 3)), demand)
        momentum = change_percent(recent, prior)
    monthly_mean = sum(rates, Fraction(0)) / len(rates) if rates else Fraction(0)
    variance = (
        sum((rate - monthly_mean) ** 2 for rate in rates) / len(rates) if rates else Fraction(0)
    )
    volatility = math.sqrt(float(variance))
    peak, trough = _peak_trough(rates, total > 0)
    active_streak, silent_streak = streaks(demand)
    return {
        "demand_seconds": total,
        "demand_asset_days": rounded(Fraction(total, 86400), "0.0001"),
        "mean_rate": rounded(mean_rate, "0.0001"),
        "slope_rate_per_month": rounded(slope_rate, "0.0001"),
        "intercept_rate": rounded(intercept, "0.0001"),
        "slope_percent_of_mean": rounded(slope_rate * 100 / mean_rate) if mean_rate > 0 else None,
        "direction": direction(slope_rate, mean_rate, len(demand), total),
        "active_months": sum(1 for seconds in demand if seconds > 0),
        "longest_active_streak": active_streak,
        "longest_silent_streak": silent_streak,
        "first_half_rate": rounded(first_rate, "0.0001") if half else None,
        "second_half_rate": rounded(second_rate, "0.0001") if half else None,
        "half_rate_change_percent": change_percent(second_rate, first_rate) if half else None,
        "first_half_share_percent": rounded(first_share) if first_share is not None else None,
        "second_half_share_percent": rounded(second_share) if second_share is not None else None,
        "share_shift_points": rounded(share_shift) if share_shift is not None else None,
        "recent_momentum_percent": momentum,
        "volatility_rate": round(volatility, 4),
        "coefficient_of_variation_percent": (
            round(volatility * 100 / float(monthly_mean), 2) if monthly_mean > 0 else None
        ),
        "peak_month": labels[peak] if peak is not None else None,
        "peak_rate": rounded(rates[peak], "0.0001") if peak is not None else None,
        "trough_month": labels[trough] if trough is not None else None,
        "trough_rate": rounded(rates[trough], "0.0001") if trough is not None else None,
        "_exact_slope_share": slope_rate / mean_rate if mean_rate > 0 else None,
        "_exact_share_shift": share_shift,
    }


def bookings_trend(
    counts: list[int], exposure: list[int], fleet: list[int], labels: list[str]
) -> dict[str, Any]:
    """Bookings-per-day trend for one series, on the demand maths.

    Scaling counts by a day makes the demand rate bookings per day, so
    slope, halves, momentum and volatility carry over unchanged; only
    the demand-named fields are renamed, in place.
    """
    result = trend(
        [count * 86400 for count in counts],
        exposure,
        [total * 86400 for total in fleet],
        labels,
    )
    renamed: dict[str, Any] = {}
    for key, value in result.items():
        if key == "demand_asset_days":
            continue
        if key == "demand_seconds":
            renamed["bookings"] = sum(counts)
        elif key == "mean_rate":
            renamed["mean_bookings_per_day"] = value
        elif key == "slope_rate_per_month":
            renamed["slope_bookings_per_day_per_month"] = value
        elif key == "intercept_rate":
            renamed["intercept_bookings_per_day"] = value
        elif key == "direction":
            renamed[key] = "no_bookings" if value == "no_demand" else value
        else:
            renamed[key] = value
    return renamed


def reasons(entry: Mapping[str, Any]) -> list[str]:
    """Deterministic flags beside one category's trend figures."""
    if str(entry["direction"]) == "no_demand":
        return ["no_demand"]
    return _growth_reasons(entry, "demand_growing", "demand_declining")
