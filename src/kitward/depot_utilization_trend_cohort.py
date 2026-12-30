"""Cohort loading for the depot utilisation trend: the depot and
asset register reads, the three set-based interval queries
(booked, maintenance, transfers), and the per-asset exact
exposure-split accumulation into depot-month and fleet-month
buckets with booked, then maintenance, then transfer priority.
Assets registered at or after the window end, and retired or
lost assets, are excluded and counted; a category filter narrows
the assets counted everywhere. Read-only.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from kitward.category_utilization_trend_reading import blank_month as _blank_month
from kitward.store import Store
from kitward.trend_support import utilization_cohort_load as _load

RENTABLE = ("available", "maintenance")


@dataclass(frozen=True)
class CohortData:
    depots: list[dict[str, Any]]
    buckets: dict[str, list[dict[str, Any]]]
    fleet_buckets: list[dict[str, Any]]
    asset_counts: dict[str, int]
    excluded_retired: int
    excluded_future: int
    scoped_assets: int


def load(
    store: Store,
    start: datetime,
    end: datetime,
    months: list[tuple[str, datetime, datetime, bool]],
    *,
    category_filter: str | None = None,
) -> CohortData:
    (
        depots,
        buckets,
        fleet_buckets,
        asset_counts,
        _seen,
        excluded_retired,
        excluded_future,
        scoped_assets,
    ) = _load(
        store,
        start,
        end,
        months,
        register_query="SELECT code, name, active FROM depots ORDER BY code",
        group_field="depot_code",
        filter_field="category_code",
        filter_value=category_filter,
        rentable=RENTABLE,
        blank_month=_blank_month,
    )
    return CohortData(
        depots=depots,
        buckets=buckets,
        fleet_buckets=fleet_buckets,
        asset_counts=asset_counts,
        excluded_retired=excluded_retired,
        excluded_future=excluded_future,
        scoped_assets=scoped_assets,
    )
