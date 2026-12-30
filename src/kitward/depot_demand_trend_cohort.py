"""Cohort loading for the depot demand trend.

Validation, trend reading and report assembly live in
``depot_demand_trend`` and ``depot_demand_trend_reading``; this module
owns the month splitting and the set-based demand query behind them.
"""

from __future__ import annotations

from datetime import datetime

from kitward.store import Store, registered_code
from kitward.trend_support import demand_query
from kitward.trend_support import month_second_segments as month_segments

__all__ = ["category_filter", "demand", "month_segments"]


def category_filter(store: Store, category_code: str | None) -> str | None:
    if category_code is None:
        return None
    return registered_code(store, "categories", category_code, field="category_code")


def demand(
    store: Store,
    starts: datetime,
    ends: datetime,
    month_index: dict[tuple[int, int], int],
    category: str | None,
) -> tuple[dict[str, list[int]], dict[str, list[set[int]]], list[set[int]]]:
    """Demand seconds and distinct reservations per depot-month."""
    return demand_query(
        store,
        starts,
        ends,
        month_index,
        "depots.code",
        "depot_code",
        (("categories.code", category),),
    )
