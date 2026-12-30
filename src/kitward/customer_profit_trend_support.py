"""Support layer for the customer profit trend report.

Boundary checks (whole-second aware instants, bounded whole numbers
refused without rendering absurd values), the least-squares trend
reading of monthly profit, and finishing each customer's months
(depreciation rounded half-up once, profit, margin, change and fleet
share derived in place). Exact half-away-from-zero presentation is
the shared trend helper set, re-exported under the names this report
already uses.
"""

from __future__ import annotations

import math
from fractions import Fraction
from typing import Any

from kitward.scoped_trend_support import peak_trough_months, scoped_moment
from kitward.trend_support import change_percent as change_percent
from kitward.trend_support import checked_int as checked_int
from kitward.trend_support import checked_limit as checked_limit
from kitward.trend_support import percent as percent
from kitward.trend_support import rounded as rounded

MAX_LIFE_YEARS = 100
moment = scoped_moment


def round_cents(value: Fraction) -> int:
    """A non-negative exact amount rounded half-up to whole cents."""
    return (value.numerator * 2 + value.denominator) // (2 * value.denominator)


def trend(months: list[dict[str, Any]]) -> dict[str, Any]:
    """Slope, direction, momentum and volatility of monthly profit."""
    profits = [int(month["profit_cents"]) for month in months]
    count = len(profits)
    active = [
        month
        for month in months
        if month["charge_count"] or month["writeoff_cents"] or month["depreciation_cents"]
    ]
    total = sum(profits)
    mean = Fraction(total, count)
    mean_absolute = Fraction(sum(abs(profit) for profit in profits), count)

    slope: Fraction | None = None
    intercept: Fraction | None = None
    if count >= 2:
        # Least squares over month indices 0..count-1, exact fractions.
        sum_x = count * (count - 1) // 2
        sum_xx = (count - 1) * count * (2 * count - 1) // 6
        sum_xy = sum(index * profit for index, profit in enumerate(profits))
        slope = Fraction(count * sum_xy - sum_x * total, count * sum_xx - sum_x**2)
        intercept = mean - slope * Fraction(count - 1, 2)

    if len(active) < 2 or slope is None:
        direction = "insufficient_data"
    elif mean_absolute == 0:
        direction = "stable"
    elif slope > mean_absolute / 20:
        direction = "improving"
    elif slope < -mean_absolute / 20:
        direction = "declining"
    else:
        direction = "stable"

    half = count // 2
    first_half = sum(profits[:half])
    second_half = sum(profits[half:])
    momentum = second_half - first_half if half else None
    variance = sum((Fraction(profit) - mean) ** 2 for profit in profits) / count
    volatility = round(math.sqrt(float(variance)), 2)
    peak, trough = peak_trough_months(months, active, "profit_cents")
    return {
        "active_month_count": len(active),
        "profitable_month_count": sum(1 for profit in profits if profit > 0),
        "loss_month_count": sum(1 for profit in profits if profit < 0),
        "first_active_month": active[0]["month"] if active else None,
        "last_active_month": active[-1]["month"] if active else None,
        "mean_monthly_profit_cents": rounded(mean),
        "slope_cents_per_month": None if slope is None else rounded(slope),
        "intercept_cents": None if intercept is None else rounded(intercept),
        "direction": direction,
        "first_half_month_count": half,
        "second_half_month_count": count - half,
        "first_half_profit_cents": first_half if half else None,
        "second_half_profit_cents": second_half,
        "momentum_cents": momentum,
        "momentum_percent": None if momentum is None else change_percent(momentum, first_half),
        "volatility_cents": volatility,
        "coefficient_of_variation_percent": (
            round(volatility * 100 / float(mean), 2) if mean > 0 else None
        ),
        "peak_month": None if peak is None else peak["month"],
        "peak_profit_cents": None if peak is None else int(peak["profit_cents"]),
        "trough_month": None if trough is None else trough["month"],
        "trough_profit_cents": None if trough is None else int(trough["profit_cents"]),
    }


def finish_months(months: list[dict[str, Any]], fleet_profit: list[int]) -> None:
    """Round depreciation and derive profit, margin and change in place."""
    cumulative = 0
    previous: int | None = None
    for index, month in enumerate(months):
        depreciation = round_cents(month.pop("_depreciation"))
        hire_seconds = int(month.pop("_hire_seconds"))
        month["depreciation_cents"] = depreciation
        month["hire_days"] = rounded(Fraction(hire_seconds, 86400))
        month["direct_costs_cents"] = int(month["writeoff_cents"]) + depreciation
        month["profit_cents"] = int(month["net_revenue_cents"]) - month["direct_costs_cents"]
        month["margin_percent"] = percent(
            int(month["profit_cents"]), int(month["net_revenue_cents"])
        )
        cumulative += int(month["profit_cents"])
        month["cumulative_profit_cents"] = cumulative
        month["change_cents"] = None if previous is None else month["profit_cents"] - previous
        month["change_percent"] = (
            None if previous is None else change_percent(int(month["change_cents"]), previous)
        )
        month["share_of_fleet_profit_percent"] = percent(
            int(month["profit_cents"]), fleet_profit[index]
        )
        previous = int(month["profit_cents"])
