"""Analytics report dispatch, fourth half: trend reports.

Split from kitward.cli_dispatch_report_analytics3 at the
asset-utilization-trend seam; called from there in place, so action
handling and exit statuses are unchanged. Returns None for actions it
does not own. No business rules live here.
"""

from __future__ import annotations

import argparse

from kitward import (
    asset_demand_trend,
    asset_profit_trend,
    asset_revenue_trend,
    asset_utilization_trend2,
    category_demand_trend,
    category_profit_trend,
    category_revenue_trend,
    category_utilization_trend,
    customer_demand_trend,
    customer_lifetime_trend,
    customer_profit_trend,
    customer_revenue_trend,
    depot_demand_trend,
    depot_profit_trend,
    depot_revenue_trend,
    depot_utilization_trend,
    kit_demand_trend,
    kit_profit_trend,
    kit_revenue_trend,
    kit_utilization_trend,
)
from kitward.cli_dispatch_report_analytics5 import dispatch_report_analytics5
from kitward.cli_dispatch_report_support import Pair, Result, dispatch_pairs
from kitward.store import Store

_PAIRS: dict[tuple[str, ...], Pair] = {
    ("asset-utilization-trend", "asset-utilization-trend-rows"): (
        asset_utilization_trend2.monthly_utilization_trend_report,
        asset_utilization_trend2.monthly_utilization_trend_rows,
        "W D G L",
    ),
    ("customer-lifetime-trend", "customer-lifetime-trend-rows"): (
        customer_lifetime_trend.lifetime_trend_report,
        customer_lifetime_trend.lifetime_trend_rows,
        "W C L",
    ),
    ("depot-revenue-trend", "depot-revenue-trend-rows"): (
        depot_revenue_trend.depot_revenue_trend_report,
        depot_revenue_trend.depot_revenue_trend_rows,
        "W D L",
    ),
    ("kit-utilization-trend", "kit-utilization-trend-rows"): (
        kit_utilization_trend.kit_utilization_trend_report,
        kit_utilization_trend.kit_utilization_trend_rows,
        "A K L",
    ),
    ("category-demand-trend", "category-demand-trend-rows"): (
        category_demand_trend.category_demand_trend_report,
        category_demand_trend.category_demand_trend_rows,
        "W D L",
    ),
    ("asset-revenue-trend", "asset-revenue-trend-rows"): (
        asset_revenue_trend.asset_revenue_trend_report,
        asset_revenue_trend.asset_revenue_trend_rows,
        "W D G L",
    ),
    ("customer-revenue-trend", "customer-revenue-trend-rows"): (
        customer_revenue_trend.revenue_trend_report,
        customer_revenue_trend.revenue_trend_rows,
        "W C L",
    ),
    ("depot-utilization-trend", "depot-utilization-trend-rows"): (
        depot_utilization_trend.depot_utilization_trend_report,
        depot_utilization_trend.depot_utilization_trend_rows,
        "W D G L",
    ),
    ("kit-revenue-trend", "kit-revenue-trend-rows"): (
        kit_revenue_trend.kit_revenue_trend_report,
        kit_revenue_trend.kit_revenue_trend_rows,
        "W K L",
    ),
    ("category-revenue-trend", "category-revenue-trend-rows"): (
        category_revenue_trend.category_revenue_trend_report,
        category_revenue_trend.category_revenue_trend_rows,
        "W G L",
    ),
    ("asset-profit-trend", "asset-profit-trend-rows"): (
        asset_profit_trend.asset_profit_trend_report,
        asset_profit_trend.asset_profit_trend_rows,
        "W life_years D G L",
    ),
    ("customer-profit-trend", "customer-profit-trend-rows"): (
        customer_profit_trend.customer_profit_trend_report,
        customer_profit_trend.customer_profit_trend_rows,
        "W life_years C L",
    ),
    ("depot-profit-trend", "depot-profit-trend-rows"): (
        depot_profit_trend.depot_profit_trend_report,
        depot_profit_trend.depot_profit_trend_rows,
        "W D L",
    ),
    ("kit-profit-trend", "kit-profit-trend-rows"): (
        kit_profit_trend.kit_profit_trend_report,
        kit_profit_trend.kit_profit_trend_rows,
        "W life_years K L",
    ),
    ("category-profit-trend", "category-profit-trend-rows"): (
        category_profit_trend.category_profit_trend_report,
        category_profit_trend.category_profit_trend_rows,
        "W life_years G L",
    ),
    ("asset-demand-trend", "asset-demand-trend-rows"): (
        asset_demand_trend.asset_demand_trend_report,
        asset_demand_trend.asset_demand_trend_rows,
        "W D G L",
    ),
    ("customer-demand-trend", "customer-demand-trend-rows"): (
        customer_demand_trend.customer_demand_trend_report,
        customer_demand_trend.customer_demand_trend_rows,
        "W C D G L",
    ),
    ("depot-demand-trend", "depot-demand-trend-rows"): (
        depot_demand_trend.depot_demand_trend_report,
        depot_demand_trend.depot_demand_trend_rows,
        "W G L",
    ),
    ("kit-demand-trend", "kit-demand-trend-rows"): (
        kit_demand_trend.kit_demand_trend_report,
        kit_demand_trend.kit_demand_trend_rows,
        "W K L",
    ),
    ("category-utilization-trend", "category-utilization-trend-rows"): (
        category_utilization_trend.category_utilization_trend_report,
        category_utilization_trend.category_utilization_trend_rows,
        "W G D L",
    ),
}


def dispatch_report_analytics4(store: Store, args: argparse.Namespace) -> Result | None:
    return dispatch_pairs(store, args, _PAIRS) or dispatch_report_analytics5(store, args)
