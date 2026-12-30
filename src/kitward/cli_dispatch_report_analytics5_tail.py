"""Analytics report dispatch, fifth half tail: damage trend reports.

Split from kitward.cli_dispatch_report_analytics5 at the
asset-damage-trend seam; called from there in place, so action
handling and exit statuses are unchanged. Charge trend reports live
in kitward.cli_dispatch_report_analytics6, delegated to below.
Returns None for actions it does not own. No business rules live
here.
"""

from __future__ import annotations

import argparse

from kitward import (
    asset_damage_trend,
    asset_maintenance_trend,
    asset_payment_trend,
    category_damage_trend,
    category_maintenance_trend,
    category_payment_trend,
    customer_damage_trend,
    customer_maintenance_trend,
    customer_payment_trend,
    depot_damage_trend,
    depot_maintenance_trend,
    depot_payment_trend,
    kit_damage_trend,
    kit_maintenance_trend,
    kit_payment_trend,
)
from kitward.cli_dispatch_report_analytics6 import dispatch_report_analytics6
from kitward.cli_dispatch_report_support import Pair, Result, dispatch_pairs
from kitward.store import Store

_PAIRS: dict[tuple[str, ...], Pair] = {
    ("asset-damage-trend", "asset-damage-trend-rows"): (
        asset_damage_trend.asset_damage_trend_report,
        asset_damage_trend.asset_damage_trend_rows,
        "W D G L",
    ),
    ("customer-damage-trend", "customer-damage-trend-rows"): (
        customer_damage_trend.customer_damage_trend_report,
        customer_damage_trend.customer_damage_trend_rows,
        "W C D G L",
    ),
    ("depot-damage-trend", "depot-damage-trend-rows"): (
        depot_damage_trend.depot_damage_trend_report,
        depot_damage_trend.depot_damage_trend_rows,
        "W G L",
    ),
    ("kit-damage-trend", "kit-damage-trend-rows"): (
        kit_damage_trend.kit_damage_trend_report,
        kit_damage_trend.kit_damage_trend_rows,
        "W K L",
    ),
    ("category-damage-trend", "category-damage-trend-rows"): (
        category_damage_trend.category_damage_trend_report,
        category_damage_trend.category_damage_trend_rows,
        "W D L",
    ),
    ("asset-maintenance-trend", "asset-maintenance-trend-rows"): (
        asset_maintenance_trend.asset_maintenance_trend_report,
        asset_maintenance_trend.asset_maintenance_trend_rows,
        "W D G L",
    ),
    ("depot-maintenance-trend", "depot-maintenance-trend-rows"): (
        depot_maintenance_trend.depot_maintenance_trend_report,
        depot_maintenance_trend.depot_maintenance_trend_rows,
        "W G L",
    ),
    ("customer-maintenance-trend", "customer-maintenance-trend-rows"): (
        customer_maintenance_trend.customer_maintenance_trend_report,
        customer_maintenance_trend.customer_maintenance_trend_rows,
        "W C D G L",
    ),
    ("kit-maintenance-trend", "kit-maintenance-trend-rows"): (
        kit_maintenance_trend.kit_maintenance_trend_report,
        kit_maintenance_trend.kit_maintenance_trend_rows,
        "W K L",
    ),
    ("category-maintenance-trend", "category-maintenance-trend-rows"): (
        category_maintenance_trend.category_maintenance_trend_report,
        category_maintenance_trend.category_maintenance_trend_rows,
        "W D L",
    ),
    ("asset-payment-trend", "asset-payment-trend-rows"): (
        asset_payment_trend.asset_payment_trend_report,
        asset_payment_trend.asset_payment_trend_rows,
        "W D G L",
    ),
    ("customer-payment-trend", "customer-payment-trend-rows"): (
        customer_payment_trend.customer_payment_trend_report,
        customer_payment_trend.customer_payment_trend_rows,
        "W C D G L",
    ),
    ("depot-payment-trend", "depot-payment-trend-rows"): (
        depot_payment_trend.depot_payment_trend_report,
        depot_payment_trend.depot_payment_trend_rows,
        "W D G L",
    ),
    ("category-payment-trend", "category-payment-trend-rows"): (
        category_payment_trend.category_payment_trend_report,
        category_payment_trend.category_payment_trend_rows,
        "W G D L",
    ),
    ("kit-payment-trend", "kit-payment-trend-rows"): (
        kit_payment_trend.kit_payment_trend_report,
        kit_payment_trend.kit_payment_trend_rows,
        "W K L",
    ),
}


def dispatch_report_analytics5_tail(store: Store, args: argparse.Namespace) -> Result | None:
    return dispatch_pairs(store, args, _PAIRS) or dispatch_report_analytics6(store, args)
