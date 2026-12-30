"""Margin figures: exact arithmetic, bands, comparison, sensitivity.

The figures layer behind ``margin_analysis``: exact-rational
presentation, target bands, the per-scope margin figures, the
current-versus-prior driver bridge, and the target sensitivity
pair. Loading and report assembly live in ``margin_analysis``.
"""

from __future__ import annotations

from collections.abc import Mapping
from fractions import Fraction
from typing import Any

from kitward.trend_support import percent as percent
from kitward.trend_support import rounded as rounded


def change_percent(current: int, prior: int) -> float | None:
    if prior == 0:
        return 0.0 if current == 0 else None
    return None if prior < 0 else rounded(Fraction((current - prior) * 100, prior))


def ceil(value: Fraction) -> int:
    return -((-value.numerator) // value.denominator)


def band(net: int, operating: int, target: int | None) -> str:
    if net <= 0:
        return "no_revenue"
    if operating < 0:
        return "loss_making"
    if target is None:
        return "target_not_set"
    margin = Fraction(operating * 100, net)
    if margin >= target + 10:
        return "exceeds_target"
    if margin >= target:
        return "meets_target"
    return "near_target" if margin >= target - 10 else "below_target"


def figures(
    gross: int, credits: int, maintenance: int, writeoffs: int, target: int | None
) -> dict[str, Any]:
    net, gross_profit = gross - credits, gross - credits - maintenance
    operating, costs = gross_profit - writeoffs, maintenance + writeoffs
    required = ceil(Fraction(net * target, 100)) if net > 0 and target is not None else None
    return {
        "gross_billed_revenue_cents": gross,
        "credits_cents": credits,
        "net_revenue_cents": net,
        "maintenance_cost_cents": maintenance,
        "gross_profit_cents": gross_profit,
        "writeoff_cents": writeoffs,
        "operating_profit_cents": operating,
        "direct_cost_cents": costs,
        "credit_rate_percent": percent(credits, gross),
        "maintenance_percent_of_net_revenue": percent(maintenance, net),
        "writeoff_percent_of_net_revenue": percent(writeoffs, net),
        "gross_margin_percent": percent(gross_profit, net),
        "operating_margin_percent": percent(operating, net),
        "markup_on_direct_cost_percent": percent(operating, costs),
        "target_margin_percent": target,
        "required_operating_profit_cents": required,
        "margin_gap_cents": None if required is None else required - operating,
        "margin_gap_points": None
        if net <= 0 or target is None
        else rounded(Fraction(target) - Fraction(operating * 100, net)),
        "target_met": None if required is None else operating >= required,
        "band": band(net, operating, target),
    }


def comparison(current: Mapping[str, Any], prior: Mapping[str, Any]) -> dict[str, Any]:
    """Driver bridge: the four impacts sum to the operating change."""

    def delta(key: str) -> int:
        return int(current[key]) - int(prior[key])

    credits, maintenance, writeoffs = (
        delta("credits_cents"),
        delta("maintenance_cost_cents"),
        delta("writeoff_cents"),
    )
    current_net, prior_net = int(current["net_revenue_cents"]), int(prior["net_revenue_cents"])
    points = (
        rounded(
            Fraction(int(current["operating_profit_cents"]) * 100, current_net)
            - Fraction(int(prior["operating_profit_cents"]) * 100, prior_net)
        )
        if current_net > 0 and prior_net > 0
        else None
    )
    return {
        "gross_revenue_delta_cents": delta("gross_billed_revenue_cents"),
        "credits_delta_cents": credits,
        "credits_impact_cents": -credits,
        "net_revenue_delta_cents": delta("net_revenue_cents"),
        "net_revenue_growth_percent": change_percent(current_net, prior_net),
        "maintenance_delta_cents": maintenance,
        "maintenance_impact_cents": -maintenance,
        "writeoff_delta_cents": writeoffs,
        "writeoff_impact_cents": -writeoffs,
        "operating_profit_delta_cents": delta("operating_profit_cents"),
        "operating_profit_growth_percent": change_percent(
            int(current["operating_profit_cents"]), int(prior["operating_profit_cents"])
        ),
        "operating_margin_change_points": points,
    }


def sensitivity(figures: Mapping[str, Any], target: int | None) -> dict[str, Any]:
    if target is None:
        return {
            "required_net_revenue_cents": None,
            "additional_net_revenue_needed_cents": None,
            "additional_net_revenue_percent_of_gross": None,
            "cost_reduction_needed_cents": None,
        }
    net = int(figures["net_revenue_cents"])
    costs = int(figures["direct_cost_cents"])
    gross = int(figures["gross_billed_revenue_cents"])
    # A 100% margin needs zero costs; no revenue level reaches it
    # while costs are positive.
    required_net = (
        (None if costs > 0 else net) if target >= 100 else ceil(Fraction(costs * 100, 100 - target))
    )
    additional = None if required_net is None else max(0, required_net - net)
    return {
        "required_net_revenue_cents": required_net,
        "additional_net_revenue_needed_cents": additional,
        "additional_net_revenue_percent_of_gross": (
            None if additional is None else percent(additional, gross)
        ),
        "cost_reduction_needed_cents": max(
            0, ceil(Fraction(costs) - Fraction(net * (100 - target), 100))
        ),
    }
