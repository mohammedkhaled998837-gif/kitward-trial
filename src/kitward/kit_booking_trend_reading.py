"""Trend reading for the kit booking trend report.

The exact series arithmetic lives in ``scoped_trend_support``; this
module names the kit booking reading of it. Rates are bookings per
thirty days of exposure, so February and partial edge months are not
punished; direction compares the exact slope with the
exposure-weighted mean rate.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kitward.scoped_trend_support import (
    exposure_trend_core,
    series_direction_fn,
    series_reason_flags,
)

DIRECTIONS = (
    "strong_growth",
    "growing",
    "stable",
    "declining",
    "strong_decline",
    "insufficient_data",
    "no_bookings",
)
MONTH_SECONDS = 30 * 86400


direction = series_direction_fn("no_bookings")


def trend(
    counts: list[int], exposure: list[int], fleet: list[int], labels: list[str]
) -> dict[str, Any]:
    """Slope, direction, halves, momentum and volatility for one series."""
    core = exposure_trend_core(
        counts, exposure, fleet, labels, scale=MONTH_SECONDS, empty_name="no_bookings"
    )
    return {
        "bookings": core["total"],
        "mean_rate_per_month": core["mean_rate"],
        "slope_rate_per_month": core["slope_rate"],
        "intercept_rate": core["intercept_rate"],
        "slope_percent_of_mean": core["slope_percent_of_mean"],
        "direction": core["direction"],
        "active_months": core["active_months"],
        "longest_active_streak": core["longest_active_streak"],
        "longest_silent_streak": core["longest_silent_streak"],
        "first_half_rate": core["first_half_rate"],
        "second_half_rate": core["second_half_rate"],
        "half_rate_change_percent": core["half_rate_change_percent"],
        "first_half_share_percent": core["first_half_share_percent"],
        "second_half_share_percent": core["second_half_share_percent"],
        "share_shift_points": core["share_shift_points"],
        "recent_momentum_percent": core["recent_momentum_percent"],
        "volatility_rate": core["volatility_rate"],
        "coefficient_of_variation_percent": core["coefficient_of_variation_percent"],
        "peak_month": core["peak_month"],
        "peak_rate": core["peak_rate"],
        "trough_month": core["trough_month"],
        "trough_rate": core["trough_rate"],
        "_exact_slope_share": core["_exact_slope_share"],
        "_exact_share_shift": core["_exact_share_shift"],
    }


def reasons(entry: Mapping[str, Any]) -> list[str]:
    """Deterministic flags beside one kit's trend figures."""
    if entry["empty"]:
        return ["empty"]
    direction_name = str(entry["direction"])
    if direction_name == "no_bookings":
        return ["no_bookings"]
    conversion = entry["conversion_percent"]
    cancellation = entry["cancellation_percent"]
    return series_reason_flags(
        entry,
        growing_name="bookings_growing",
        declining_name="bookings_declining",
        after_sparse=(
            (int(entry["whole_kit_bookings"]) == 0, "never_whole"),
            (conversion is not None and conversion < 50, "low_conversion"),
            (cancellation is not None and cancellation >= 25, "high_cancellation"),
            (bool(entry["has_unrentable_component"]), "unrentable_component"),
        ),
    )
