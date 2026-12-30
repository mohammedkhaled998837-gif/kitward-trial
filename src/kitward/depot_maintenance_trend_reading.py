"""Reading layer for the depot maintenance trend.

Cohort loading by window-start month, the open-overdue chase
list, and the slope/direction reading of one monthly done-cost
series. Split from ``depot_maintenance_trend`` so the report
module keeps validation and assembly only; the kit, customer
and category maintenance trends reuse the blank bucket, month
entry and trend reading from here through the report module's
re-exports.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward.asset_cancellation_trend import _slope, _total
from kitward.category_demand_trend import _percent, _rounded, _streaks
from kitward.maintenance import MAINTENANCE_STATUSES
from kitward.scoped_trend_support import (
    book_checked_maintenance_order,
    checked_maintenance_order,
    maintenance_blank,
    maintenance_month_entry,
    record_open_overdue,
)
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.trend_support import maintenance_reasons

DIRECTIONS = (
    "strong_worsening",
    "worsening",
    "stable",
    "improving",
    "strong_improvement",
    "insufficient_data",
    "no_done_cost",
    "no_orders",
)
ROWS_KEYS = (
    "label",
    "orders",
    "scheduled",
    "in_progress",
    "done",
    "cancelled",
    "completion_rate_percent",
    "done_cost_cents",
    "open_cost_cents",
    "cancelled_cost_cents",
    "downtime_seconds",
    "max_downtime_seconds",
    "assets",
    "kinds",
)
OPEN = ("scheduled", "in_progress")
SEVERE_DOWNTIME_SECONDS = 14 * 86400


def blank() -> dict[str, Any]:
    """One depot-month bucket."""
    return maintenance_blank(MAINTENANCE_STATUSES)


def cohort(
    store: Store,
    starts: datetime,
    ends: datetime,
    category: str | None,
    month_index: dict[tuple[int, int], int],
) -> dict[str, list[dict[str, Any]]]:
    """Maintenance figures per depot-month, by window-start month."""
    rows = store.fetch_all(
        "SELECT orders.kind AS kind, orders.starts_at AS starts_at, "
        "orders.ends_at AS ends_at, orders.status AS status, "
        "orders.cost_cents AS cost_cents, assets.code AS asset_code, "
        "depots.code AS depot_code, categories.code AS category_code "
        "FROM maintenance_orders AS orders "
        "JOIN assets ON assets.id = orders.asset_id "
        "JOIN depots ON depots.id = assets.depot_id "
        "JOIN categories ON categories.id = assets.category_id "
        "WHERE orders.starts_at >= ? AND orders.starts_at < ? "
        "ORDER BY orders.id",
        (format_instant(starts), format_instant(ends)),
    )
    count = len(month_index)
    per_depot: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        if category is not None and row["category_code"] != category:
            continue
        checked = checked_maintenance_order(row, MAINTENANCE_STATUSES)
        order_start = checked[2]
        position = month_index[(order_start.year, order_start.month)]
        months = per_depot.setdefault(str(row["depot_code"]), [blank() for _ in range(count)])
        book_checked_maintenance_order(months[position], row, checked)
    return per_depot


def open_overdue(store: Store, ends: datetime, category: str | None) -> dict[str, dict[str, int]]:
    """Orders still open past their booked end at the window end."""
    rows = store.fetch_all(
        "SELECT orders.ends_at AS ends_at, depots.code AS depot_code, "
        "categories.code AS category_code "
        "FROM maintenance_orders AS orders "
        "JOIN assets ON assets.id = orders.asset_id "
        "JOIN depots ON depots.id = assets.depot_id "
        "JOIN categories ON categories.id = assets.category_id "
        "WHERE orders.status IN ('scheduled', 'in_progress') AND orders.ends_at < ? "
        "ORDER BY orders.id",
        (format_instant(ends),),
    )
    per_depot: dict[str, dict[str, int]] = {}
    for row in rows:
        if category is not None and row["category_code"] != category:
            continue
        entry = per_depot.setdefault(
            str(row["depot_code"]), {"open_overdue": 0, "open_overdue_max_seconds": 0}
        )
        record_open_overdue(entry, ends, row["ends_at"])
    return per_depot


def mean_cost(months: list[dict[str, Any]], positions: list[int]) -> Fraction | None:
    """Mean monthly done cost over positions, or None for no positions."""
    if not positions:
        return None
    return Fraction(sum(int(months[p]["done_cost_cents"]) for p in positions), len(positions))


def trend(months: list[dict[str, Any]], labels: list[str]) -> dict[str, Any]:
    """Slope, direction, halves, momentum and extremes for one series."""
    orders = _total(months, "orders")
    done_cost = _total(months, "done_cost_cents")
    costs = [int(month["done_cost_cents"]) for month in months]
    points = [(pos, Fraction(cost)) for pos, cost in enumerate(costs)]
    slope, intercept = _slope(points) if len(points) >= 2 else (Fraction(0), Fraction(0))
    mean = Fraction(done_cost, len(months)) if months else Fraction(0)
    slope_percent = slope * 100 / mean if mean > 0 else None
    active_months = sum(1 for month in months if int(month["orders"]) > 0)
    if orders <= 0:
        direction = "no_orders"
    elif active_months < 2:
        direction = "insufficient_data"
    elif done_cost <= 0 or slope_percent is None:
        direction = "no_done_cost"
    else:
        bands: tuple[tuple[int, str], ...] = ((5, "strong_worsening"), (1, "worsening"))
        bands += ((-5, "strong_improvement"), (-1, "improving"))
        direction = "stable"
        for threshold, name in bands:
            if (threshold > 0 and slope_percent >= threshold) or (
                threshold < 0 and slope_percent <= threshold
            ):
                direction = name
                break
    half = len(months) // 2
    first = mean_cost(months, list(range(half))) if half else None
    second = mean_cost(months, list(range(len(months) - half, len(months)))) if half else None
    momentum = None
    if len(months) >= 6:
        recent = mean_cost(months, list(range(len(months) - 3, len(months))))
        prior = mean_cost(months, list(range(len(months) - 6, len(months) - 3)))
        if recent is not None and prior is not None:
            momentum = _rounded(recent - prior)
    peak = trough = None
    if done_cost > 0:
        peak = max(range(len(costs)), key=lambda pos: (costs[pos], -pos))
        trough = min(range(len(costs)), key=lambda pos: (costs[pos], pos))
    active_streak, quiet_streak = _streaks([int(month["orders"]) for month in months])
    judged = direction not in ("no_orders", "insufficient_data")
    return {
        "orders": orders,
        "done_cost_cents": done_cost,
        "active_months": active_months,
        "months_with_done": sum(1 for month in months if int(month["done"]) > 0),
        "longest_active_streak": active_streak,
        "longest_quiet_streak": quiet_streak,
        "mean_monthly_done_cost_cents": _rounded(mean) if months else None,
        "slope_cents_per_month": _rounded(slope) if judged else None,
        "intercept_cents": _rounded(intercept) if judged else None,
        "slope_percent_of_mean": (
            _rounded(slope_percent) if judged and slope_percent is not None else None
        ),
        "direction": direction,
        "first_half_mean_done_cost_cents": _rounded(first) if first is not None else None,
        "second_half_mean_done_cost_cents": _rounded(second) if second is not None else None,
        "half_change_cents": (
            _rounded(second - first) if first is not None and second is not None else None
        ),
        "half_change_percent": (
            _rounded((second - first) * 100 / first)
            if first is not None and second is not None and first > 0
            else None
        ),
        "recent_momentum_cents": momentum,
        "peak_month": labels[peak] if peak is not None else None,
        "peak_done_cost_cents": costs[peak] if peak is not None else None,
        "trough_month": labels[trough] if trough is not None else None,
        "trough_done_cost_cents": costs[trough] if trough is not None else None,
        "_exact_slope_percent": slope_percent if judged else None,
    }


def entry_fields(
    months: list[dict[str, Any]],
    trend: Mapping[str, Any],
    fleet_trend: Mapping[str, Any],
    overdue: Mapping[str, int],
    *,
    cost_per_key: str,
    cost_per_divisor: int,
) -> dict[str, Any]:
    """The shared maintenance entry figures beside one scope's head.

    Outcome counts and rates, cost shares, downtime and the distinct
    asset/kind counts, then the open-overdue figures and the trend
    reading, in the order every maintenance entry reports them. The
    per-unit cost lands under the caller's key (per rentable asset,
    per kit component), ``None`` off a zero divisor.
    """
    done = _total(months, "done")
    cancelled = _total(months, "cancelled")
    resolved = done + cancelled
    fields: dict[str, Any] = dict(
        scheduled=_total(months, "scheduled"),
        in_progress=_total(months, "in_progress"),
        done=done,
        cancelled=cancelled,
        resolved=resolved,
        open_orders=_total(months, "scheduled") + _total(months, "in_progress"),
        completion_rate_percent=_percent(done, resolved),
        cancellation_rate_percent=_percent(cancelled, resolved),
        open_cost_cents=_total(months, "open_cost_cents"),
        cancelled_cost_cents=_total(months, "cancelled_cost_cents"),
        average_done_cost_cents=(
            _rounded(Fraction(int(trend["done_cost_cents"]), done)) if done else None
        ),
        share_of_done_cost_percent=_percent(
            int(trend["done_cost_cents"]), int(fleet_trend["done_cost_cents"])
        ),
    )
    fields[cost_per_key] = (
        _rounded(Fraction(int(trend["done_cost_cents"]), cost_per_divisor))
        if cost_per_divisor
        else None
    )
    fields.update(
        downtime_seconds=_total(months, "downtime_seconds"),
        max_downtime_seconds=max(int(month["max_downtime_seconds"]) for month in months),
        assets=len(set().union(*(month["assets"] for month in months))),
        kinds=len(set().union(*(month["kinds"] for month in months))),
        **overdue,
        **trend,
    )
    return fields


def month_entry(month: Mapping[str, Any], label: str) -> dict[str, Any]:
    """One depot-month as reported, sets counted."""
    return maintenance_month_entry(month, label)


def reasons(entry: Mapping[str, Any]) -> list[str]:
    """Deterministic flags beside one depot's maintenance figures."""
    no_rentable = int(entry["rentable_assets"]) == 0
    return maintenance_reasons(
        entry,
        head_extra=[] if entry["active"] else ["inactive_depot"],
        no_orders_extra=["no_rentable_assets"] if no_rentable else [],
        checks_extra=[(no_rentable, "no_rentable_assets")],
        empty_flag=False,
    )
