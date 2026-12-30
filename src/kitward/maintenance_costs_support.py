"""Support helpers for the maintenance cost report.

Split from kitward.maintenance_costs at the support seam: instant
boundary checks, exact ratio presentation, and the figure buckets
every asset, category and total row is finished from.
"""

from __future__ import annotations

from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from kitward.timeparse import aware_instant, parse_instant
from kitward.trend_support import percent as percent

Instant = datetime | str

# Default span within which a same-kind failure counts as a repeat.
DEFAULT_REPEAT_WINDOW_DAYS = 90


def ratio(part: int, total: int) -> float | None:
    """``part / total`` to two decimals, half-up; ``None`` over zero."""
    if total <= 0:
        return None
    return float((Decimal(part) / Decimal(total)).quantize(Decimal("0.01"), ROUND_HALF_UP))


def instant(value: Instant, *, field: str) -> datetime:
    """An aware instant from a datetime or ISO text, fractions refused.

    Storage is second-precision, so a fractional instant is refused
    rather than truncated across a window edge.
    """
    return aware_instant(value, field=field, fractional="refuse_keep")


def stored(text: str) -> datetime:
    return parse_instant(text)


def blank() -> dict[str, Any]:
    return {
        "maintenance_orders": 0,
        "maintenance_cost_cents": 0,
        "open_orders": 0,
        "committed_cents": 0,
        "downtime_seconds": 0,
        "meter_hours": 0,
        "meter_readings": 0,
        "rental_count": 0,
        "rental_revenue_cents": 0,
        "repeat_failures": 0,
        "kinds": {},
    }


def finish(figures: dict[str, Any], window_seconds: int, asset_count: int = 1) -> dict[str, Any]:
    """Derived ratios and kind rows for one asset, category or total."""
    kinds = [
        {
            "kind": entry["kind"],
            "orders": entry["orders"],
            "cost_cents": entry["cost_cents"],
            "downtime_seconds": entry["downtime_seconds"],
            "repeat_failures": entry["repeat_failures"],
        }
        for entry in figures["kinds"].values()
    ]
    kinds.sort(key=lambda entry: (-entry["cost_cents"], entry["kind"].casefold()))
    cost = int(figures["maintenance_cost_cents"])
    revenue = int(figures["rental_revenue_cents"])
    return {
        "maintenance_orders": figures["maintenance_orders"],
        "maintenance_cost_cents": cost,
        "average_order_cost_cents": ratio(cost, int(figures["maintenance_orders"])),
        "open_orders": figures["open_orders"],
        "committed_cents": figures["committed_cents"],
        "downtime_seconds": figures["downtime_seconds"],
        "downtime_days": ratio(int(figures["downtime_seconds"]), 86400),
        "downtime_percent": percent(int(figures["downtime_seconds"]), window_seconds * asset_count),
        "meter_hours": figures["meter_hours"],
        "meter_readings": figures["meter_readings"],
        "cost_per_meter_hour_cents": ratio(cost, int(figures["meter_hours"])),
        "rental_count": figures["rental_count"],
        "rental_revenue_cents": revenue,
        "net_cents": revenue - cost,
        "cost_to_revenue_percent": percent(cost, revenue),
        "repeat_failures": figures["repeat_failures"],
        "has_repeat_failure": figures["repeat_failures"] > 0,
        "by_kind": kinds,
        "repeat_kinds": [entry for entry in kinds if entry["repeat_failures"] > 0],
    }


def absorb(target: dict[str, Any], source: dict[str, Any]) -> None:
    """Add one asset's raw figures into a category or total bucket."""
    for field in (
        "maintenance_orders",
        "maintenance_cost_cents",
        "open_orders",
        "committed_cents",
        "downtime_seconds",
        "meter_hours",
        "meter_readings",
        "rental_count",
        "rental_revenue_cents",
        "repeat_failures",
    ):
        target[field] += source[field]
    for key, entry in source["kinds"].items():
        bucket = target["kinds"].setdefault(
            key,
            {
                "kind": entry["kind"],
                "orders": 0,
                "cost_cents": 0,
                "downtime_seconds": 0,
                "repeat_failures": 0,
            },
        )
        for field in ("orders", "cost_cents", "downtime_seconds", "repeat_failures"):
            bucket[field] += entry[field]
