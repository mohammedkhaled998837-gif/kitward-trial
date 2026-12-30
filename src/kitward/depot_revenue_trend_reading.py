"""Depot revenue trend reading: trend figures, month walk and
deterministic reasons over the monthly billed revenue the cohort loader
aggregates. The exact money-series arithmetic lives in
``scoped_trend_support``. Pure functions; no store access.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kitward.depot_revenue_trend_cohort import UNATTRIBUTED as _UNATTRIBUTED
from kitward.depot_revenue_trend_support import change_percent as _change_percent
from kitward.scoped_trend_support import money_trend_fn, money_walk_fn

DIRECTIONS = ("improving", "stable", "declining", "insufficient_data")


trend = money_trend_fn(
    "net",
    "charge_count",
    streak_mode="trailing",
    volatility_mode="float",
    momentum_percent=_change_percent,
    half_detail=True,
)
walk = money_walk_fn("net", _change_percent)


def reasons(entry: Mapping[str, Any]) -> list[str]:
    """Deterministic flags beside the figures, never instead of them."""
    gross, net = int(entry["gross_revenue_cents"]), int(entry["net_cents"])
    share_change = entry["share_change_points"]
    coefficient = entry["coefficient_of_variation_percent"]
    checks = (
        ("declining", entry["direction"] == "declining"),
        ("negative_net", net < 0),
        ("no_revenue", not entry["charge_count"]),
        ("credits_high", gross > 0 and int(entry["credits_cents"]) * 10 > gross),
        ("friction_high", net > 0 and int(entry["friction_cents"]) * 4 > net),
        ("share_falling", share_change is not None and share_change < -5),
        ("volatile", coefficient is not None and coefficient > 50),
        ("inactive_depot", not entry["active"] and entry["depot_code"] != _UNATTRIBUTED),
    )
    return [name for name, flagged in checks if flagged]
