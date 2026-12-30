"""Cohort loading for the category demand trend report."""

from __future__ import annotations

from datetime import datetime

from kitward.asset_report_support import depot_filter as depot_filter
from kitward.store import Store
from kitward.trend_support import demand_query


def demand(
    store: Store,
    starts: datetime,
    ends: datetime,
    month_index: dict[tuple[int, int], int],
    depot: str | None,
) -> tuple[dict[str, list[int]], dict[str, list[set[int]]], list[set[int]]]:
    """Demand seconds and distinct reservations per category-month."""
    return demand_query(
        store,
        starts,
        ends,
        month_index,
        "categories.code",
        "category_code",
        (("depots.code", depot),),
    )
