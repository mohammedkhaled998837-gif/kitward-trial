"""Kit demand trend reading: shared figures and kit flags.

The exact series arithmetic lives in ``scoped_trend_support``; this
module names the kit reading of it and keeps the deterministic reason
flags beside one kit's entry. Pure functions over month series;
loading and report assembly live in ``kit_demand_trend``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kitward.scoped_trend_support import activity_streaks as streaks
from kitward.scoped_trend_support import demand_trend as _demand_trend
from kitward.scoped_trend_support import exact_change_percent as change_percent
from kitward.scoped_trend_support import exact_rounded as rounded
from kitward.scoped_trend_support import exact_slope as slope
from kitward.scoped_trend_support import series_direction_fn, series_reason_flags
from kitward.trend_support import percent as percent

__all__ = [
    "DIRECTIONS",
    "change_percent",
    "direction",
    "percent",
    "reasons",
    "rounded",
    "slope",
    "streaks",
    "trend",
]

DIRECTIONS = (
    "strong_growth",
    "growing",
    "stable",
    "declining",
    "strong_decline",
    "insufficient_data",
    "no_demand",
)


direction = series_direction_fn("no_demand")


def trend(
    demand: list[int], exposure: list[int], fleet_demand: list[int], labels: list[str]
) -> dict[str, Any]:
    """Slope, direction, halves, momentum and volatility for one series."""
    return _demand_trend(demand, exposure, fleet_demand, labels, days_key="demand_component_days")


def reasons(entry: Mapping[str, Any]) -> list[str]:
    """Deterministic flags beside one kit's trend figures."""
    if entry["empty"]:
        return ["empty"]
    direction_name = str(entry["direction"])
    if direction_name == "no_demand":
        return ["no_demand"]
    return series_reason_flags(
        entry,
        growing_name="demand_growing",
        declining_name="demand_declining",
        after_sparse=(
            (int(entry["whole_kit_reservations"]) == 0, "never_whole"),
            (bool(entry["has_unrentable_component"]), "unrentable_component"),
        ),
    )
