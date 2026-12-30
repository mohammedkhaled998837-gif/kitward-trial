"""Support layer behind ``asset_profitability_trend``.

Boundary checks (instants, row cap), exact presentation helpers, UTC
month framing, and the trend reading (slope, direction, momentum,
volatility, streaks) for one monthly profit series.
"""

from __future__ import annotations

import math
from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward.trend_support import change_percent as change_percent
from kitward.trend_support import checked_limit as checked_limit
from kitward.trend_support import moment as moment
from kitward.trend_support import month_segments as month_segments
from kitward.trend_support import percent as percent
from kitward.trend_support import rounded as rounded

Instant = datetime | str


def trend(months: list[dict[str, Any]]) -> dict[str, Any]:
    """Slope, direction, momentum, volatility and streaks for one series."""
    profits = [int(month["profit_cents"]) for month in months]
    count = len(profits)
    active = [m for m in months if m["charge_count"] or m["maintenance_order_count"]]
    mean = Fraction(sum(profits), count)
    mean_absolute = Fraction(sum(abs(profit) for profit in profits), count)

    slope: Fraction | None = None
    intercept: Fraction | None = None
    if count >= 2:
        mean_index = Fraction(count - 1, 2)
        terms = ((Fraction(i) - mean_index) * (Fraction(p) - mean) for i, p in enumerate(profits))
        numerator = sum(terms, Fraction(0))
        denominator = sum(((Fraction(i) - mean_index) ** 2 for i in range(count)), Fraction(0))
        slope = numerator / denominator
        intercept = mean - slope * mean_index

    if len(active) < 2 or slope is None:
        direction = "insufficient_data"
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
    coefficient = round(volatility * 100 / float(mean), 2) if mean > 0 else None

    def streak(rising: bool) -> int:
        total = 0
        for index in range(count - 1, 0, -1):
            if (profits[index] > profits[index - 1]) != rising or (
                profits[index] == profits[index - 1]
            ):
                break
            total += 1
        return total

    growth_streak, decline_streak = streak(True), streak(False)

    peak = max(months, key=lambda month: int(month["profit_cents"])) if active else None
    trough = min(months, key=lambda month: int(month["profit_cents"])) if active else None
    return {
        "active_month_count": len(active),
        "first_active_month": active[0]["month"] if active else None,
        "last_active_month": active[-1]["month"] if active else None,
        "mean_monthly_profit_cents": rounded(mean),
        "direction": direction,
        "slope_cents_per_month": None if slope is None else rounded(slope),
        "intercept_cents": None if intercept is None else rounded(intercept),
        "first_half_month_count": half,
        "second_half_month_count": count - half,
        "first_half_profit_cents": first_half if half else None,
        "second_half_profit_cents": second_half,
        "momentum_cents": momentum,
        "momentum_percent": (None if momentum is None else change_percent(momentum, first_half)),
        "volatility_cents": volatility,
        "coefficient_of_variation_percent": coefficient,
        "peak_month": None if peak is None else peak["month"],
        "peak_profit_cents": None if peak is None else int(peak["profit_cents"]),
        "trough_month": None if trough is None else trough["month"],
        "trough_profit_cents": None if trough is None else int(trough["profit_cents"]),
        "growth_streak_months": growth_streak,
        "decline_streak_months": decline_streak,
    }
