"""Report command group for the CLI parser.

Registered from kitward.cli_parser at the same position the group
always occupied. The rest of the group lives in
kitward.cli_parser_reports2 and is registered from here in place;
the trend reports close the group as the one ``trend`` command
(--metric/--scope, --rows for the flat rows) over the four trend
metrics, served by kitward.trend_registry. Removed metric names
stay accepted here so the registry can refuse them by name with
the ordinary report for the topic.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from kitward.cli_parser_reports2 import register_report2
from kitward.cli_parser_support import (
    Option,
    SubParsers,
    add_options,
    add_report_pair,
    add_window,
)
from kitward.trend_registry import METRICS, REMOVED_METRICS, SCOPES


def _valuation(
    report: SubParsers,
    name: str,
    instant: Callable[[str], datetime],
    *,
    asset: bool = False,
    window: bool = False,
) -> None:
    """One valuation command: method, life and salvage, then its tail."""
    parser = report.add_parser(name)
    if asset:
        parser.add_argument("asset")
    parser.add_argument("--method", required=True, choices=["straight_line", "declining_balance"])
    parser.add_argument("--life-years", required=True, type=int)
    parser.add_argument("--salvage-percent", required=True, type=int)
    if window:
        add_window(parser, instant)
        parser.add_argument("--step-days", required=True, type=int)
    else:
        parser.add_argument("--as-of", type=instant, default=None)


def register_report(sub: SubParsers, *, _instant: Callable[[str], datetime]) -> None:
    report = sub.add_parser("report", help="operational reports").add_subparsers(
        dest="action", required=True
    )

    def add(names: tuple[str, ...], *options: Option) -> None:
        add_report_pair(report, names, _instant, *options)

    add(("utilization",), "window")
    add(("revenue",), "window")
    add(("balances",), "flag:outstanding")
    add(("overdue",), "as-of")
    add(("history",), "@asset")
    add(("aging",), "as-of")
    add(("depot-profit",), "window")
    add(("statement",), "@customer", "window?")
    add(("asset-roi",), "@asset")
    for name in ("depreciation", "book-value"):
        _valuation(report, name, _instant, asset=True)
    _valuation(report, "fleet-valuation", _instant)
    add(("calendar",), "@asset", "window")
    add(("occupancy",), "@depot", "window")
    add(("fleet-calendar",), "window")
    add(("tax", "tax-rows"), "window", ("tax-percent", "required-int"))
    add(("usage",), "@asset", "window", ("anomaly-threshold-hours", 100))
    add(("forecast",), "as-of", ("trailing-weeks", 8), ("horizon-weeks", 4), "category")
    add(("capacity", "capacity-rows"), ("limits-file", "required"))
    _valuation(report, "valuation-history", _instant, window=True)
    add(
        ("budget", "budget-rows"),
        ("year", "required-int"),
        ("month", "required-int"),
        ("budgets-file", "required"),
    )
    add(
        ("maintenance-costs", "maintenance-cost-rows"),
        "window",
        "asset",
        "category",
        ("repeat-window-days", 90),
    )
    add(("transfers", "transfer-pairs"), "window?", "at", "from-depot", "to-depot")
    add(
        ("maintenance-forecast", "maintenance-forecast-rows"),
        "at",
        ("within-days", 30),
        ("trend-window-days", 90),
        "asset",
    )
    add(
        ("revenue-forecast", "revenue-forecast-rows"),
        "at",
        ("horizon-weeks", 4),
        ("history-weeks", 8),
    )
    add(("depot-scorecard", "depot-scorecard-rows"), "window")
    add(("replacement", "replacement-rows"), "at", ("life-years", 10), ("min-score", 60))
    add(("deposit-aging", "deposit-aging-rows"), "at", "customer")
    add(("unrefunded-deposits",), "at", ("min-days", 0), "customer")
    add(("customer-profitability", "customer-profitability-rows"), "window", "customer", "limit")
    add(
        ("condition", "condition-rows", "deterioration"),
        "at",
        ("window-days", 365),
        ("compare-days", 90),
        ("deterioration-threshold", 10),
    )
    add(("booking-lead-time", "booking-lead-time-rows"), "window", "customer", "limit")
    # The filters store apart from the global --actor identity and
    # the report action itself, which they used to overwrite.
    add(
        ("operator-activity", "operator-activity-rows"),
        "window?",
        "actor>actor_filter",
        "action>action_filter",
        "entity",
    )
    add(("revenue-by-category", "revenue-by-category-rows"), "window")
    add(("churn", "churn-rows"), "at", ("at-risk-days", 90), ("churned-days", 180))
    add(("downtime", "downtime-rows"), "window", "asset", "depot", "category")
    add(("elasticity", "elasticity-rows"), "at", ("window-days", 30), "asset", "category", "limit")
    add(("cash-flow", "cash-flow-rows"), "window", "customer")
    add(("roi-ranking", "roi-ranking-rows"), "at", "depot", "category", "limit")
    add(("seasonality", "seasonality-rows"), "window", "category", "depot")
    add(("credit-score", "credit-score-rows"), "at", ("payment-terms-days", 14))
    add(
        ("maintenance-backlog", "maintenance-backlog-rows"),
        "at",
        "asset",
        "depot",
        "category",
        "kind",
        "limit",
    )
    add(
        ("occupancy-forecast", "occupancy-forecast-rows"),
        "at",
        ("horizon-weeks", 4),
        "depot",
        "category",
    )
    add(("customer-lifetime", "customer-lifetime-rows"), "at", "customer", "limit")
    add(("damage-analytics", "damage-analytics-rows"), "window", "depot", "category", "limit")
    add(("late-returns", "late-return-rows"), "window", "customer", "depot", "category", "limit")
    add(("depot-benchmark", "depot-benchmark-rows"), "window", "limit")
    add(("revenue-concentration", "revenue-concentration-rows"), "window", "limit")
    add(
        ("asset-age-profile", "asset-age-profile-rows"),
        "at",
        "depot",
        "category",
        ("life-years", 10),
        "limit",
    )
    register_report2(report, _instant=_instant)
    trend = report.add_parser(
        "trend",
        help="one trend report by metric and scope: revenue, profit, utilization and damage",
    )
    add_options(
        trend,
        _instant,
        ("metric", "choices", (*METRICS, *sorted(REMOVED_METRICS))),
        ("scope", "choices", SCOPES),
        "flag:rows",
        "window?",
        "at",
        ("life-years", 10),
        ("weeks", 8),
        ("idle-threshold-percent", 0),
        "customer",
        "depot",
        "category",
        "kit",
        "limit",
    )
    disposals = report.add_parser("disposals")
    disposals.add_argument("--from", dest="starts_at", type=_instant, default=None)
    disposals.add_argument("--to", dest="ends_at", type=_instant, default=None)
