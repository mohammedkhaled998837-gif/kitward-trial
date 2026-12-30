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

from typing import Any

from kitward.scoped_trend_support import profit_trend
from kitward.trend_support import UTILIZATION_DIRECTIONS as DIRECTIONS
from kitward.trend_support import change_percent as change_percent
from kitward.trend_support import percent as percent
from kitward.trend_support import rounded as rounded

__all__ = ["DIRECTIONS", "trend"]


def trend(months: list[dict[str, Any]]) -> dict[str, Any]:
    """Slope, direction, momentum, volatility and streaks for one series."""
    return profit_trend(
        months,
        value_key="net_cents",
        stem="net",
        active=lambda month: bool(month["charge_count"]),
        streaks=True,
    )
