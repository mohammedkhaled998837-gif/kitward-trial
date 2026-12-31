"""Analytics report dispatch, third half: forecast accuracy to budget.

Split from kitward.cli_dispatch_report_analytics2 at the
revenue-forecast-accuracy seam; called from there in place, so action
handling and exit statuses are unchanged. Returns None for actions
it does not own. No business rules live here.
"""

from __future__ import annotations

import argparse

from kitward import (
    asset_lifecycle_cost,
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
)
from kitward.cli_dispatch_report_support import Result, dispatch_pairs, report_pairs
from kitward.store import Store

_PAIRS = report_pairs(
    (
        revenue_forecast_accuracy.forecast_accuracy_report,
        revenue_forecast_accuracy.forecast_accuracy_rows,
        "A horizon_weeks L",
    ),
    (
        customer_concentration.customer_concentration_report,
        customer_concentration.customer_concentration_rows,
        "W L",
    ),
    (
        maintenance_effectiveness.maintenance_effectiveness_report,
        maintenance_effectiveness.maintenance_effectiveness_rows,
        "W repeat_window_days D G L",
    ),
    (booking_quality.booking_quality_report, booking_quality.booking_quality_rows, "W C D G L"),
    (depot_inventory.inventory_report, depot_inventory.inventory_rows, "A D G L"),
    (
        discount_effectiveness.discount_effectiveness_report,
        discount_effectiveness.discount_effectiveness_rows,
        "W C D G L",
    ),
    (
        customer_service_quality.service_quality_report,
        customer_service_quality.service_quality_rows,
        "W L",
    ),
    (fleet_renewal.renewal_report, fleet_renewal.renewal_rows, "A life_years horizon_years D G L"),
    (
        depot_capacity_utilization.capacity_utilization_report,
        depot_capacity_utilization.capacity_utilization_rows,
        "W +limits_file D G L",
    ),
    (customer_growth.growth_report, customer_growth.growth_rows, "W L"),
    (
        depot_profitability.depot_profitability_report,
        depot_profitability.depot_profitability_rows,
        "W life_years L",
    ),
    (
        kit_profitability.kit_profitability_report,
        kit_profitability.kit_profitability_rows,
        "W life_years K L",
    ),
    (
        category_profitability.category_profitability_report,
        category_profitability.category_profitability_rows,
        "W life_years L",
    ),
    (revenue_growth.revenue_growth_report, revenue_growth.revenue_growth_rows, "W L"),
    (
        asset_lifecycle_cost.lifecycle_cost_report,
        asset_lifecycle_cost.lifecycle_cost_rows,
        "A life_years D G L",
    ),
    (customer_wallet.wallet_report, customer_wallet.wallet_rows, "A L"),
    (depot_staffing.staffing_report, depot_staffing.staffing_rows, "W D L"),
    (
        maintenance_budget.maintenance_budget_report,
        maintenance_budget.maintenance_budget_rows,
        "+budgets_file W A L",
    ),
)


def dispatch_report_analytics3(store: Store, args: argparse.Namespace) -> Result | None:
    return dispatch_pairs(store, args, _PAIRS)
