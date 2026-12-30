"""Customer entry shaping for the maintenance trend report."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from kitward.asset_cancellation_trend import _total
from kitward.category_demand_trend import _percent
from kitward.customer_maintenance_trend_cohort import (
    EXPENSIVE_CENTS as _EXPENSIVE_CENTS,
)
from kitward.customer_maintenance_trend_cohort import (
    SEVERE_DOWNTIME_SECONDS as _SEVERE_DOWNTIME_SECONDS,
)
from kitward.customer_maintenance_trend_cohort import month as _month
from kitward.depot_maintenance_trend_reading import DIRECTIONS
from kitward.depot_maintenance_trend_reading import trend as _trend
from kitward.scoped_trend_support import direction_counts as _direction_counts
from kitward.scoped_trend_support import maintenance_month_entry as _maintenance_month_entry
from kitward.scoped_trend_support import per_unit as _per_unit
from kitward.scoped_trend_support import rank_entries as _rank_entries


def ratio(numerator: int, denominator: int) -> float | None:
    """Exact ratio rounded for presentation, None off a zero base."""
    return _per_unit(numerator, denominator)


def month_entry(month: Mapping[str, Any], label: str) -> dict[str, Any]:
    """One customer-month as reported, sets counted."""
    return _maintenance_month_entry(
        month,
        label,
        extra_keys=("max_done_cost_cents", "returns"),
        set_keys=("assets", "kinds", "rentals"),
        return_ratio=True,
    )


def reasons(entry: Mapping[str, Any]) -> list[str]:
    """Deterministic flags beside one customer's maintenance figures."""
    direction = str(entry["direction"])
    flags = ["blocked_customer"] if entry["blocked"] else []
    if direction == "no_orders":
        return [*flags, "no_orders"]
    resolved = int(entry["resolved"])
    checks = (
        (direction in ("strong_worsening", "worsening"), "cost_worsening"),
        (direction in ("strong_improvement", "improving"), "cost_improving"),
        (direction == "no_done_cost", "no_done_cost"),
        (resolved >= 4 and int(entry["cancelled"]) * 4 >= resolved, "high_cancellation"),
        (int(entry["max_downtime_seconds"]) >= _SEVERE_DOWNTIME_SECONDS, "severe_downtime"),
        (int(entry["max_done_cost_cents"]) >= _EXPENSIVE_CENTS, "expensive_order"),
        (int(entry["assets"]) == 1 and int(entry["orders"]) >= 4, "single_asset"),
        (int(entry["returns"]) == 0, "no_returns_in_window"),
    )
    flags += [name for applies, name in checks if applies]
    if int(entry["open_overdue"]) > 0:
        flags.append("open_overdue")
    return flags


def customer_entries(
    customers: Sequence[Mapping[str, Any]],
    per_customer: Mapping[str, list[dict[str, Any]]],
    *,
    labels: Sequence[str],
    fleet_trend: Mapping[str, Any],
    overdue: Mapping[str, Mapping[str, int]],
) -> tuple[list[dict[str, Any]], dict[str, int], dict[str, Any] | None]:
    """Ranked customer entries, direction counts, and fastest worsening."""
    entries: list[dict[str, Any]] = []
    for customer in customers:
        code = str(customer["code"])
        months = per_customer.get(code, [_month() for _ in labels])
        trend = _trend(months, list(labels))
        done, cancelled = _total(months, "done"), _total(months, "cancelled")
        resolved, returns = done + cancelled, _total(months, "returns")
        entry: dict[str, Any] = dict(
            customer_code=code,
            blocked=bool(customer["blocked"]),
            months_touched=len(labels),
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
            max_done_cost_cents=max(int(m["max_done_cost_cents"]) for m in months),
            average_done_cost_cents=ratio(int(trend["done_cost_cents"]), done),
            share_of_done_cost_percent=_percent(
                int(trend["done_cost_cents"]), int(fleet_trend["done_cost_cents"])
            ),
            downtime_seconds=_total(months, "downtime_seconds"),
            max_downtime_seconds=max(int(m["max_downtime_seconds"]) for m in months),
            assets=len(set().union(*(m["assets"] for m in months))),
            kinds=len(set().union(*(m["kinds"] for m in months))),
            returns=returns,
            attributed_rentals=len(set().union(*(m["rentals"] for m in months))),
            orders_per_100_returns=ratio(int(trend["orders"]) * 100, returns),
            done_cost_per_return_cents=ratio(int(trend["done_cost_cents"]), returns),
            **overdue.get(code, {"open_overdue": 0, "open_overdue_max_seconds": 0}),
            **trend,
        )
        entry["months"] = [month_entry(months[pos], labels[pos]) for pos in range(len(labels))]
        entry["reasons"] = reasons(entry)
        entries.append(entry)
    entries = _rank_entries(
        entries, lambda e: (-int(e["done_cost_cents"]), -int(e["orders"]), e["customer_code"])
    )
    rated = [e for e in entries if e["_exact_slope_percent"] is not None]
    fastest = (
        max(rated, key=lambda e: (e["_exact_slope_percent"], -int(e["rank"]))) if rated else None
    )
    direction_counts = _direction_counts(entries, DIRECTIONS)
    for entry in entries:
        del entry["_exact_slope_percent"]
    return entries, direction_counts, fastest
