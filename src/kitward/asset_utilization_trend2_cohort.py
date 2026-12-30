"""Loading the monthly utilisation cohort: assets and their intervals.

One asset register read in code order, then set-based interval reads
for booked lines, maintenance orders and transfers overlapping the
window, plus the scheduled/planned counts kept beside the figures.
The report module stays validation, reading and assembly only.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from kitward.asset_report_support import scoped_assets as _scoped_assets
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.trend_support import Interval
from kitward.trend_support import utilization_intervals as _intervals


@dataclass(frozen=True)
class CohortData:
    """Everything the report assembly reads from the store, loaded once."""

    asset_rows: list[dict[str, Any]]
    booked_raw: dict[int, list[Interval]]
    maintenance: dict[int, list[Interval]]
    transfers: dict[int, list[Interval]]
    scheduled: dict[int, int]
    planned: dict[int, int]


def load(store: Store, start: datetime, end: datetime) -> CohortData:
    """Load the asset register and window-overlapping intervals beside it."""
    bounds = (format_instant(end), format_instant(start))
    asset_rows = _scoped_assets(
        store,
        "a.id AS asset_id, a.code, a.name, a.status, "
        "a.created_at, d.code AS depot_code, "
        "c.code AS category_code",
    )

    booked_raw, maintenance, transfers = _intervals(store, start, end)

    def counted(table: str, status: str) -> dict[int, int]:
        rows = store.fetch_all(
            f"SELECT asset_id, COUNT(*) AS n FROM {table} "  # noqa: S608
            "WHERE status = ? AND starts_at < ? AND ends_at > ? GROUP BY asset_id",
            (status, bounds[0], bounds[1]),
        )
        return {int(row["asset_id"]): int(row["n"]) for row in rows}

    scheduled = counted("maintenance_orders", "scheduled")
    planned = counted("transfers", "planned")
    return CohortData(
        asset_rows=asset_rows,
        booked_raw=booked_raw,
        maintenance=maintenance,
        transfers=transfers,
        scheduled=scheduled,
        planned=planned,
    )
