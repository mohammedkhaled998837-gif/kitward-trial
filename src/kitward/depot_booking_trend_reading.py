"""Depot booking trend reading: shared figures and depot flags.

The exact series arithmetic lives in ``scoped_trend_support``; this
module names the depot booking reading of it (bookings per day) and
keeps the deterministic reason flags beside one depot's entry. Pure
functions over month series; cohort loading and report assembly live
in ``depot_booking_trend``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kitward.depot_demand_trend import DIRECTIONS
from kitward.scoped_trend_support import exposure_trend_core, series_reason_flags

BOOKING_DIRECTIONS = tuple("no_bookings" if d == "no_demand" else d for d in DIRECTIONS)


def trend(
    bookings: list[int], exposure: list[int], fleet: list[int], labels: list[str]
) -> dict[str, Any]:
    core = exposure_trend_core(
        bookings, exposure, fleet, labels, scale=86400, empty_name="no_bookings"
    )
    return dict(
        mean_bookings_per_day=core["mean_rate"],
        slope_bookings_per_day_per_month=core["slope_rate"],
        slope_percent_of_mean=core["slope_percent_of_mean"],
        direction=core["direction"],
        active_months=core["active_months"],
        longest_active_streak=core["longest_active_streak"],
        longest_silent_streak=core["longest_silent_streak"],
        first_half_rate=core["first_half_rate"],
        second_half_rate=core["second_half_rate"],
        half_rate_change_percent=core["half_rate_change_percent"],
        first_half_share_percent=core["first_half_share_percent"],
        second_half_share_percent=core["second_half_share_percent"],
        share_shift_points=core["share_shift_points"],
        recent_momentum_percent=core["recent_momentum_percent"],
        coefficient_of_variation_percent=core["coefficient_of_variation_percent"],
        peak_month=core["peak_month"],
        peak_rate=core["peak_rate"],
        trough_month=core["trough_month"],
        trough_rate=core["trough_rate"],
        _exact_slope_share=core["_exact_slope_share"],
        _exact_share_shift=core["_exact_share_shift"],
    )


def reasons(entry: Mapping[str, Any]) -> list[str]:
    direction = str(entry["direction"])
    flags: list[str] = []
    if not entry["active"]:
        flags.append("inactive_depot")
    if direction == "no_bookings":
        flags.append("no_bookings")
        if int(entry["rentable_assets"]) == 0:
            flags.append("no_rentable_assets")
        return flags
    confirmation = entry["confirmation_rate_percent"]
    cancellation = entry["cancellation_rate_percent"]
    return flags + series_reason_flags(
        entry,
        growing_name="bookings_growing",
        declining_name="bookings_declining",
        after_sparse=(
            (confirmation is not None and confirmation < 50, "low_confirmation"),
            (cancellation is not None and cancellation >= 25, "high_cancellation"),
            (int(entry["rentable_assets"]) == 0, "no_rentable_assets"),
        ),
    )
