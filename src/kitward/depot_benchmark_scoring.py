"""Scoring helpers for depot benchmark ranking.

Split from kitward.depot_benchmark at the scoring seam: exact
component points, the score band and the reason codes for one depot
row, plus the two-decimal presentation the components share with
the report. Ratios stay exact fractions here; presentation rounds
half-up to two decimals and never feeds back into a decision.
"""

from __future__ import annotations

from collections.abc import Mapping
from fractions import Fraction
from typing import Any

from kitward.trend_support import rounded as _two_decimals
from kitward.trend_support import threshold_band

_COMPONENT_MAX = {
    "utilization": 35,
    "profitability": 35,
    "reliability": 20,
    "maintenance_efficiency": 10,
}
_RELATIVE_CAP = Fraction(3, 2)


def _present(value: Fraction | None) -> float | None:
    return _two_decimals(value) if value is not None else None


def _relative_points(ratio: Fraction, maximum: int) -> Fraction:
    """Points for a benchmark ratio, capped at one and a half times."""
    capped = min(max(ratio, Fraction(0)), _RELATIVE_CAP)
    return Fraction(maximum) * capped / _RELATIVE_CAP


def _components(
    row: Mapping[str, Any],
    *,
    fleet_utilization: Fraction | None,
    fleet_profit_per_asset: Fraction | None,
) -> dict[str, dict[str, Any]]:
    """Exact component points per depot; ``None`` where unmeasured."""
    points: dict[str, Fraction | None] = {}
    if int(row["asset_count"]) > 0 and fleet_utilization is not None:
        utilization = Fraction(int(row["booked_seconds"]), int(row["capacity_seconds"]))
        if fleet_utilization > 0:
            points["utilization"] = _relative_points(
                utilization / fleet_utilization, _COMPONENT_MAX["utilization"]
            )
        else:
            # Zero utilization fleet-wide is measured evidence: no points.
            points["utilization"] = Fraction(0)
    else:
        points["utilization"] = None
    if int(row["asset_count"]) > 0 and fleet_profit_per_asset is not None:
        per_asset = Fraction(int(row["profit_cents"]), int(row["asset_count"]))
        if fleet_profit_per_asset > 0:
            points["profitability"] = _relative_points(
                per_asset / fleet_profit_per_asset, _COMPONENT_MAX["profitability"]
            )
        elif per_asset > 0:
            points["profitability"] = Fraction(_COMPONENT_MAX["profitability"])
        elif per_asset == 0:
            points["profitability"] = Fraction(_COMPONENT_MAX["profitability"], 2)
        else:
            points["profitability"] = Fraction(0)
    else:
        points["profitability"] = None
    if int(row["due_lines"]) > 0:
        points["reliability"] = Fraction(_COMPONENT_MAX["reliability"]) * (
            1 - Fraction(int(row["overdue_lines"]), int(row["due_lines"]))
        )
    else:
        points["reliability"] = None
    if int(row["revenue_cents"]) > 0:
        share = Fraction(int(row["maintenance_cost_cents"]), int(row["revenue_cents"]))
        share = min(max(share, Fraction(0)), Fraction(1))
        points["maintenance_efficiency"] = Fraction(_COMPONENT_MAX["maintenance_efficiency"]) * (
            1 - share
        )
    else:
        points["maintenance_efficiency"] = None
    return {
        name: {
            "points": _present(value),
            "max_points": _COMPONENT_MAX[name],
            "available": value is not None,
            "_exact": value,
        }
        for name, value in points.items()
    }


def _band(score: Fraction | None) -> str:
    if score is None:
        return "unrated"
    return threshold_band(score, ((75, "leader"), (60, "strong"), (45, "average")), "lagging")


def _reasons(
    row: Mapping[str, Any],
    *,
    utilization_index: Fraction | None,
    profit_index: Fraction | None,
    overdue_delta: Fraction | None,
) -> list[str]:
    reasons: list[str] = []
    if not row["active"]:
        reasons.append("inactive")
    if int(row["asset_count"]) == 0:
        reasons.append("no_assets")
    elif int(row["booked_seconds"]) == 0:
        reasons.append("no_bookings")
    if int(row["profit_cents"]) < 0:
        reasons.append("loss_making")
    for index, above, below in (
        (utilization_index, "above_benchmark_utilization", "below_benchmark_utilization"),
        (profit_index, "above_benchmark_profit_per_asset", "below_benchmark_profit_per_asset"),
    ):
        if index is not None and index >= 110:
            reasons.append(above)
        elif index is not None and index <= 90:
            reasons.append(below)
    if overdue_delta is not None and overdue_delta > 0:
        reasons.append("overdue_above_benchmark")
    elif overdue_delta is not None and overdue_delta < 0:
        reasons.append("overdue_below_benchmark")
    return reasons
