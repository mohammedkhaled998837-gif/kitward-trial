"""Trend reading for the customer profitability trend report.

Slope, direction, momentum, volatility and streaks beside one
customer's monthly net series. The slope is an exact least-squares
fit of monthly net against month index; direction compares it with
mean absolute monthly net, and fewer than two active months is
``insufficient_data`` however steep the line. Silent months are real
zeros in every calculation: a customer who stopped hiring is
declining, not missing.
"""

from __future__ import annotations

import math
from fractions import Fraction
from typing import Any

from kitward.scoped_trend_support import money_series_fit, peak_trough_months
from kitward.trend_support import change_percent as change_percent
from kitward.trend_support import percent as percent
from kitward.trend_support import rounded as rounded

DIRECTIONS = ("improving", "stable", "declining", "insufficient_data")


def trend(months: list[dict[str, Any]]) -> dict[str, Any]:
    """Slope, direction, momentum, volatility and streaks for one series."""
    nets = [int(month["net_cents"]) for month in months]
    count = len(nets)
    active = [month for month in months if month["charge_count"]]
    mean, _mean_absolute, slope, intercept, direction = money_series_fit(
        nets, len(active), up_label="improving"
    )

    half = count // 2
    first_half = sum(nets[:half])
    second_half = sum(nets[half:])
    momentum = second_half - first_half if half else None

    variance = sum((Fraction(net) - mean) ** 2 for net in nets) / count
    volatility = round(math.sqrt(float(variance)), 2)
    coefficient = round(volatility * 100 / float(mean), 2) if mean > 0 else None

    growth_streak = 0
    for index in range(count - 1, 0, -1):
        if nets[index] > nets[index - 1]:
            growth_streak += 1
        else:
            break
    decline_streak = 0
    for index in range(count - 1, 0, -1):
        if nets[index] < nets[index - 1]:
            decline_streak += 1
        else:
            break

    peak, trough = peak_trough_months(months, active, "net_cents")
    return {
        "active_month_count": len(active),
        "first_active_month": active[0]["month"] if active else None,
        "last_active_month": active[-1]["month"] if active else None,
        "mean_monthly_net_cents": rounded(mean),
        "slope_cents_per_month": None if slope is None else rounded(slope),
        "intercept_cents": None if intercept is None else rounded(intercept),
        "direction": direction,
        "first_half_month_count": half,
        "second_half_month_count": count - half,
        "first_half_net_cents": first_half if half else None,
        "second_half_net_cents": second_half,
        "momentum_cents": momentum,
        "momentum_percent": (None if momentum is None else change_percent(momentum, first_half)),
        "volatility_cents": volatility,
        "coefficient_of_variation_percent": coefficient,
        "peak_month": None if peak is None else peak["month"],
        "peak_net_cents": None if peak is None else int(peak["net_cents"]),
        "trough_month": None if trough is None else trough["month"],
        "trough_net_cents": None if trough is None else int(trough["net_cents"]),
        "growth_streak_months": growth_streak,
        "decline_streak_months": decline_streak,
    }
