"""Depot discount trend reading: slope, decoration and flags.

The monthly series each depot report builds is read here: the
least-squares trend over monthly net discount, the cumulative /
change / depth decoration of each month, and the deterministic
reason flags. Pure functions over the shaped month and entry
mappings; loading lives in ``depot_discount_trend_cohort`` and
report assembly in ``depot_discount_trend``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kitward.asset_charge_trend import _trend as _series_trend
from kitward.scoped_trend_support import money_decorate_fn, money_reasons, renamed_trend_fn

DIRECTIONS = ("growing", "stable", "declining", "insufficient_data")


# Slope, direction, momentum and streaks for monthly net discount.
trend = renamed_trend_fn("discount_cents", "reservation_count", "discount", _series_trend)


# Cumulative discount, change, depth and trailing average.
decorate = money_decorate_fn(
    "discount",
    (
        ("discount_percent", None, "list_cents"),
        ("gross_discount_percent", "gross_discount_cents", "list_cents"),
        ("discounted_share_percent", "discounted_count", "reservation_count"),
        ("average_discount_cents", None, "reservation_count"),
        ("discount_per_line_day_cents", None, "line_days"),
    ),
)


def reasons(entry: Mapping[str, Any]) -> list[str]:
    """Deterministic flags, in a fixed order, from exact figures."""
    bands = entry["band_counts"]
    return money_reasons(
        entry,
        ("discount_growing", "discount_declining", "reservation_count", "no_bookings"),
        (bool(bands["extreme"]), "extreme_discounts_present"),
        (bool(bands["deep"]), "deep_discounts_present"),
        (bool(entry["premium_count"]), "premium_present"),
        (bool(entry["no_list_count"]), "no_list_present"),
        (not entry["active"] and bool(entry["reservation_count"]), "inactive_depot_bookings"),
        (not entry["registered_asset_count"], "empty_depot"),
    )
