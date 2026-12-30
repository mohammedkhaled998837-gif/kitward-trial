"""Analytics report dispatch, sixth half: charge trend reports.

Split from kitward.cli_dispatch_report_analytics5 at the
asset-charge-trend seam; called from there in place, so action
handling and exit statuses are unchanged. Invoice trend reports live
in kitward.cli_dispatch_report_analytics7, delegated to below.
Returns None for actions it does not own. No business rules live
here.
"""

from __future__ import annotations

import argparse

from kitward import (
    asset_balance_trend,
    asset_charge_trend,
    asset_deposit_trend,
    category_balance_trend,
    category_charge_trend,
    category_deposit_trend,
    customer_balance_trend,
    customer_charge_trend,
    customer_deposit_trend,
    depot_balance_trend,
    depot_charge_trend,
    depot_deposit_trend,
    kit_balance_trend,
    kit_charge_trend,
    kit_deposit_trend,
)
from kitward.cli_dispatch_report_analytics7 import dispatch_report_analytics7
from kitward.cli_dispatch_report_support import Pair, Result, dispatch_pairs
from kitward.store import Store

_PAIRS: dict[tuple[str, ...], Pair] = {
    ("asset-charge-trend", "asset-charge-trend-rows"): (
        asset_charge_trend.asset_charge_trend_report,
        asset_charge_trend.asset_charge_trend_rows,
        "W D G L",
    ),
    ("customer-charge-trend", "customer-charge-trend-rows"): (
        customer_charge_trend.customer_charge_trend_report,
        customer_charge_trend.customer_charge_trend_rows,
        "W C D G L",
    ),
    ("kit-charge-trend", "kit-charge-trend-rows"): (
        kit_charge_trend.kit_charge_trend_report,
        kit_charge_trend.kit_charge_trend_rows,
        "W K L",
    ),
    ("depot-charge-trend", "depot-charge-trend-rows"): (
        depot_charge_trend.depot_charge_trend_report,
        depot_charge_trend.depot_charge_trend_rows,
        "W D G L",
    ),
    ("category-charge-trend", "category-charge-trend-rows"): (
        category_charge_trend.category_charge_trend_report,
        category_charge_trend.category_charge_trend_rows,
        "W G D L",
    ),
    ("depot-deposit-trend", "depot-deposit-trend-rows"): (
        depot_deposit_trend.depot_deposit_trend_report,
        depot_deposit_trend.depot_deposit_trend_rows,
        "W D G L",
    ),
    ("customer-deposit-trend", "customer-deposit-trend-rows"): (
        customer_deposit_trend.customer_deposit_trend_report,
        customer_deposit_trend.customer_deposit_trend_rows,
        "W C D G L",
    ),
    ("asset-deposit-trend", "asset-deposit-trend-rows"): (
        asset_deposit_trend.asset_deposit_trend_report,
        asset_deposit_trend.asset_deposit_trend_rows,
        "W D G L",
    ),
    ("category-deposit-trend", "category-deposit-trend-rows"): (
        category_deposit_trend.category_deposit_trend_report,
        category_deposit_trend.category_deposit_trend_rows,
        "W G D L",
    ),
    ("customer-balance-trend", "customer-balance-trend-rows"): (
        customer_balance_trend.customer_balance_trend_report,
        customer_balance_trend.customer_balance_trend_rows,
        "W C L",
    ),
    ("kit-deposit-trend", "kit-deposit-trend-rows"): (
        kit_deposit_trend.kit_deposit_trend_report,
        kit_deposit_trend.kit_deposit_trend_rows,
        "W K L",
    ),
    ("asset-balance-trend", "asset-balance-trend-rows"): (
        asset_balance_trend.asset_balance_trend_report,
        asset_balance_trend.asset_balance_trend_rows,
        "W D G L",
    ),
    ("depot-balance-trend", "depot-balance-trend-rows"): (
        depot_balance_trend.depot_balance_trend_report,
        depot_balance_trend.depot_balance_trend_rows,
        "W D G L",
    ),
    ("kit-balance-trend", "kit-balance-trend-rows"): (
        kit_balance_trend.kit_balance_trend_report,
        kit_balance_trend.kit_balance_trend_rows,
        "W K L",
    ),
    ("category-balance-trend", "category-balance-trend-rows"): (
        category_balance_trend.category_balance_trend_report,
        category_balance_trend.category_balance_trend_rows,
        "W G D L",
    ),
}


def dispatch_report_analytics6(store: Store, args: argparse.Namespace) -> Result | None:
    return dispatch_pairs(store, args, _PAIRS) or dispatch_report_analytics7(store, args)
