"""Customer demand trend entries: one shaped entry per registered customer.

The entry layer of the customer demand trend report: deterministic reason
flags beside one customer's trend figures, and the per-customer entry
construction (trend fit, share of fleet demand, distinct reservations,
assets and lines, per-month rows) over the cohort loading in
``customer_demand_trend_cohort``. Ranking, fleet aggregation and report
assembly stay in ``customer_demand_trend``.
"""

from __future__ import annotations

from collections.abc import Mapping
from fractions import Fraction
from typing import Any

from kitward.category_demand_trend import _percent, _rounded, _trend
from kitward.scoped_trend_support import series_reason_flags

__all__ = ["customer_entries", "reasons"]


def reasons(entry: Mapping[str, Any]) -> list[str]:
    """Deterministic flags beside one customer's trend figures."""
    direction = str(entry["direction"])
    if direction == "no_demand":
        return ["blocked_customer", "no_demand"] if entry["blocked"] else ["no_demand"]
    share = entry["share_percent"]
    flags = ["blocked_customer"] if entry["blocked"] else []
    return flags + series_reason_flags(
        entry,
        growing_name="demand_growing",
        declining_name="demand_declining",
        before_sparse=((share is not None and share >= 50, "majority_of_demand"),),
    )


def customer_entries(
    customers: list[tuple[str, bool]],
    seconds_by_customer: dict[str, list[int]],
    reservations_by: dict[str, list[set[int]]],
    assets_by: dict[str, list[set[int]]],
    lines_by: dict[str, list[set[tuple[int, int]]]],
    *,
    month_count: int,
    labels: list[str],
    exposure: list[int],
    fleet_demand: list[int],
    fleet_total: int,
) -> list[dict[str, Any]]:
    """One shaped entry per registered customer, zero-filled, unranked."""
    entries: list[dict[str, Any]] = []
    for code, blocked in customers:
        demand = seconds_by_customer.get(code, [0] * month_count)
        seen_reservations = reservations_by.get(code, [set() for _ in range(month_count)])
        seen_assets = assets_by.get(code, [set() for _ in range(month_count)])
        seen_lines = lines_by.get(code, [set() for _ in range(month_count)])
        trend = _trend(demand, exposure, fleet_demand, labels)
        reservations = len(set().union(*seen_reservations)) if seen_reservations else 0
        entry: dict[str, Any] = {
            "customer_code": code,
            "blocked": blocked,
            "months_touched": month_count,
            "share_percent": _percent(trend["demand_seconds"], fleet_total),
            "reservations": reservations,
            "assets": len(set().union(*seen_assets)) if seen_assets else 0,
            "reservation_lines": len(set().union(*seen_lines)) if seen_lines else 0,
            "demand_days_per_reservation": (
                _rounded(Fraction(trend["demand_seconds"], 86400 * reservations))
                if reservations
                else None
            ),
            **trend,
            "months": [
                {
                    "label": labels[pos],
                    "demand_seconds": demand[pos],
                    "demand_asset_days": _rounded(Fraction(demand[pos], 86400), "0.0001"),
                    "rate": _rounded(Fraction(demand[pos], exposure[pos]), "0.0001"),
                    "share_percent": _percent(demand[pos], fleet_demand[pos]),
                    "reservations": len(seen_reservations[pos]),
                    "assets": len(seen_assets[pos]),
                    "reservation_lines": len(seen_lines[pos]),
                }
                for pos in range(month_count)
            ],
        }
        entry["reasons"] = reasons(entry)
        entries.append(entry)
    return entries
