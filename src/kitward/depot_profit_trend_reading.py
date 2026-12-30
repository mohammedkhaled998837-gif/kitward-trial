"""Depot profit trend reading: slope, walk and reason flags.

The exact money-series arithmetic lives in ``scoped_trend_support``;
this module names the depot operating-profit reading of it and keeps
the deterministic reason flags read off one shaped depot entry. Pure
functions over the monthly figures; no store access.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kitward.depot_profit_trend_cohort import UNATTRIBUTED as _UNATTRIBUTED
from kitward.depot_profit_trend_support import change_percent as _change_percent
from kitward.scoped_trend_support import money_trend_fn, money_walk_fn

__all__ = ["DIRECTIONS", "reasons", "trend", "walk"]

DIRECTIONS = ("improving", "stable", "declining", "insufficient_data")


trend = money_trend_fn(
    "operating_profit",
    "charge_count maintenance_order_count writeoff_count",
    streak_mode="trailing",
    volatility_mode="float",
    momentum_percent=_change_percent,
    half_detail=True,
    sign_counts="tail",
)
walk = money_walk_fn("operating_profit", _change_percent)


def reasons(entry: Mapping[str, Any]) -> list[str]:
    gross, net = int(entry["gross_revenue_cents"]), int(entry["net_revenue_cents"])
    share_change, coefficient = (
        entry["share_change_points"],
        entry["coefficient_of_variation_percent"],
    )
    checks = (
        ("declining", entry["direction"] == "declining"),
        ("loss_making", int(entry["operating_profit_cents"]) < 0),
        ("no_revenue", not entry["charge_count"]),
        ("credits_high", gross > 0 and int(entry["credits_cents"]) * 10 > gross),
        ("maintenance_high", net > 0 and int(entry["maintenance_cents"]) * 2 > net),
        ("writeoffs_present", bool(entry["writeoff_count"])),
        ("share_falling", share_change is not None and share_change < -5),
        ("volatile", coefficient is not None and coefficient > 50),
        ("inactive_depot", not entry["active"] and entry["depot_code"] != _UNATTRIBUTED),
    )
    return [name for name, flagged in checks if flagged]
