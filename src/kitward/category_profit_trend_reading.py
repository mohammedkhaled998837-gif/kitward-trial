"""Category profit trend reading: boundary checks, exact presentation,
month segments, trend fit and flags for the category profit trend
report. Split from the report assembly so the reading rules can be
reviewed on their own; behaviour is the report's, unchanged."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from kitward.asset_report_support import UNATTRIBUTED as UNATTRIBUTED
from kitward.scoped_trend_support import profit_trend, scoped_blank_month_fn, scoped_moment
from kitward.timeparse import format_instant
from kitward.trend_support import UTILIZATION_DIRECTIONS as DIRECTIONS
from kitward.trend_support import Instant as Instant
from kitward.trend_support import change_percent as change_percent
from kitward.trend_support import percent as percent
from kitward.trend_support import profit_band as band
from kitward.trend_support import rounded as rounded
from kitward.validation import checked_range as checked

__all__ = [
    "DIRECTIONS",
    "SUM_KEYS",
    "UNATTRIBUTED",
    "band",
    "checked",
    "is_active",
    "month_segments",
    "reasons",
    "trend",
]

moment = scoped_moment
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
    return profit_trend(
        months, value_key="profit_cents", stem="profit", active=is_active, sign_counts=True
    )


def reasons(entry: Mapping[str, Any]) -> list[str]:
    """Deterministic flags beside the figures, never instead of them."""
    net, profit = int(entry["net_revenue_cents"]), int(entry["profit_cents"])
    coefficient = entry["coefficient_of_variation_percent"]
    checks = (
        ("declining", entry["direction"] == "declining"),
        ("loss_making", profit < 0),
        ("no_revenue", net <= 0),
        ("maintenance_heavy", net > 0 and int(entry["maintenance_cents"]) * 4 > net),
        ("depreciation_heavy", net > 0 and int(entry["depreciation_cents"]) > net),
        ("volatile", coefficient is not None and coefficient > 50),
        ("empty_category", not entry["asset_count"] and entry["category_code"] != UNATTRIBUTED),
        (
            "writeoffs_unattributed",
            entry["category_code"] == UNATTRIBUTED and bool(entry["writeoff_cents"]),
        ),
    )
    return [name for name, flagged in checks if flagged]
