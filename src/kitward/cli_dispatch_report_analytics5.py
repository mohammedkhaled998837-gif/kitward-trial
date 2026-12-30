"""Analytics report dispatch, fifth half: booking trend reports.

Split from kitward.cli_dispatch_report_analytics4 at the
asset-booking-trend seam; called from there in place, so action
handling and exit statuses are unchanged. Damage trend reports live
in kitward.cli_dispatch_report_analytics5_tail, delegated to below.
Returns None for actions it does not own. No business rules live
here.
"""

from __future__ import annotations

import argparse

from kitward import (
    asset_booking_trend,
    asset_cancellation_trend,
    asset_late_trend,
    category_booking_trend,
    category_cancellation_trend,
    category_late_trend,
    customer_booking_trend,
    customer_cancellation_trend,
    customer_late_trend,
    depot_booking_trend,
    depot_cancellation_trend,
    depot_late_trend,
    kit_booking_trend,
    kit_cancellation_trend,
    kit_late_trend,
)
from kitward.cli_dispatch_report_analytics5_tail import (
    dispatch_report_analytics5_tail,
)
from kitward.cli_dispatch_report_support import Pair, Result, dispatch_pairs
from kitward.store import Store

_PAIRS: dict[tuple[str, ...], Pair] = {
    ("asset-booking-trend", "asset-booking-trend-rows"): (
        asset_booking_trend.asset_booking_trend_report,
        asset_booking_trend.asset_booking_trend_rows,
        "W D G L",
    ),
    ("customer-booking-trend", "customer-booking-trend-rows"): (
        customer_booking_trend.customer_booking_trend_report,
        customer_booking_trend.customer_booking_trend_rows,
        "W C D G L",
    ),
    ("depot-booking-trend", "depot-booking-trend-rows"): (
        depot_booking_trend.depot_booking_trend_report,
        depot_booking_trend.depot_booking_trend_rows,
        "W G L",
    ),
    ("kit-booking-trend", "kit-booking-trend-rows"): (
        kit_booking_trend.kit_booking_trend_report,
        kit_booking_trend.kit_booking_trend_rows,
        "W K L",
    ),
    ("category-booking-trend", "category-booking-trend-rows"): (
        category_booking_trend.category_booking_trend_report,
        category_booking_trend.category_booking_trend_rows,
        "W D L",
    ),
    ("asset-cancellation-trend", "asset-cancellation-trend-rows"): (
        asset_cancellation_trend.asset_cancellation_trend_report,
        asset_cancellation_trend.asset_cancellation_trend_rows,
        "W D G L",
    ),
    ("customer-cancellation-trend", "customer-cancellation-trend-rows"): (
        customer_cancellation_trend.customer_cancellation_trend_report,
        customer_cancellation_trend.customer_cancellation_trend_rows,
        "W C D G L",
    ),
    ("depot-cancellation-trend", "depot-cancellation-trend-rows"): (
        depot_cancellation_trend.depot_cancellation_trend_report,
        depot_cancellation_trend.depot_cancellation_trend_rows,
        "W G L",
    ),
    ("kit-cancellation-trend", "kit-cancellation-trend-rows"): (
        kit_cancellation_trend.kit_cancellation_trend_report,
        kit_cancellation_trend.kit_cancellation_trend_rows,
        "W K L",
    ),
    ("category-cancellation-trend", "category-cancellation-trend-rows"): (
        category_cancellation_trend.category_cancellation_trend_report,
        category_cancellation_trend.category_cancellation_trend_rows,
        "W D L",
    ),
    ("asset-late-trend", "asset-late-trend-rows"): (
        asset_late_trend.asset_late_trend_report,
        asset_late_trend.asset_late_trend_rows,
        "W D G L",
    ),
    ("customer-late-trend", "customer-late-trend-rows"): (
        customer_late_trend.customer_late_trend_report,
        customer_late_trend.customer_late_trend_rows,
        "W C D G L",
    ),
    ("depot-late-trend", "depot-late-trend-rows"): (
        depot_late_trend.depot_late_trend_report,
        depot_late_trend.depot_late_trend_rows,
        "W G L",
    ),
    ("kit-late-trend", "kit-late-trend-rows"): (
        kit_late_trend.kit_late_trend_report,
        kit_late_trend.kit_late_trend_rows,
        "W K L",
    ),
    ("category-late-trend", "category-late-trend-rows"): (
        category_late_trend.category_late_trend_report,
        category_late_trend.category_late_trend_rows,
        "W D L",
    ),
}


def dispatch_report_analytics5(store: Store, args: argparse.Namespace) -> Result | None:
    return dispatch_pairs(store, args, _PAIRS) or dispatch_report_analytics5_tail(store, args)
