"""Analytics report dispatch, second half: funnel through depot growth.

Split from kitward.cli_dispatch_report_analytics at the booking-funnel
seam; called from there in place, so action handling and exit statuses
are unchanged. Actions from revenue-forecast-accuracy onwards live in
kitward.cli_dispatch_report_analytics3, delegated to below. Returns
None for actions it does not own. No business rules live here.
"""

from __future__ import annotations

import argparse

from kitward import (
    asset_ageing,
    asset_reliability,
    asset_utilization_gap,
    booking_funnel,
    capacity_planning,
    cash_conversion,
    cost_structure,
    customer_acquisition,
    customer_churn_risk,
    customer_payment_risk,
    demand_forecast,
    depot_growth,
    depot_load_balance,
    depot_throughput,
    fleet_availability,
    margin_analysis,
    price_realization,
    revenue_quality,
    seasonal_demand,
)
from kitward.cli_dispatch_report_analytics3 import dispatch_report_analytics3
from kitward.cli_dispatch_report_support import Result, dispatch_pairs, report_pairs
from kitward.store import Store

_PAIRS = report_pairs(
    (booking_funnel.funnel_report, booking_funnel.funnel_rows, "W C D G L"),
    (
        capacity_planning.capacity_planning_report,
        capacity_planning.capacity_rows,
        "A horizon_weeks D G L",
    ),
    (customer_acquisition.acquisition_report, customer_acquisition.acquisition_rows, "A L"),
    (asset_reliability.reliability_report, asset_reliability.reliability_rows, "W D G L"),
    (revenue_quality.revenue_quality_report, revenue_quality.revenue_quality_rows, "W A C L"),
    (depot_throughput.throughput_report, depot_throughput.throughput_rows, "W D L"),
    (
        demand_forecast.demand_forecast_report,
        demand_forecast.demand_forecast_rows,
        "A history_days horizon_days alpha_percent beta_percent G D L",
    ),
    (
        asset_utilization_gap.utilization_gap_report,
        asset_utilization_gap.utilization_gap_rows,
        "W target_utilization_percent D G L",
    ),
    (cash_conversion.cash_conversion_report, cash_conversion.cash_conversion_rows, "W L"),
    (depot_load_balance.load_balance_report, depot_load_balance.load_balance_rows, "W G L"),
    (seasonal_demand.seasonal_demand_report, seasonal_demand.seasonal_demand_rows, "W G D L"),
    (customer_churn_risk.churn_risk_report, customer_churn_risk.churn_risk_rows, "A window_days L"),
    (asset_ageing.ageing_report, asset_ageing.ageing_rows, "A stale_days D G L"),
    (
        margin_analysis.margin_analysis_report,
        margin_analysis.margin_rows,
        "W target_margin_percent L",
    ),
    (
        price_realization.price_realization_report,
        price_realization.price_realization_rows,
        "W C D G L",
    ),
    (customer_payment_risk.payment_risk_report, customer_payment_risk.payment_risk_rows, "A L"),
    (fleet_availability.fleet_availability_report, fleet_availability.availability_rows, "A D G L"),
    (cost_structure.cost_structure_report, cost_structure.cost_structure_rows, "W L"),
    (depot_growth.growth_report, depot_growth.growth_rows, "W L"),
)


def dispatch_report_analytics2(store: Store, args: argparse.Namespace) -> Result | None:
    return dispatch_pairs(store, args, _PAIRS) or dispatch_report_analytics3(store, args)
