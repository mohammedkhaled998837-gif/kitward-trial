"""Per-depot entry shaping for depot benchmark ranking.

Split from kitward.depot_benchmark at the entry seam: one scorecard
row measured against the fleet benchmark figures, with its exact
composite score kept beside the presented row for ranking. Ratios
stay exact fractions here; presentation rounds half-up to two
decimals and never feeds back into a decision.
"""

from __future__ import annotations

from collections.abc import Mapping
from fractions import Fraction
from typing import Any

from kitward.depot_benchmark_scoring import _band, _components, _present, _reasons
from kitward.trend_support import percent as _percent


def entry(
    row: Mapping[str, Any],
    *,
    fleet_utilization: Fraction | None,
    fleet_profit_per_asset: Fraction | None,
    fleet_overdue_rate: Fraction | None,
    fleet_revenue: int,
    fleet_profit: int,
) -> dict[str, Any]:
    assets = int(row["asset_count"])
    booked = int(row["booked_seconds"])
    capacity = int(row["capacity_seconds"])
    revenue = int(row["revenue_cents"])
    profit = int(row["profit_cents"])

    utilization = Fraction(booked, capacity) if capacity else None
    utilization_index = (
        utilization / fleet_utilization * 100
        if utilization is not None and fleet_utilization
        else None
    )
    utilization_delta = (
        (utilization - fleet_utilization) * 100
        if utilization is not None and fleet_utilization is not None
        else None
    )
    per_asset = Fraction(profit, assets) if assets else None
    profit_index = (
        per_asset / fleet_profit_per_asset * 100
        if per_asset is not None
        and fleet_profit_per_asset is not None
        and fleet_profit_per_asset > 0
        else None
    )
    profit_delta = (
        per_asset - fleet_profit_per_asset
        if per_asset is not None and fleet_profit_per_asset is not None
        else None
    )
    overdue_rate = (
        Fraction(int(row["overdue_lines"]), int(row["due_lines"]))
        if int(row["due_lines"])
        else None
    )
    overdue_delta = (
        (overdue_rate - fleet_overdue_rate) * 100
        if overdue_rate is not None and fleet_overdue_rate is not None
        else None
    )

    components = _components(
        row,
        fleet_utilization=fleet_utilization,
        fleet_profit_per_asset=fleet_profit_per_asset,
    )
    earned = sum(
        (component["_exact"] for component in components.values() if component["_exact"]),
        Fraction(0),
    )
    available = sum(
        component["max_points"] for component in components.values() if component["available"]
    )
    score = earned * 100 / available if available else None

    return {
        "rank": None,
        "percentile": None,
        "depot_code": row["depot_code"],
        "name": row["name"],
        "active": bool(row["active"]),
        "asset_count": assets,
        "booked_seconds": booked,
        "capacity_seconds": capacity,
        "utilization_percent": _present(utilization * 100 if utilization is not None else None),
        "utilization_index": _present(utilization_index),
        "utilization_delta_points": _present(utilization_delta),
        "revenue_cents": revenue,
        "maintenance_cost_cents": int(row["maintenance_cost_cents"]),
        "profit_cents": profit,
        "revenue_share_percent": _percent(revenue, fleet_revenue) if fleet_revenue > 0 else None,
        "profit_share_percent": _percent(profit, fleet_profit) if fleet_profit > 0 else None,
        "profit_per_asset_cents": _present(per_asset),
        "profit_per_asset_index": _present(profit_index),
        "profit_per_asset_delta_cents": _present(profit_delta),
        "revenue_per_booked_day_cents": _present(
            Fraction(revenue * 86400, booked) if booked else None
        ),
        "profit_per_booked_day_cents": _present(
            Fraction(profit * 86400, booked) if booked else None
        ),
        "maintenance_share_percent": (
            _percent(int(row["maintenance_cost_cents"]), revenue) if revenue > 0 else None
        ),
        "due_lines": int(row["due_lines"]),
        "overdue_lines": int(row["overdue_lines"]),
        "overdue_rate_percent": _present(overdue_rate * 100 if overdue_rate is not None else None),
        "overdue_delta_points": _present(overdue_delta),
        "survey_count": int(row["survey_count"]),
        "survey_average_score": row["survey_average_score"],
        "survey_low_score_count": int(row["survey_low_score_count"]),
        "score": _present(score),
        "band": _band(score),
        "available_points": available,
        "components": components,
        "reasons": _reasons(
            row,
            utilization_index=utilization_index,
            profit_index=profit_index,
            overdue_delta=overdue_delta,
        ),
        "_exact_score": score,
    }
