"""Support layer behind ``asset_profitability_trend``.

Boundary checks (instants, row cap), exact presentation helpers, UTC
month framing, and the trend reading (slope, direction, momentum,
volatility, streaks) for one monthly profit series.
"""

from __future__ import annotations

import math
from fractions import Fraction
from typing import Any

from kitward.scoped_trend_support import money_series_fit
from kitward.trend_support import Instant as Instant
from kitward.trend_support import change_percent as change_percent
from kitward.trend_support import checked_limit as checked_limit
from kitward.trend_support import moment as moment
from kitward.trend_support import month_segments as month_segments
from kitward.trend_support import percent as percent
from kitward.trend_support import rounded as rounded
from kitward.trend_support import trailing_streak


def trend(months: list[dict[str, Any]]) -> dict[str, Any]:
    """Slope, direction, momentum, volatility and streaks for one series."""
    profits = [int(month["profit_cents"]) for month in months]
    count = len(profits)
    active = [m for m in months if m["charge_count"] or m["maintenance_order_count"]]
    mean, _mean_absolute, slope, intercept, direction = money_series_fit(
        profits, len(active), up_label="improving"
    )
    half = count // 2
    first_half = sum(profits[:half])
    second_half = sum(profits[half:])
    momentum = second_half - first_half if half else None

    variance = sum((Fraction(profit) - mean) ** 2 for profit in profits) / count
    volatility = round(math.sqrt(float(variance)), 2)
    coefficient = round(volatility * 100 / float(mean), 2) if mean > 0 else None

    growth_streak = trailing_streak(profits, True)
    decline_streak = trailing_streak(profits, False)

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
