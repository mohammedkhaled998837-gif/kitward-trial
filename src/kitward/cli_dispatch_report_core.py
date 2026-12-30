"""Core report dispatch: utilization, revenue, forecasts, rankings.

Split from kitward.cli_dispatch_backoffice.dispatch_report at the
core-report seam; called from there first, in place, so action
handling and exit statuses are unchanged. Returns None for actions it
does not own. No business rules live here.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from datetime import datetime
from typing import Any

from kitward import (
    asset_downtime,
    asset_reports,
    asset_roi_ranking,
    calendar_report,
    cash_flow,
    customer_churn,
    customer_credit_score,
    customer_lifetime,
    damage_analytics,
    depot_benchmark,
    depot_capacity,
    depreciation,
    forecast,
    late_return_analytics,
    ledger_reports,
    maintenance_backlog,
    meter_log,
    occupancy_forecast,
    price_elasticity,
    reports,
    seasonality,
    tax_reports,
)
from kitward.cli_dispatch_ops import _json_mapping_file
from kitward.cli_dispatch_report_support import Pair, Result, action_of, dispatch_pairs, same_rows
from kitward.store import Store

Now = Callable[[], datetime]


def _capacity(store: Store, args: argparse.Namespace) -> Any:
    return depot_capacity.capacity_report(store, _json_mapping_file(args.limits_file))


_PAIRS: dict[tuple[str, ...], Pair] = {
    ("utilization",): (reports.utilization, same_rows, "W"),
    ("revenue",): (reports.revenue, same_rows, "W"),
    ("balances",): (reports.customer_balances, same_rows, "only_outstanding=outstanding"),
    ("depot-profit",): (reports.depot_profit, same_rows, "W"),
    ("statement",): (
        ledger_reports.customer_statement,
        same_rows,
        "@customer starts_at ends_at",
    ),
    ("asset-roi",): (asset_reports.asset_roi, same_rows, "@asset"),
    ("depreciation",): (
        depreciation.schedule,
        same_rows,
        "@asset @method @life_years @salvage_percent as_of",
    ),
    ("book-value",): (
        depreciation.book_value,
        same_rows,
        "@asset @method @life_years @salvage_percent as_of",
    ),
    ("fleet-valuation",): (
        depreciation.fleet_valuation,
        same_rows,
        "@method @life_years @salvage_percent as_of",
    ),
    ("calendar",): (calendar_report.asset_calendar, same_rows, "@asset W"),
    ("occupancy",): (calendar_report.depot_occupancy, same_rows, "@depot W"),
    ("fleet-calendar",): (calendar_report.fleet_calendar, same_rows, "W"),
    ("tax", "tax-rows"): (tax_reports.tax_summary, tax_reports.tax_csv_rows, "W @tax_percent"),
    ("usage",): (
        meter_log.usage_report,
        same_rows,
        "@asset W anomaly_threshold_hours",
        "anomalies",
    ),
    ("forecast",): (
        forecast.demand_forecast,
        same_rows,
        "as_of trailing_weeks horizon_weeks G",
        lambda result: any(c["shortage_risk"] == "shortage" for c in result["categories"]),
    ),
    ("capacity", "capacity-rows"): (
        depot_capacity.capacity_report,
        depot_capacity.capacity_rows,
        _capacity,
        lambda result: result["over_capacity"] or result["projected_over_capacity"],
    ),
    ("cash-flow", "cash-flow-rows"): (
        cash_flow.cash_flow,
        cash_flow.cash_flow_rows,
        "W C",
        lambda result: result["totals"]["net_cash_cents"] < 0,
    ),
    ("churn", "churn-rows"): (
        customer_churn.churn_report,
        customer_churn.churn_rows,
        "A at_risk_days churned_days",
    ),
    ("downtime", "downtime-rows"): (
        asset_downtime.downtime_report,
        asset_downtime.downtime_rows,
        "W asset_code=asset D G",
    ),
    ("elasticity", "elasticity-rows"): (
        price_elasticity.elasticity_report,
        price_elasticity.elasticity_rows,
        "window_days A asset_code=asset G L",
    ),
    ("roi-ranking", "roi-ranking-rows"): (
        asset_roi_ranking.roi_ranking,
        asset_roi_ranking.roi_rows,
        "A D G L",
    ),
    ("seasonality", "seasonality-rows"): (
        seasonality.seasonality_report,
        seasonality.seasonality_rows,
        "W G D",
    ),
    ("credit-score", "credit-score-rows"): (
        customer_credit_score.credit_score_report,
        customer_credit_score.credit_score_rows,
        "A payment_terms_days",
    ),
    ("maintenance-backlog", "maintenance-backlog-rows"): (
        maintenance_backlog.backlog_report,
        maintenance_backlog.backlog_rows,
        "@at asset_code=asset D G kind L",
    ),
    ("occupancy-forecast", "occupancy-forecast-rows"): (
        occupancy_forecast.occupancy_forecast,
        occupancy_forecast.occupancy_rows,
        "A horizon_weeks D G",
    ),
    ("customer-lifetime", "customer-lifetime-rows"): (
        customer_lifetime.lifetime_report,
        customer_lifetime.lifetime_rows,
        "A C L",
    ),
    ("damage-analytics", "damage-analytics-rows"): (
        damage_analytics.damage_report,
        damage_analytics.damage_rows,
        "W D G L",
    ),
    ("late-returns", "late-return-rows"): (
        late_return_analytics.late_return_report,
        late_return_analytics.late_return_rows,
        "W C D G L",
    ),
    ("depot-benchmark", "depot-benchmark-rows"): (
        depot_benchmark.depot_benchmark,
        depot_benchmark.benchmark_rows,
        "W L",
    ),
}


def dispatch_report_core(store: Store, args: argparse.Namespace, *, now: Now) -> Result | None:
    action = action_of(args)
    if action == "overdue":
        return reports.overdue_rentals(store, args.as_of or now()), 0
    if action == "aging":
        return ledger_reports.receivables_aging(store, args.as_of or now()), 0
    return dispatch_pairs(store, args, _PAIRS)
