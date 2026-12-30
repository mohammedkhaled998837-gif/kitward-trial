"""Customer discount trend reading: trend, decoration and reason flags."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kitward.asset_charge_trend import _trend as _series_trend
from kitward.scoped_trend_support import money_decorate_fn, money_reasons, renamed_trend_fn

DIRECTIONS = ("growing", "stable", "declining", "insufficient_data")

__all__ = ["DIRECTIONS", "decorate", "reasons", "trend"]


# Slope, direction, momentum and streaks for monthly gross discount.
trend = renamed_trend_fn(
    "gross_discount_cents", "reservation_count", "gross_discount", _series_trend
)


# Cumulative discount, change, rates and trailing average per month.
decorate = money_decorate_fn(
    "gross_discount",
    (
        ("net_discount_percent", "net_discount_cents", "list_cents"),
        ("gross_discount_percent", None, "list_cents"),
        ("uplift_percent", "gross_uplift_cents", "list_cents"),
        ("conversion_percent", "ever_confirmed_count", "reservation_count"),
        ("average_gross_discount_per_discounted_cents", None, "discounted_count"),
    ),
)


def reasons(entry: Mapping[str, Any]) -> list[str]:
    """Deterministic flags, in a fixed order, from exact figures."""
    bands = {str(row["band"]): int(row["reservation_count"]) for row in entry["by_band"]}
    return money_reasons(
        entry,
        ("discount_growing", "discount_declining", "reservation_count", "no_reservations"),
        (bool(bands["extreme"]), "extreme_discounts_present"),
        (bool(bands["deep"]), "deep_discounts_present"),
        (bool(entry["premium_count"]), "premium_present"),
        (bool(entry["no_list_count"]), "no_list_present"),
        (
            bool(entry["reservation_count"]) and not entry["gross_discount_cents"],
            "never_discounted",
        ),
        (bool(entry["blocked"]) and bool(entry["reservation_count"]), "blocked_customer"),
    )
