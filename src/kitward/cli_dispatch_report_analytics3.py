"""Analytics report dispatch, third half: forecast accuracy to budget.

Split from kitward.cli_dispatch_report_analytics2 at the
revenue-forecast-accuracy seam; called from there in place, so action
handling and exit statuses are unchanged. Trend reports from
asset-utilization-trend onwards live in
kitward.cli_dispatch_report_analytics4, delegated to below. Returns
None for actions it does not own. No business rules live here.
"""

from __future__ import annotations

import argparse

from kitward import (
    asset_lifecycle_cost,
    asset_profitability_trend,
    booking_quality,
    category_profitability,
    customer_concentration,
    customer_growth,
    customer_service_quality,
    customer_wallet,
    depot_capacity_utilization,
    depot_inventory,
    depot_profitability,
    depot_staffing,
    discount_effectiveness,
    fleet_renewal,
    kit_profitability,
    maintenance_budget,
    maintenance_effectiveness,
    revenue_forecast_accuracy,
    revenue_growth,
    working_capital_trend,
)
from kitward.cli_dispatch_ops import _json_mapping_file
from kitward.cli_dispatch_report_analytics4 import dispatch_report_analytics4
from kitward.cli_dispatch_report_support import Pair, Result, dispatch_pairs
from kitward.store import Store

_PAIRS: dict[tuple[str, ...], Pair] = {
    ("revenue-forecast-accuracy", "revenue-forecast-accuracy-rows"): (
        revenue_forecast_accuracy.forecast_accuracy_report,
        revenue_forecast_accuracy.forecast_accuracy_rows,
        "A horizon_weeks L",
    ),
    ("customer-concentration", "customer-concentration-rows"): (
        customer_concentration.customer_concentration_report,
        customer_concentration.customer_concentration_rows,
        "W L",
    ),
    ("maintenance-effectiveness", "maintenance-effectiveness-rows"): (
        maintenance_effectiveness.maintenance_effectiveness_report,
        maintenance_effectiveness.maintenance_effectiveness_rows,
        "W repeat_window_days D G L",
    ),
    ("booking-quality", "booking-quality-rows"): (
        booking_quality.booking_quality_report,
        booking_quality.booking_quality_rows,
        "W C D G L",
    ),
    ("depot-inventory", "depot-inventory-rows"): (
        depot_inventory.inventory_report,
        depot_inventory.inventory_rows,
        "A D G L",
    ),
    ("discount-effectiveness", "discount-effectiveness-rows"): (
        discount_effectiveness.discount_effectiveness_report,
        discount_effectiveness.discount_effectiveness_rows,
        "W C D G L",
    ),
    ("customer-service-quality", "customer-service-quality-rows"): (
        customer_service_quality.service_quality_report,
        customer_service_quality.service_quality_rows,
        "W L",
    ),
    ("fleet-renewal", "fleet-renewal-rows"): (
        fleet_renewal.renewal_report,
        fleet_renewal.renewal_rows,
        "A life_years horizon_years D G L",
    ),
    ("working-capital-trend", "working-capital-trend-rows"): (
        working_capital_trend.working_capital_trend_report,
        working_capital_trend.working_capital_trend_rows,
        "A months L",
    ),
    ("depot-capacity-utilization", "depot-capacity-utilization-rows"): (
        depot_capacity_utilization.capacity_utilization_report,
        depot_capacity_utilization.capacity_utilization_rows,
        lambda store, args: depot_capacity_utilization.capacity_utilization_report(
            store,
            args.starts_at,
            args.ends_at,
            _json_mapping_file(args.limits_file),
            depot_code=args.depot,
            category_code=args.category,
            limit=args.limit,
        ),
    ),
    ("asset-profitability-trend", "asset-profitability-trend-rows"): (
        asset_profitability_trend.asset_profitability_trend_report,
        asset_profitability_trend.asset_profitability_trend_rows,
        "W L",
    ),
    ("customer-growth", "customer-growth-rows"): (
        customer_growth.growth_report,
        customer_growth.growth_rows,
        "W L",
    ),
    ("depot-profitability", "depot-profitability-rows"): (
        depot_profitability.depot_profitability_report,
        depot_profitability.depot_profitability_rows,
        "W life_years L",
    ),
    ("kit-profitability", "kit-profitability-rows"): (
        kit_profitability.kit_profitability_report,
        kit_profitability.kit_profitability_rows,
        "W life_years K L",
    ),
    ("category-profitability", "category-profitability-rows"): (
        category_profitability.category_profitability_report,
        category_profitability.category_profitability_rows,
        "W life_years L",
    ),
    ("revenue-growth", "revenue-growth-rows"): (
        revenue_growth.revenue_growth_report,
        revenue_growth.revenue_growth_rows,
        "W L",
    ),
    ("asset-lifecycle-cost", "asset-lifecycle-cost-rows"): (
        asset_lifecycle_cost.lifecycle_cost_report,
        asset_lifecycle_cost.lifecycle_cost_rows,
        "A life_years D G L",
    ),
    ("customer-wallet", "customer-wallet-rows"): (
        customer_wallet.wallet_report,
        customer_wallet.wallet_rows,
        "A L",
    ),
    ("depot-staffing", "depot-staffing-rows"): (
        depot_staffing.staffing_report,
        depot_staffing.staffing_rows,
        "W D L",
    ),
    ("maintenance-budget", "maintenance-budget-rows"): (
        maintenance_budget.maintenance_budget_report,
        maintenance_budget.maintenance_budget_rows,
        lambda store, args: maintenance_budget.maintenance_budget_report(
            store,
            _json_mapping_file(args.budgets_file),
            args.starts_at,
            args.ends_at,
            as_of=args.at,
            limit=args.limit,
        ),
    ),
}


def dispatch_report_analytics3(store: Store, args: argparse.Namespace) -> Result | None:
    return dispatch_pairs(store, args, _PAIRS) or dispatch_report_analytics4(store, args)
