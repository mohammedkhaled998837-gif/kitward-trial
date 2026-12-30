"""Cohort loading for the category utilisation trend.

Reads the category register and every asset, loads the booked,
maintenance and transfer intervals overlapping the window, and
accumulates each scoped asset's exact exposure split into its
category-month and fleet-month buckets. Assets registered at or
after the window end, and retired or lost assets, are excluded
and counted; a depot filter narrows assets everywhere. The
report module owns validation, trend reading and assembly.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from kitward.asset_report_support import RENTABLE as RENTABLE
from kitward.category_utilization_trend_reading import blank_month as _blank_month
from kitward.store import Store
from kitward.trend_support import utilization_cohort_load as _load


@dataclass(frozen=True)
class CohortData:
    """Loaded buckets and counts for one trend window."""

    categories: list[dict[str, Any]]
    buckets: dict[str, list[dict[str, Any]]]
    fleet_buckets: list[dict[str, Any]]
    asset_counts: dict[str, int]
    depots_seen: dict[str, set[str]]
    excluded_retired: int
    excluded_future: int
    scoped_assets: int


def load(
    store: Store,
    start: datetime,
    end: datetime,
    months: list[tuple[str, datetime, datetime, bool]],
    *,
    depot_filter: str | None = None,
) -> CohortData:
    """Accumulate category-month and fleet-month buckets; read-only."""
    (
        categories,
        buckets,
        fleet_buckets,
        asset_counts,
        depots_seen,
        excluded_retired,
        excluded_future,
        scoped_assets,
    ) = _load(
        store,
        start,
        end,
        months,
        register_query="SELECT code, name FROM categories ORDER BY code",
        group_field="category_code",
        filter_field="depot_code",
        filter_value=depot_filter,
        rentable=RENTABLE,
        blank_month=_blank_month,
        seen_field="depot_code",
    )
    return CohortData(
        categories=categories,
        buckets=buckets,
        fleet_buckets=fleet_buckets,
        asset_counts=asset_counts,
        depots_seen=depots_seen,
        excluded_retired=excluded_retired,
        excluded_future=excluded_future,
        scoped_assets=scoped_assets,
    )
