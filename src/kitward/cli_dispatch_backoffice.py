"""Back-office command dispatch: reports, invoices, procurement, plans.

Split from kitward.cli_commands at the reporting seam; re-exported there
so kitward.cli keeps one import surface. Service-plan dispatch lives in
kitward.cli_dispatch_service_plans and is re-exported here; core
report branches live in kitward.cli_dispatch_report_core and analytics
report branches in kitward.cli_dispatch_report_analytics. No
business rules live here.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from datetime import datetime
from typing import Any

from kitward import (
    asset_condition,
    asset_disposal,
    asset_replacement,
    asset_reports,
    asset_transfers_report,
    asset_utilization_trend,
    asset_valuation_history,
    booking_lead_time,
    budget,
    customer_profitability,
    deposit_aging,
    depot_performance,
    depot_transfer_suggestions,
    maintenance_costs,
    maintenance_forecast,
    operator_activity,
    revenue_by_category,
    revenue_forecast,
)
from kitward.cli_dispatch_commerce import dispatch_invoice as dispatch_invoice
from kitward.cli_dispatch_commerce import dispatch_procurement as dispatch_procurement
from kitward.cli_dispatch_ops import _json_mapping_file
from kitward.cli_dispatch_registers import dispatch_accessory as dispatch_accessory
from kitward.cli_dispatch_registers import dispatch_cash_drawer as dispatch_cash_drawer
from kitward.cli_dispatch_registers import dispatch_customer_group as dispatch_customer_group
from kitward.cli_dispatch_registers import dispatch_document as dispatch_document
from kitward.cli_dispatch_registers import dispatch_handover as dispatch_handover
from kitward.cli_dispatch_registers import dispatch_insurance as dispatch_insurance
from kitward.cli_dispatch_registers import dispatch_lost_property as dispatch_lost_property
from kitward.cli_dispatch_report_analytics import dispatch_report_analytics
from kitward.cli_dispatch_report_core import dispatch_report_core
from kitward.cli_dispatch_report_support import Pair, Result, action_of, dispatch_pairs
from kitward.cli_dispatch_service_plans import dispatch_service_plan as dispatch_service_plan
from kitward.store import Store

Now = Callable[[], datetime]


def _transfer_suggestions(store: Store, args: argparse.Namespace) -> Any:
    limits = _json_mapping_file(args.limits_file) if args.limits_file else None
    return depot_transfer_suggestions.transfer_suggestions(
        store, as_of=args.at, within_days=args.within_days, limits=limits
    )


def _condition(store: Store, args: argparse.Namespace) -> Any:
    return asset_condition.condition_report(
        store,
        as_of=args.at,
        window_days=args.window_days,
        compare_days=args.compare_days,
        deterioration_threshold=args.deterioration_threshold,
    )


def _budget(store: Store, args: argparse.Namespace) -> Any:
    return budget.budget_report(store, _json_mapping_file(args.budgets_file), args.year, args.month)


_PAIRS: dict[tuple[str, ...], Pair] = {
    ("transfer-suggestions", "transfer-suggestion-rows"): (
        depot_transfer_suggestions.transfer_suggestions,
        depot_transfer_suggestions.suggestion_rows,
        _transfer_suggestions,
        "totals.assets_to_move",
    ),
    ("revenue-by-category", "revenue-by-category-rows"): (
        revenue_by_category.revenue_breakdown,
        revenue_by_category.revenue_rows,
        "W",
    ),
    ("booking-lead-time", "booking-lead-time-rows"): (
        booking_lead_time.booking_lead_time,
        booking_lead_time.lead_time_rows,
        "W C L",
    ),
    ("operator-activity", "operator-activity-rows"): (
        operator_activity.operator_activity,
        operator_activity.operator_activity_rows,
        "starts_at ends_at actor action entity",
    ),
    ("condition", "condition-rows"): (
        asset_condition.condition_report,
        asset_condition.condition_rows,
        _condition,
        "deteriorating_count",
    ),
    ("customer-profitability", "customer-profitability-rows"): (
        customer_profitability.customer_profitability,
        customer_profitability.profitability_rows,
        "W C L",
    ),
    ("deposit-aging", "deposit-aging-rows"): (
        deposit_aging.deposit_aging,
        deposit_aging.deposit_aging_rows,
        "A C",
        "totals.awaiting_refund_count",
    ),
    ("utilization-trend", "utilization-trend-rows"): (
        asset_utilization_trend.utilization_trend,
        asset_utilization_trend.utilization_trend_rows,
        "A weeks G idle_threshold_percent",
    ),
    ("replacement", "replacement-rows"): (
        asset_replacement.replacement_report,
        asset_replacement.replacement_rows,
        "A life_years min_score",
        "candidate_count",
    ),
    ("depot-scorecard", "depot-scorecard-rows"): (
        depot_performance.depot_scorecard,
        depot_performance.scorecard_rows,
        "W",
    ),
    ("maintenance-forecast", "maintenance-forecast-rows"): (
        maintenance_forecast.maintenance_forecast,
        maintenance_forecast.forecast_rows,
        "A within_days trend_window_days asset_code=asset",
        lambda result: result["overdue_count"] + result["due_count"],
    ),
    ("revenue-forecast", "revenue-forecast-rows"): (
        revenue_forecast.revenue_forecast,
        revenue_forecast.revenue_forecast_rows,
        "A horizon_weeks history_weeks",
    ),
    ("transfers", "transfer-pairs"): (
        asset_transfers_report.transfer_report,
        asset_transfers_report.transfer_pair_rows,
        "starts_at ends_at A from_depot_code=from_depot to_depot_code=to_depot",
        "totals.overdue_count",
    ),
    ("maintenance-costs", "maintenance-cost-rows"): (
        maintenance_costs.maintenance_cost_report,
        maintenance_costs.maintenance_cost_rows,
        "W asset_code=asset G repeat_window_days",
        "totals.has_repeat_failure",
    ),
    ("budget", "budget-rows"): (
        budget.budget_report,
        budget.budget_rows,
        _budget,
        "over_budget",
    ),
}


def dispatch_report(store: Store, _actor: str, args: argparse.Namespace, *, now: Now) -> Result:
    action = action_of(args)
    core = dispatch_report_core(store, args, now=now)
    if core is not None:
        return core
    analytics = dispatch_report_analytics(store, args)
    if analytics is not None:
        return analytics
    paired = dispatch_pairs(store, args, _PAIRS)
    if paired is not None:
        return paired
    if action == "deterioration":
        result = asset_condition.deterioration_list(
            store,
            as_of=args.at,
            window_days=args.window_days,
            compare_days=args.compare_days,
            deterioration_threshold=args.deterioration_threshold,
        )
        return result, 1 if result["deteriorating_count"] else 0
    if action == "unrefunded-deposits":
        result = deposit_aging.unrefunded_deposits(
            store, as_of=args.at, min_days=args.min_days, customer_code=args.customer
        )
        return result, 1 if result["count"] else 0
    if action == "valuation-history":
        return asset_valuation_history.valuation_series(
            store,
            args.method,
            args.life_years,
            args.salvage_percent,
            args.starts_at,
            args.ends_at,
            args.step_days,
        ), 0
    if action == "disposals":
        return asset_disposal.disposal_report(
            store, starts_at=args.starts_at, ends_at=args.ends_at
        ), 0
    return asset_reports.asset_history(store, args.asset), 0
