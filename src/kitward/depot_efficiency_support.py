"""Depot efficiency support: exact ratios, checks and banding.

The shared layer behind :mod:`kitward.depot_efficiency`: whole-second
and limit boundary checks, exact half-up presentation of ratios,
percentages and per-day figures, the efficiency band thresholds, and
the capacity/capital/upkeep metrics block shared by depot rows and
fleet totals. Loading lives in
:mod:`kitward.depot_efficiency_data`.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward import markers
from kitward.asset_report_support import DAY_SECONDS as SECONDS_PER_DAY
from kitward.errors import ValidationError
from kitward.timeparse import Instant as Instant
from kitward.trend_support import checked_limit as checked_limit
from kitward.trend_support import percent as percent
from kitward.trend_support import rounded as two_decimals
from kitward.trend_support import threshold_band


def ratio(part: int, whole: int) -> float | None:
    """``part`` per unit of ``whole``; ``None`` over a non-positive base."""
    return two_decimals(Fraction(part, whole)) if whole > 0 else None


def per_day(cents: int, seconds: int) -> float | None:
    """Cents per day of ``seconds``; ``None`` when there is no time."""
    if seconds <= 0:
        return None
    return two_decimals(Fraction(cents * SECONDS_PER_DAY, seconds))


METRIC_KEYS = (
    "asset_count",
    "booked_seconds",
    "capacity_seconds",
    "revenue_cents",
    "maintenance_cost_cents",
    "profit_cents",
    "replacement_cents",
)
COUNT_KEYS = ("asset_count", "booked_seconds", "capacity_seconds")
MONEY_KEYS = ("revenue_cents", "maintenance_cost_cents", "profit_cents")


def moment(value: Instant, *, field: str) -> datetime:
    """A whole-second instant; fractional text refused, never truncated."""
    return markers.checked_moment(value, field=field, dot="must be a whole second")


def band(index: Fraction | None, *, rated: bool) -> str:
    if not rated or index is None:
        return "unrated"
    floors = ((110, "leading"), (90, "efficient"), (70, "below_fleet"))
    return threshold_band(index, floors, "lagging")


def metrics(
    asset_count: int,
    booked: int,
    capacity: int,
    revenue: int,
    maintenance: int,
    profit: int,
    replacement: int,
) -> dict[str, Any]:
    """Capacity, capital and upkeep ratios shared by rows and totals."""
    idle = capacity - booked
    return {
        "booked_seconds": booked,
        "capacity_seconds": capacity,
        "idle_seconds": idle,
        "booked_days": two_decimals(Fraction(booked, SECONDS_PER_DAY)),
        "capacity_days": two_decimals(Fraction(capacity, SECONDS_PER_DAY)),
        "idle_days": two_decimals(Fraction(idle, SECONDS_PER_DAY)),
        "utilization_percent": percent(booked, capacity),
        "idle_percent": percent(idle, capacity),
        "revenue_cents": revenue,
        "maintenance_cost_cents": maintenance,
        "profit_cents": profit,
        "revenue_per_asset_cents": ratio(revenue, asset_count),
        "profit_per_asset_cents": ratio(profit, asset_count),
        "revenue_per_capacity_day_cents": per_day(revenue, capacity),
        "profit_per_capacity_day_cents": per_day(profit, capacity),
        "revenue_per_booked_day_cents": per_day(revenue, booked),
        "profit_per_booked_day_cents": per_day(profit, booked),
        "maintenance_per_booked_day_cents": per_day(maintenance, booked),
        "capital_turnover_percent": percent(revenue, replacement),
        "profit_on_capital_percent": percent(profit, replacement),
        "maintenance_cost_ratio_percent": percent(maintenance, revenue),
    }


def depot_report_rows(report: Mapping[str, Any], message: str) -> list[dict[str, Any]]:
    """Flatten a depot report to scalar rows; reasons join into one cell."""
    depots = report.get("depots")
    if not isinstance(depots, list) or not all(
        isinstance(row, Mapping) and "depot_code" in row and "reasons" in row for row in depots
    ):
        raise ValidationError(message, code="bad_report")
    rows: list[dict[str, Any]] = []
    for row in depots:
        flat = dict(row)
        flat["reasons"] = ";".join(str(reason) for reason in flat.pop("reasons"))
        rows.append(flat)
    return rows
