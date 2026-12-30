"""Report command group for the CLI parser, second part.

Split from kitward.cli_parser_reports at the booking-cancellations
seam; called from there in place, so command order and help output
are unchanged. The cost-structure tail lives in
kitward.cli_parser_reports2_tail, and the trend reports that follow
live in kitward.cli_parser_reports3.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from datetime import datetime

from kitward.cli_parser_reports2_tail import register_report2_tail
from kitward.cli_parser_support import add_report_pair

_Option = str | tuple[str, int | None] | tuple[str, int | None, str]

# ((command, rows command), options in help order)
_REPORTS: tuple[tuple[tuple[str, str], tuple[_Option, ...]], ...] = (
    (
        ("booking-cancellations", "booking-cancellation-rows"),
        ("window", "customer", "depot", "category"),
    ),
    (("kit-utilization", "kit-utilization-rows"), ("window", "kit", "limit")),
    (("payment-behaviour", "payment-behaviour-rows"), ("window", "customer", "limit")),
    (("customer-segments", "customer-segment-rows"), ("at", "limit")),
    (
        ("asset-health", "asset-health-rows"),
        ("at", ("window-days", 365), ("life-years", 10), "depot", "category", "limit"),
    ),
    (("demand-patterns", "demand-pattern-rows"), ("window", "category", "depot")),
    (("profit-waterfall", "profit-waterfall-rows"), ("window",)),
    (
        ("service-compliance", "service-compliance-rows"),
        ("at", ("grace-days", 0), "depot", "category", "limit"),
    ),
    (
        ("price-optimization", "price-optimization-rows"),
        (
            "at",
            ("window-days", 90),
            ("elasticity-window-days", 30),
            ("max-change-percent", 30),
            "depot",
            "category",
            "limit",
        ),
    ),
    (("customer-retention", "customer-retention-rows"), ("at", "limit")),
    (
        ("fleet-mix", "fleet-mix-rows"),
        ("window", "depot", ("target-utilization-percent", 70), "limit"),
    ),
    (
        ("working-capital", "working-capital-rows"),
        ("at", ("trailing-days", 365), ("months", 12), "limit"),
    ),
    (("depot-efficiency", "depot-efficiency-rows"), ("window", "limit")),
    (
        ("rental-profitability", "rental-profitability-rows"),
        ("window", ("life-years", 10), "customer", "depot", "status", "limit"),
    ),
    (("asset-turnover", "asset-turnover-rows"), ("window", "depot", "category", "limit")),
    (("customer-value-matrix", "customer-value-matrix-rows"), ("at", "limit")),
    (("maintenance-roi", "maintenance-roi-rows"), ("window", "depot", "category", "limit")),
    (
        ("booking-funnel", "booking-funnel-rows"),
        ("window", "customer", "depot", "category", "limit"),
    ),
    (
        ("capacity-planning", "capacity-planning-rows"),
        ("at", ("horizon-weeks", 12), "depot", "category", "limit"),
    ),
    (("customer-acquisition", "customer-acquisition-rows"), ("at", "limit")),
    (("asset-reliability", "asset-reliability-rows"), ("window", "depot", "category", "limit")),
    (("revenue-quality", "revenue-quality-rows"), ("window", "at", "customer", "limit")),
    (("depot-throughput", "depot-throughput-rows"), ("window", "depot", "limit")),
    (
        ("demand-forecast", "demand-forecast-rows"),
        (
            "at",
            ("history-days", 56),
            ("horizon-days", 14),
            ("alpha-percent", 30),
            ("beta-percent", 10),
            "category",
            "depot",
            "limit",
        ),
    ),
    (
        ("customer-profitability-trend", "customer-profitability-trend-rows"),
        ("window", "customer", "limit"),
    ),
    (
        ("asset-utilization-gap", "asset-utilization-gap-rows"),
        ("window", ("target-utilization-percent", 70), "depot", "category", "limit"),
    ),
    (("cash-conversion", "cash-conversion-rows"), ("window", "limit")),
    (("depot-load-balance", "depot-load-balance-rows"), ("window", "category", "limit")),
    (("seasonal-demand", "seasonal-demand-rows"), ("window", "category", "depot", "limit")),
    (("customer-churn-risk", "customer-churn-risk-rows"), ("at", ("window-days", 90), "limit")),
    (
        ("asset-ageing", "asset-ageing-rows"),
        ("at", ("stale-days", 90), "depot", "category", "limit"),
    ),
    (
        ("margin-analysis", "margin-analysis-rows"),
        (
            "window",
            (
                "target-margin-percent",
                None,
                "your own target margin; none is supplied when omitted",
            ),
            "limit",
        ),
    ),
    (
        ("price-realization", "price-realization-rows"),
        ("window", "customer", "depot", "category", "limit"),
    ),
    (("customer-payment-risk", "customer-payment-risk-rows"), ("at", "limit")),
    (("fleet-availability", "fleet-availability-rows"), ("at", "depot", "category", "limit")),
)


def register_report2(
    report: argparse._SubParsersAction[argparse.ArgumentParser],
    *,
    _instant: Callable[[str], datetime],
) -> None:
    for names, options in _REPORTS:
        add_report_pair(report, names, _instant, *options)
    register_report2_tail(report, _instant=_instant)
