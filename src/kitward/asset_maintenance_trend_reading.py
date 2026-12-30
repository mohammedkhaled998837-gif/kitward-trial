"""Trend reading for the asset maintenance trend report."""

from __future__ import annotations

from collections.abc import Mapping
from fractions import Fraction
from typing import Any

from kitward.asset_cancellation_trend import _slope, _total
from kitward.category_demand_trend import _rounded, _streaks
from kitward.trend_support import banded_direction as _banded_direction
from kitward.trend_support import peak_trough as _peak_trough
from kitward.trend_support import status_tail as _status_tail

DIRECTIONS = (
    "strong_rising",
    "rising",
    "stable",
    "falling",
    "strong_falling",
    "insufficient_data",
    "no_maintenance",
)
EXPENSIVE_CENTS = 50000


def direction(slope_percent: Fraction | None, active_months: int, done: int) -> str:
    return _banded_direction(
        slope_percent,
        active_months,
        done,
        empty="no_maintenance",
        rising=("strong_rising", "rising"),
        falling=("strong_falling", "falling"),
        min_months=2,
    )


def change(new: int, old: int) -> float | None:
    """Percent change off a positive base, else None."""
    return _rounded(Fraction((new - old) * 100, old)) if old > 0 else None


def trend(months: list[dict[str, Any]], labels: list[str]) -> dict[str, Any]:
    """Slope, direction, halves, momentum and extremes for one series."""
    costs = [int(month["done_cost_cents"]) for month in months]
    done = _total(months, "done")
    total_cost = sum(costs)
    active = [pos for pos, month in enumerate(months) if int(month["done"]) > 0]
    points = [(pos, Fraction(cost)) for pos, cost in enumerate(costs)]
    slope, intercept = _slope(points) if len(months) >= 2 else (Fraction(0), Fraction(0))
    mean = Fraction(total_cost, len(months)) if months else Fraction(0)
    slope_percent = slope * 100 / mean if mean > 0 else None
    half = len(months) // 2
    first_cost = sum(costs[:half]) if half else 0
    second_cost = sum(costs[len(months) - half :]) if half else 0
    momentum = None
    if len(months) >= 6:
        momentum = change(sum(costs[-3:]), sum(costs[-6:-3]))
    peak, trough = _peak_trough(costs, done > 0)
    done_counts = [int(month["done"]) for month in months]
    active_streak, quiet_streak = _streaks(done_counts)
    result: dict[str, Any] = {
        "done": done,
        "done_cost_cents": total_cost,
        "active_months": len(active),
        "months_with_done": sum(1 for count in done_counts if count > 0),
        "longest_active_streak": active_streak,
        "longest_quiet_streak": quiet_streak,
        "mean_monthly_done_cost_cents": _rounded(mean) if months else None,
        "slope_cents_per_month": _rounded(slope) if len(active) >= 2 else None,
        "intercept_cents": _rounded(intercept) if len(active) >= 2 else None,
        "slope_percent_of_mean": (
            _rounded(slope_percent) if slope_percent is not None and len(active) >= 2 else None
        ),
        "direction": direction(slope_percent, len(active), done),
    }
    result.update(
        first_half_done_cost_cents=first_cost if half else None,
        second_half_done_cost_cents=second_cost if half else None,
        half_cost_change_percent=change(second_cost, first_cost) if half else None,
        recent_momentum_percent=momentum,
        peak_month=labels[peak] if peak is not None else None,
        peak_done_cost_cents=costs[peak] if peak is not None else None,
        trough_month=labels[trough] if trough is not None else None,
        trough_done_cost_cents=costs[trough] if trough is not None else None,
        _exact_slope_percent=slope_percent if len(active) >= 2 else None,
    )
    return result


def reasons(entry: Mapping[str, Any]) -> list[str]:
    """Deterministic flags beside one asset's maintenance figures."""
    entry_direction = str(entry["direction"])
    if entry_direction == "no_maintenance":
        flags = ["no_maintenance"]
    else:
        downtime = entry["downtime_percent"]
        checks = (
            (entry_direction in ("strong_rising", "rising"), "cost_rising"),
            (entry_direction in ("strong_falling", "falling"), "cost_falling"),
            (int(entry["done_cost_cents"]) == 0, "zero_cost_done"),
            (downtime is not None and downtime >= 10, "high_downtime"),
            (int(entry["max_cost_cents"]) >= EXPENSIVE_CENTS, "expensive_order"),
            (int(entry["cancelled"]) > 0, "cancelled_present"),
        )
        flags = [name for applies, name in checks if applies]
    return flags + _status_tail(entry, (int(entry["open_overdue"]) > 0, "open_overdue"))
