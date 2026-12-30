"""Category profit trend reading: boundary checks, exact presentation,
month segments, trend fit and flags for the category profit trend
report. Split from the report assembly so the reading rules can be
reviewed on their own; behaviour is the report's, unchanged."""

from __future__ import annotations

import math
from collections.abc import Mapping
from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward.errors import ValidationError
from kitward.scoped_trend_support import peak_trough_months, scoped_blank_month_fn, scoped_moment
from kitward.timeparse import format_instant
from kitward.trend_support import change_percent as change_percent
from kitward.trend_support import percent as percent
from kitward.trend_support import rounded as rounded

Instant = datetime | str
moment = scoped_moment
DIRECTIONS = ("improving", "stable", "declining", "insufficient_data")
UNATTRIBUTED = "unattributed"
SUM_KEYS = (
    "gross_revenue_cents",
    "credits_cents",
    "net_revenue_cents",
    "maintenance_cents",
    "maintenance_orders",
    "depreciation_cents",
    "writeoff_cents",
    "direct_cost_cents",
    "profit_cents",
    "charge_count",
    "rental_count",
)


def checked(value: int, *, field: str, low: int, high: int) -> int:
    """A bounded whole number, refused without rendering absurd digits."""
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValidationError(f"{field} must be a whole number {low}-{high}", code="bad_int")
    return value


def band(net: int, profit: int) -> str:
    if net <= 0:
        return "no_revenue"
    if profit < 0:
        return "loss_making"
    margin = Fraction(profit * 100, net)
    if margin >= 40:
        return "strong"
    if margin >= 20:
        return "healthy"
    return "thin"


def month_segments(start: datetime, end: datetime) -> list[dict[str, Any]]:
    """UTC month segments intersecting the half-open window."""
    segments: list[dict[str, Any]] = []
    cursor = start.replace(day=1, hour=0, minute=0, second=0)
    while cursor < end:
        following = (
            cursor.replace(year=cursor.year + 1, month=1)
            if cursor.month == 12
            else cursor.replace(month=cursor.month + 1)
        )
        segments.append(
            {
                "month": cursor.strftime("%Y-%m"),
                "starts_at": format_instant(max(cursor, start)),
                "ends_at": format_instant(min(following, end)),
                "complete": cursor >= start and following <= end,
                "_start": max(cursor, start),
                "_end": min(following, end),
            }
        )
        cursor = following
    return segments


blank_month = scoped_blank_month_fn(SUM_KEYS)


def is_active(month: Mapping[str, Any]) -> bool:
    return bool(
        month["gross_revenue_cents"]
        or month["credits_cents"]
        or month["maintenance_cents"]
        or month["depreciation_cents"]
        or month["writeoff_cents"]
    )


def trend(months: list[dict[str, Any]]) -> dict[str, Any]:
    """Slope, direction, momentum and volatility for one profit series."""
    profits = [int(month["profit_cents"]) for month in months]
    count = len(profits)
    active = [month for month in months if is_active(month)]
    mean = Fraction(sum(profits), count)
    mean_absolute = Fraction(sum(abs(profit) for profit in profits), count)
    slope: Fraction | None = None
    intercept: Fraction | None = None
    if count >= 2:
        mean_index = Fraction(count - 1, 2)
        numerator = sum(
            (
                (Fraction(i) - mean_index) * (Fraction(profit) - mean)
                for i, profit in enumerate(profits)
            ),
            Fraction(0),
        )
        denominator = sum(((Fraction(i) - mean_index) ** 2 for i in range(count)), Fraction(0))
        slope = numerator / denominator
        intercept = mean - slope * mean_index
    if len(active) < 2 or slope is None:
        direction = "insufficient_data"
    elif mean_absolute == 0 or abs(slope) <= mean_absolute / 20:
        direction = "stable"
    else:
        direction = "improving" if slope > 0 else "declining"
    half = count // 2
    first_half, second_half = sum(profits[:half]), sum(profits[half:])
    momentum = second_half - first_half if half else None
    variance = sum((Fraction(profit) - mean) ** 2 for profit in profits) / count
    volatility = round(math.sqrt(float(variance)), 2)
    peak, trough = peak_trough_months(months, active, "profit_cents")
    return {
        "active_month_count": len(active),
        "first_active_month": active[0]["month"] if active else None,
        "last_active_month": active[-1]["month"] if active else None,
        "profitable_month_count": sum(1 for profit in profits if profit > 0),
        "loss_month_count": sum(1 for profit in profits if profit < 0),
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


def reasons(entry: Mapping[str, Any]) -> list[str]:
    """Deterministic flags beside the figures, never instead of them."""
    net, profit = int(entry["net_revenue_cents"]), int(entry["profit_cents"])
    coefficient = entry["coefficient_of_variation_percent"]
    checks = (
        ("declining", entry["direction"] == "declining"),
        ("loss_making", profit < 0),
        ("no_revenue", net <= 0),
        (
            "maintenance_heavy",
            net > 0 and int(entry["maintenance_cents"]) * 4 > net,
        ),
        ("depreciation_heavy", net > 0 and int(entry["depreciation_cents"]) > net),
        ("volatile", coefficient is not None and coefficient > 50),
        (
            "empty_category",
            not entry["asset_count"] and entry["category_code"] != UNATTRIBUTED,
        ),
        (
            "writeoffs_unattributed",
            entry["category_code"] == UNATTRIBUTED and bool(entry["writeoff_cents"]),
        ),
    )
    return [name for name, flagged in checks if flagged]
