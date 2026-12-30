"""Support layer for :mod:`kitward.profit_waterfall`.

Exact percentage presentation, the waterfall arithmetic for one
scope, and the ordered step walk built from those figures. The
report module owns window handling, cohort loading and assembly;
everything here is pure arithmetic over integer cents.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kitward.trend_support import percent as percent
from kitward.trend_support import rounded as rounded

__all__ = [
    "figures",
    "percent",
    "rounded",
    "steps",
]


def figures(gross: int, credits: int, maintenance: int, writeoffs: int) -> dict[str, Any]:
    """The waterfall arithmetic for one scope, exact cents throughout."""
    net = gross - credits
    gross_profit = net - maintenance
    operating = gross_profit - writeoffs
    return {
        "gross_billed_revenue_cents": gross,
        "credits_cents": credits,
        "net_revenue_cents": net,
        "maintenance_cost_cents": maintenance,
        "gross_profit_cents": gross_profit,
        "writeoff_cents": writeoffs,
        "operating_profit_cents": operating,
        "total_deductions_cents": credits + maintenance + writeoffs,
        "credit_rate_percent": percent(credits, gross),
        "maintenance_percent_of_net_revenue": percent(maintenance, net),
        "writeoff_percent_of_net_revenue": percent(writeoffs, net),
        "gross_margin_percent": percent(gross_profit, net),
        "operating_margin_percent": percent(operating, net),
        "deductions_percent_of_gross": percent(credits + maintenance + writeoffs, gross),
    }


def steps(figures: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The ordered waterfall steps with running cumulative cents."""
    gross = int(figures["gross_billed_revenue_cents"])
    net = int(figures["net_revenue_cents"])
    walk = [
        ("gross_billed_revenue", "Gross billed revenue", "revenue", gross, gross),
        ("credits", "Less credits", "deduction", -int(figures["credits_cents"]), net),
        ("net_revenue", "Net revenue", "subtotal", net, net),
        (
            "maintenance_cost",
            "Less maintenance cost",
            "deduction",
            -int(figures["maintenance_cost_cents"]),
            int(figures["gross_profit_cents"]),
        ),
        (
            "gross_profit",
            "Gross profit",
            "subtotal",
            int(figures["gross_profit_cents"]),
            int(figures["gross_profit_cents"]),
        ),
        (
            "writeoffs",
            "Less write-offs",
            "deduction",
            -int(figures["writeoff_cents"]),
            int(figures["operating_profit_cents"]),
        ),
        (
            "operating_profit",
            "Operating profit",
            "total",
            int(figures["operating_profit_cents"]),
            int(figures["operating_profit_cents"]),
        ),
    ]
    return [
        {
            "step": step,
            "label": label,
            "kind": kind,
            "amount_cents": amount,
            "cumulative_cents": cumulative,
            "percent_of_gross_billed": percent(amount, gross),
            "percent_of_net_revenue": percent(amount, net),
        }
        for step, label, kind, amount, cumulative in walk
    ]
