"""Analytics report dispatch: concentration, age, cancellations, kits.

Split from kitward.cli_dispatch_backoffice.dispatch_report at the
analytics-report seam; called from there in place, so action handling
and exit statuses are unchanged. Returns None for actions it does not
own. No business rules live here. Later analytics reports live in
kitward.cli_dispatch_report_analytics2, delegated to below.
"""

from __future__ import annotations

import argparse

from kitward import (
    asset_age_profile,
    asset_health_index,
    asset_turnover,
    booking_cancellation,
    customer_retention,
    customer_segments,
    customer_value_matrix,
    demand_patterns,
    depot_efficiency,
    fleet_mix,
    kit_utilization,
    maintenance_roi,
    payment_behaviour,
    price_optimization,
    profit_waterfall,
    rental_profitability,
    revenue_concentration,
    service_compliance,
    working_capital,
)
from kitward.cli_dispatch_report_analytics2 import dispatch_report_analytics2
from kitward.cli_dispatch_report_support import Result, dispatch_pairs, report_pairs
from kitward.store import Store

_PAIRS = report_pairs(
    (revenue_concentration.concentration_report, revenue_concentration.concentration_rows, "W L"),
    (asset_age_profile.age_profile, asset_age_profile.age_rows, "A D G life_years L"),
    (
        ("booking-cancellations", "booking-cancellation-rows"),
        booking_cancellation.cancellation_report,
        booking_cancellation.cancellation_rows,
        "W C D G",
    ),
    (kit_utilization.kit_utilization_report, kit_utilization.kit_utilization_rows, "W K L"),
    (payment_behaviour.payment_behaviour_report, payment_behaviour.payment_behaviour_rows, "W C L"),
    (
        ("customer-segments", "customer-segment-rows"),
        customer_segments.segment_report,
        customer_segments.segment_rows,
        "A L",
    ),
    (
        ("asset-health", "asset-health-rows"),
        asset_health_index.health_report,
        asset_health_index.health_rows,
        "A window_days life_years D G L",
    ),
    (
        ("demand-patterns", "demand-pattern-rows"),
        demand_patterns.demand_pattern_report,
        demand_patterns.demand_pattern_rows,
        "W G D",
    ),
    (profit_waterfall.profit_waterfall, profit_waterfall.waterfall_rows, "W"),
    (
        service_compliance.service_compliance_report,
        service_compliance.compliance_rows,
        "A grace_days D G L",
    ),
    (
        price_optimization.price_optimization_report,
        price_optimization.price_optimization_rows,
        "window_days elasticity_window_days max_change_percent A D G L",
    ),
    (customer_retention.retention_report, customer_retention.retention_rows, "A L"),
    (fleet_mix.fleet_mix_report, fleet_mix.mix_rows, "W D target_utilization_percent L"),
    (
        working_capital.working_capital_report,
        working_capital.working_capital_rows,
        "A trailing_days months L",
    ),
    (depot_efficiency.efficiency_report, depot_efficiency.efficiency_rows, "W L"),
    (
        rental_profitability.rental_profitability_report,
        rental_profitability.profitability_rows,
        "W life_years C D status L",
    ),
    (asset_turnover.asset_turnover_report, asset_turnover.turnover_rows, "W D G L"),
    (customer_value_matrix.value_matrix_report, customer_value_matrix.value_matrix_rows, "A L"),
    (maintenance_roi.maintenance_roi_report, maintenance_roi.maintenance_roi_rows, "W D G L"),
)


def dispatch_report_analytics(store: Store, args: argparse.Namespace) -> Result | None:
    return dispatch_pairs(store, args, _PAIRS) or dispatch_report_analytics2(store, args)
