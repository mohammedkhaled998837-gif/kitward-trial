"""Cohort loading for the occupancy forecast.

Split from kitward.occupancy_forecast at the loading seam: the asset
register read (each in-scope asset's depot/category cell and the
per-cell status counts), then the booked and maintenance interval
loads clipped to the horizon and split into per-cell weeks, with the
booked pieces kept per depot, per category and overall for the peak
concurrency sweeps. Validation, cell assembly and rollups stay in the
parent module.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from kitward.occupancy_forecast_week import Interval, _add_interval, _Week
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant


@dataclass(frozen=True)
class CohortData:
    status_counts: dict[tuple[int, int], dict[str, int]]
    weeks_by_cell: dict[tuple[int, int], list[_Week]]
    depot_lines: dict[int, list[Interval]]
    category_lines: dict[int, list[Interval]]
    all_lines: list[Interval]


def load(
    store: Store,
    depot_ids: set[int],
    category_ids: set[int],
    horizon: int,
    horizon_start: datetime,
    horizon_end: datetime,
) -> CohortData:
    asset_cell: dict[int, tuple[int, int]] = {}
    status_counts: dict[tuple[int, int], dict[str, int]] = {}
    for row in store.fetch_all("SELECT id, depot_id, category_id, status FROM assets"):
        depot_id, category_id = int(row["depot_id"]), int(row["category_id"])
        if depot_id not in depot_ids or category_id not in category_ids:
            continue
        asset_cell[int(row["id"])] = (depot_id, category_id)
        counts = status_counts.setdefault((depot_id, category_id), {})
        counts[str(row["status"])] = counts.get(str(row["status"]), 0) + 1

    weeks_by_cell: dict[tuple[int, int], list[_Week]] = {}

    def cell_weeks(cell: tuple[int, int]) -> list[_Week]:
        return weeks_by_cell.setdefault(cell, [_Week() for _ in range(horizon)])

    depot_lines: dict[int, list[Interval]] = {}  # pieces per scope, for peak sweep
    category_lines: dict[int, list[Interval]] = {}
    all_lines: list[Interval] = []

    start_text, end_text = format_instant(horizon_start), format_instant(horizon_end)
    bounds = (start_text, end_text, end_text, start_text)
    line_rows = store.fetch_all(
        "SELECT rl.asset_id AS asset_id, MAX(r.starts_at, ?) AS clipped_start, "
        "MIN(r.ends_at, ?) AS clipped_end FROM reservation_lines rl "
        "JOIN reservations r ON r.id = rl.reservation_id "
        "WHERE r.status IN ('confirmed', 'fulfilled') "
        "AND r.starts_at < ? AND r.ends_at > ?",
        bounds,
    )

    def load_rows(rows: list[dict[str, Any]], *, maintenance: bool) -> None:
        for row in rows:
            asset_id = int(row["asset_id"])
            cell = asset_cell.get(asset_id)
            if cell is None:
                continue
            pieces = _add_interval(
                cell_weeks(cell),
                horizon_start,
                asset_id,
                parse_instant(str(row["clipped_start"])),
                parse_instant(str(row["clipped_end"])),
                maintenance=maintenance,
            )
            if not maintenance:
                for _index, piece in pieces:
                    depot_lines.setdefault(cell[0], []).append(piece)
                    category_lines.setdefault(cell[1], []).append(piece)
                    all_lines.append(piece)

    load_rows(line_rows, maintenance=False)
    load_rows(
        store.fetch_all(
            "SELECT asset_id, MAX(starts_at, ?) AS clipped_start, "
            "MIN(ends_at, ?) AS clipped_end FROM maintenance_orders "
            "WHERE status IN ('scheduled', 'in_progress') "
            "AND starts_at < ? AND ends_at > ?",
            bounds,
        ),
        maintenance=True,
    )
    return CohortData(
        status_counts=status_counts,
        weeks_by_cell=weeks_by_cell,
        depot_lines=depot_lines,
        category_lines=category_lines,
        all_lines=all_lines,
    )
