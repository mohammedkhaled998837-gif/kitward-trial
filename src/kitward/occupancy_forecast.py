"""Committed occupancy forecast by depot and category.

Given the bookings and maintenance already on the books, how full will each
depot's fleet of each category be in each coming week, and where is it
already over-committed? Read-only; every figure checks by hand from the
weekly table. Weeks are UTC Monday-to-Monday, half-open; ``as_of`` floors
to its Monday, so week one is under way and endpoint touches count in
neither neighbour. Horizon 1-26 weeks.

A cell appears when it holds an asset of any status or has booked or
maintenance time in the horizon. Capacity is rentable assets
(``available``/``maintenance``) homed at the depot; retired/lost are
reported but never capacity, so a booking naming one is occupancy with no
fleet behind it. Booked time is ``confirmed``/``fulfilled`` lines only;
maintenance time is ``scheduled``/``in_progress`` orders. Gross
booked/maintenance asset-days count every line/order (double-booked counts
twice); occupied asset-days merge each asset's intervals first, the
difference being ``overlap_seconds``. Occupancy percent is occupied over
fleet-capacity seconds, ``None`` at zero fleet. Peak concurrent booked
counts lines, not assets.

A week is ``overbooked`` when peak lines exceed the fleet or occupied time
exceeds capacity (including any occupancy with no fleet), ``full`` at 95%+,
``tight`` at 85%+, else ``ok``; a cell takes its worst week. Rollups sum
exact cell seconds (capacity-weighted, reconciling) and sweep peak
concurrency from the underlying lines.

Limits: assets count at current home depot/category (no register history;
live transfers do not re-attribute), and only booked demand is forecast.
Arithmetic is exact; asset-days/averages round half-up to four decimals,
percents to two. Fractional seconds are refused (second-precision store).
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any

from kitward.errors import NotFoundError, ValidationError
from kitward.markers import stored_moment
from kitward.occupancy_forecast_cohort import load as _load_cohort
from kitward.occupancy_forecast_week import _SECONDS_PER_DAY as _SECONDS_PER_DAY
from kitward.occupancy_forecast_week import (
    _SECONDS_PER_WEEK,
    _WEEK,
    _days,
    _peak_concurrent,
    _Week,
    _week_row,
)
from kitward.occupancy_forecast_week import _merged_seconds as _merged_seconds
from kitward.occupancy_forecast_week import _rounded as _rounded
from kitward.occupancy_forecast_week import _status as _status
from kitward.store import Store, utc_now
from kitward.timeparse import format_instant
from kitward.trend_support import percent as _percent
from kitward.validation import require_code

Instant = datetime | str

_RENTABLE_STATUSES = ("available", "maintenance")
_STATUS_RANK = {"ok": 0, "tight": 1, "full": 2, "overbooked": 3}


def _checked_horizon(value: int) -> int:
    # Never render the value: absurd digit counts must refuse typed.
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 26:
        raise ValidationError("horizon_weeks must be a whole number from 1 to 26", code="bad_int")
    return value


def _rollup(
    cells: list[dict[str, Any]], exact: list[dict[str, int]], horizon_weeks: int, peak_booked: int
) -> dict[str, Any]:
    fleet = sum(entry["fleet_size"] for entry in exact)
    booked = sum(entry["booked_seconds"] for entry in exact)
    maintenance = sum(entry["maintenance_seconds"] for entry in exact)
    occupied = sum(entry["occupied_seconds"] for entry in exact)
    capacity = fleet * horizon_weeks * _SECONDS_PER_WEEK
    statuses = [str(cell["status"]) for cell in cells]
    return {
        "cell_count": len(cells),
        "fleet_size": fleet,
        "booked_asset_days": _days(booked),
        "maintenance_asset_days": _days(maintenance),
        "occupied_asset_days": _days(occupied),
        "average_occupancy_percent": _percent(occupied, capacity),
        "peak_concurrent_booked": peak_booked,
        "overbooked_cells": statuses.count("overbooked"),
        "full_cells": statuses.count("full"),
        "tight_cells": statuses.count("tight"),
        "status": max(statuses, key=lambda status: _STATUS_RANK[status], default="ok"),
    }


def _selected(
    rows: list[dict[str, Any]], code: str | None, field_name: str, label: str
) -> list[dict[str, Any]]:
    if code is None:
        return rows
    wanted = require_code(code, field=field_name)
    chosen = [row for row in rows if row["code"] == wanted]
    if not chosen:
        raise NotFoundError(f"no {label} with code {wanted!r}", code=f"{label}_not_found")
    return chosen


def occupancy_forecast(
    store: Store,
    *,
    as_of: Instant | None = None,
    horizon_weeks: int = 4,
    depot_code: str | None = None,
    category_code: str | None = None,
) -> dict[str, Any]:
    """Weekly committed occupancy per depot/category cell (see module
    docstring). Filters must name registered records. Read-only."""
    horizon = _checked_horizon(horizon_weeks)
    if isinstance(as_of, str) and "," in (as_of.partition("T")[2] or as_of.partition(" ")[2]):
        # stored_moment refuses dot fractions; comma fractions are the
        # same whole-second violation and must not truncate silently.
        raise ValidationError("as_of must be a whole-second instant", code="bad_time")
    anchor = stored_moment(as_of, field="as_of") if as_of is not None else utc_now()
    try:
        monday = anchor - timedelta(days=anchor.weekday())
        horizon_start = monday.replace(hour=0, minute=0, second=0, microsecond=0)
        horizon_end = horizon_start + horizon * _WEEK
    except OverflowError as exc:
        raise ValidationError(
            "as_of plus horizon_weeks is beyond the last representable instant",
            code="bad_time",
        ) from exc

    depots = _selected(
        store.fetch_all("SELECT id, code, name, active FROM depots ORDER BY code"),
        depot_code,
        "depot_code",
        "depot",
    )
    categories = _selected(
        store.fetch_all("SELECT id, code, name FROM categories ORDER BY code"),
        category_code,
        "category_code",
        "category",
    )
    depot_ids = {int(row["id"]) for row in depots}
    category_ids = {int(row["id"]) for row in categories}

    cohort = _load_cohort(store, depot_ids, category_ids, horizon, horizon_start, horizon_end)
    status_counts = cohort.status_counts
    weeks_by_cell = cohort.weeks_by_cell
    depot_lines = cohort.depot_lines
    category_lines = cohort.category_lines
    all_lines = cohort.all_lines

    def cell_weeks(cell: tuple[int, int]) -> list[_Week]:
        return weeks_by_cell.setdefault(cell, [_Week() for _ in range(horizon)])

    cells: list[dict[str, Any]] = []
    cell_keys: list[tuple[int, int]] = []
    exact_by_cell: dict[tuple[int, int], dict[str, int]] = {}
    for depot in depots:
        for category in categories:
            cell = (int(depot["id"]), int(category["id"]))
            counts = status_counts.get(cell, {})
            if not counts and cell not in weeks_by_cell:
                continue
            fleet = sum(counts.get(status, 0) for status in _RENTABLE_STATUSES)
            week_rows: list[dict[str, Any]] = []
            occupied_total = 0
            for index, week in enumerate(cell_weeks(cell)):
                row, occupied = _week_row(week, horizon_start + index * _WEEK, fleet)
                week_rows.append(row)
                occupied_total += occupied
            booked_total = sum(week.booked_seconds for week in cell_weeks(cell))
            maintenance_total = sum(week.maintenance_seconds for week in cell_weeks(cell))
            peak_week = max(week_rows, key=lambda row: int(row["occupied_seconds"]), default=None)
            statuses = [str(row["status"]) for row in week_rows]
            exact_by_cell[cell] = {
                "fleet_size": fleet,
                "booked_seconds": booked_total,
                "maintenance_seconds": maintenance_total,
                "occupied_seconds": occupied_total,
            }
            cell_keys.append(cell)
            cells.append(
                {
                    "depot_code": depot["code"],
                    "depot_name": depot["name"],
                    "depot_active": bool(depot["active"]),
                    "category_code": category["code"],
                    "category_name": category["name"],
                    "fleet_size": fleet,
                    "available_assets": counts.get("available", 0),
                    "maintenance_assets": counts.get("maintenance", 0),
                    "retired_assets": counts.get("retired", 0),
                    "lost_assets": counts.get("lost", 0),
                    "weeks": week_rows,
                    "booked_asset_days": _days(booked_total),
                    "maintenance_asset_days": _days(maintenance_total),
                    "occupied_asset_days": _days(occupied_total),
                    "average_occupancy_percent": _percent(
                        occupied_total, fleet * horizon * _SECONDS_PER_WEEK
                    ),
                    "peak_occupancy_percent": peak_week["occupancy_percent"] if peak_week else None,
                    "peak_week_start": (
                        peak_week["week_start"] if peak_week and occupied_total else None
                    ),
                    "peak_concurrent_booked": max(
                        (int(row["peak_concurrent_booked"]) for row in week_rows), default=0
                    ),
                    "overbooked_weeks": statuses.count("overbooked"),
                    "full_weeks": statuses.count("full"),
                    "tight_weeks": statuses.count("tight"),
                    "status": max(statuses, key=lambda status: _STATUS_RANK[status], default="ok"),
                }
            )

    def scoped(depot_id: int | None, category_id: int | None) -> dict[str, Any]:
        pairs = [
            (cell, exact_by_cell[key])
            for cell, key in zip(cells, cell_keys, strict=True)
            if (depot_id is None or key[0] == depot_id)
            and (category_id is None or key[1] == category_id)
        ]
        lines = (
            depot_lines.get(depot_id, [])
            if depot_id is not None
            else category_lines.get(category_id or 0, [])
        )
        return _rollup(
            [cell for cell, _exact in pairs],
            [exact for _cell, exact in pairs],
            horizon,
            _peak_concurrent(lines),
        )

    by_depot = [
        {
            "depot_code": depot["code"],
            "depot_name": depot["name"],
            "depot_active": bool(depot["active"]),
            **scoped(int(depot["id"]), None),
        }
        for depot in depots
    ]
    by_category = [
        {
            "category_code": category["code"],
            "category_name": category["name"],
            **scoped(None, int(category["id"])),
        }
        for category in categories
    ]
    totals = _rollup(cells, list(exact_by_cell.values()), horizon, _peak_concurrent(all_lines))
    return {
        "as_of": format_instant(anchor),
        "horizon_start": format_instant(horizon_start),
        "horizon_end": format_instant(horizon_end),
        "horizon_weeks": horizon,
        "cells": cells,
        "by_depot": by_depot,
        "by_category": by_category,
        "totals": totals,
        "overbooked_cells": [
            f"{c['depot_code']}/{c['category_code']}" for c in cells if c["status"] == "overbooked"
        ],
    }


def occupancy_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flatten to one row per cell/week for CSV/table; foreign
    mappings are refused rather than guessed at."""
    cells = report.get("cells") if isinstance(report, Mapping) else None
    if not isinstance(cells, list):
        raise ValidationError("report must come from occupancy_forecast", code="bad_report")
    rows: list[dict[str, Any]] = []
    for cell in cells:
        if not isinstance(cell, Mapping) or not isinstance(cell.get("weeks"), list):
            raise ValidationError("report must come from occupancy_forecast", code="bad_report")
        for week in cell["weeks"]:
            if not isinstance(week, Mapping):
                raise ValidationError("report must come from occupancy_forecast", code="bad_report")
            row = {key: cell[key] for key in ("depot_code", "category_code", "fleet_size")}
            row.update(
                {
                    key: week[key]
                    for key in (
                        "week_start",
                        "week_end",
                        "reservation_lines",
                        "booked_asset_days",
                        "maintenance_asset_days",
                        "occupied_asset_days",
                        "occupancy_percent",
                        "peak_concurrent_booked",
                        "status",
                    )
                }
            )
            rows.append(row)
    return rows
