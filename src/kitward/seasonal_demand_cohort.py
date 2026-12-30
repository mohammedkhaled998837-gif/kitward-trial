"""Seasonal demand cohort loading.

Window and filter validation plus the gross demand seconds per
category per UTC calendar month, clipped to the half-open window
and split at month boundaries, that the seasonal demand report
profiles.
"""

from __future__ import annotations

from datetime import datetime

from kitward.seasonality_loading import reservation_window_rows
from kitward.store import Store
from kitward.timeparse import parse_instant
from kitward.trend_support import aware_moment as moment  # noqa: F401
from kitward.trend_support import checked_limit as checked_limit
from kitward.trend_support import month_second_segments as month_segments


def demand_by_category_month(
    store: Store, starts: datetime, ends: datetime, category: str | None, depot: str | None
) -> dict[str, dict[tuple[int, int], int]]:
    """Gross demand seconds per category per (year, month), clipped."""
    rows = reservation_window_rows(
        store,
        starts,
        ends,
        category,
        depot,
        select=(
            "categories.code AS category_code, "
            "reservations.starts_at AS starts_at, reservations.ends_at AS ends_at"
        ),
    )
    demand: dict[str, dict[tuple[int, int], int]] = {}
    for row in rows:
        clipped_start = max(parse_instant(str(row["starts_at"])), starts)
        clipped_end = min(parse_instant(str(row["ends_at"])), ends)
        if clipped_start >= clipped_end:
            continue
        per_month = demand.setdefault(str(row["category_code"]), {})
        for year, month, seconds in month_segments(clipped_start, clipped_end):
            per_month[(year, month)] = per_month.get((year, month), 0) + seconds
    return demand
