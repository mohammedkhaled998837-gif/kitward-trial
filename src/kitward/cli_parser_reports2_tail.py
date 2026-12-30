"""Report command group for the CLI parser, second part tail.

Split from kitward.cli_parser_reports2 at the cost-structure seam;
called from there in place, so command order and help output are
unchanged.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from datetime import datetime

from kitward.cli_parser_support import add_report_pair

_Option = str | tuple[str, int | str | None] | tuple[str, int | None, str]

# ((command, rows command), options in help order)
_REPORTS: tuple[tuple[tuple[str, str], tuple[_Option, ...]], ...] = (
    (("cost-structure", "cost-structure-rows"), ("window", "limit")),
    (("depot-growth", "depot-growth-rows"), ("window", "limit")),
    (
        ("revenue-forecast-accuracy", "revenue-forecast-accuracy-rows"),
        ("at", ("horizon-weeks", 4), "limit"),
    ),
    (("customer-concentration", "customer-concentration-rows"), ("window", "limit")),
    (
        ("maintenance-effectiveness", "maintenance-effectiveness-rows"),
        ("window", ("repeat-window-days", 30), "depot", "category", "limit"),
    ),
    (
        ("booking-quality", "booking-quality-rows"),
        ("window", "customer", "depot", "category", "limit"),
    ),
    (("depot-inventory", "depot-inventory-rows"), ("at", "depot", "category", "limit")),
    (
        ("transfer-suggestions", "transfer-suggestion-rows"),
        ("at", ("within-days", 14), "limits-file"),
    ),
    (
        ("discount-effectiveness", "discount-effectiveness-rows"),
        ("window", "customer", "depot", "category", "limit"),
    ),
    (("customer-service-quality", "customer-service-quality-rows"), ("window", "limit")),
    (
        ("fleet-renewal", "fleet-renewal-rows"),
        ("at", ("life-years", 10), ("horizon-years", 5), "depot", "category", "limit"),
    ),
    (("working-capital-trend", "working-capital-trend-rows"), ("at", ("months", 12), "limit")),
    (
        ("depot-capacity-utilization", "depot-capacity-utilization-rows"),
        ("window", ("limits-file", "required"), "depot", "category", "limit"),
    ),
    (("asset-profitability-trend", "asset-profitability-trend-rows"), ("window", "limit")),
    (("customer-growth", "customer-growth-rows"), ("window", "limit")),
    (("depot-profitability", "depot-profitability-rows"), ("window", ("life-years", 10), "limit")),
    (
        ("kit-profitability", "kit-profitability-rows"),
        ("window", ("life-years", 10), "kit", "limit"),
    ),
    (
        ("category-profitability", "category-profitability-rows"),
        ("window", ("life-years", 10), "limit"),
    ),
    (("revenue-growth", "revenue-growth-rows"), ("window", "limit")),
    (
        ("asset-lifecycle-cost", "asset-lifecycle-cost-rows"),
        ("at", ("life-years", 10), "depot", "category", "limit"),
    ),
    (("customer-wallet", "customer-wallet-rows"), ("at", "limit")),
    (("depot-staffing", "depot-staffing-rows"), ("window", "depot", "limit")),
    (
        ("maintenance-budget", "maintenance-budget-rows"),
        (("budgets-file", "required"), "window", "at", "limit"),
    ),
)


def register_report2_tail(
    report: argparse._SubParsersAction[argparse.ArgumentParser],
    *,
    _instant: Callable[[str], datetime],
) -> None:
    for names, options in _REPORTS:
        add_report_pair(report, names, _instant, *options)
