"""Depot capacity utilisation: yard occupancy over time vs limits.

The capacity report is a snapshot; this is the time-weighted question
behind it -- over a half-open window, how full was each yard, when did
it peak, and how long over its limit? Limits are the caller's, in the
shape ``depot_capacity.validate_limits`` accepts; absent means
unlimited (utilisation ``None``) and zero means "none here". Occupancy
is physical presence at the current home depot from the later of window
start and registration, except while out on hire (unreturned absent to
the window end) or in transit (dispatched absent until received;
received absent for its span; planned/cancelled move nothing).
Home/category are current register values, as in the inventory report;
retired/lost and not-yet-registered assets are excluded and counted.

Exact asset-seconds throughout; pooled peaks sweep presence intervals,
never sum cell peaks. Read-only."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, time, timedelta, timezone
from fractions import Fraction
from typing import Any

from kitward.depot_capacity_utilization_pools import BANDS as _BANDS
from kitward.depot_capacity_utilization_pools import DAY as _DAY
from kitward.depot_capacity_utilization_pools import RENTABLE as _RENTABLE
from kitward.depot_capacity_utilization_pools import Instant
from kitward.depot_capacity_utilization_pools import absences as _absences
from kitward.depot_capacity_utilization_pools import checked_limits as _checked_limits
from kitward.depot_capacity_utilization_pools import clip as _clip
from kitward.depot_capacity_utilization_pools import clipped as _clipped
from kitward.depot_capacity_utilization_pools import days as _days
from kitward.depot_capacity_utilization_pools import moment as _moment
from kitward.depot_capacity_utilization_pools import pool as _pool
from kitward.depot_capacity_utilization_pools import require_registered as _require_registered
from kitward.depot_capacity_utilization_pools import rounded as _rounded
from kitward.depot_capacity_utilization_pools import subtract as _subtract
from kitward.depot_capacity_utilization_pools import sweep as _sweep
from kitward.errors import ValidationError
from kitward.scoped_trend_support import interval_seconds as _seconds
from kitward.scoped_trend_support import merged_intervals as _merged
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant

__all__ = [
    "Instant",
    "capacity_utilization_report",
    "capacity_utilization_rows",
    "depot_capacity_utilization",
]


def capacity_utilization_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    limits: Mapping[str, Mapping[str, int]],
    *,
    depot_code: str | None = None,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Yard occupancy utilisation per depot and category. Read-only.

    Depots rank by exact limited peak utilisation, unrated last; every
    depot appears with a cell wherever a limit or counted asset sits.
    Filters narrow totals and the daily series too; ``limit`` caps the
    ranked depot list only."""
    start, end = _moment(starts_at, field="starts_at"), _moment(ends_at, field="ends_at")
    if end <= start or end - start > timedelta(days=3_660):
        raise ValidationError("window must be positive and at most 3660 days", code="bad_window")
    if limit is not None and (
        isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000
    ):
        raise ValidationError("limit must be a whole number from 1 to 1000", code="bad_int")
    checked = _checked_limits(store, limits)
    depot_filter = (
        None
        if depot_code is None
        else _require_registered(store, "depots", depot_code, field="depot_code")
    )
    category_filter = (
        None
        if category_code is None
        else _require_registered(store, "categories", category_code, field="category_code")
    )
    hire, transit = _absences(store, start, end)
    depots = store.fetch_all("SELECT code, name, active FROM depots ORDER BY code")
    categories = store.fetch_all("SELECT code, name FROM categories ORDER BY code")

    cells: dict[tuple[str, str], dict[str, Any]] = {}
    excluded = {"retired_lost_count": 0, "not_in_service_count": 0}
    hire_absent = transit_absent = 0
    for row in store.fetch_all(
        "SELECT a.id, a.status, a.created_at, d.code AS depot_code, "
        "c.code AS category_code FROM assets a JOIN depots d ON d.id = a.depot_id "
        "JOIN categories c ON c.id = a.category_id ORDER BY a.code"
    ):
        depot_name, category_name = str(row["depot_code"]), str(row["category_code"])
        if depot_filter is not None and depot_name != depot_filter:
            continue
        if category_filter is not None and category_name != category_filter:
            continue
        created = parse_instant(str(row["created_at"]), field="created_at")
        if created >= end:
            excluded["not_in_service_count"] += 1
            continue
        if str(row["status"]) not in _RENTABLE:
            excluded["retired_lost_count"] += 1
            continue
        exposure = (max(start, created), end)
        asset_id = int(row["id"])
        hire_clipped = _clipped(hire, asset_id, exposure)
        absent = _merged(hire_clipped + _clipped(transit, asset_id, exposure))
        # Hire absence is attributed first; transit takes the rest.
        hire_seconds = _seconds(_merged(hire_clipped))
        hire_absent += hire_seconds
        transit_absent += _seconds(absent) - hire_seconds
        cell = cells.setdefault(
            (depot_name, category_name),
            {"intervals": [], "asset_count": 0, "exposure_seconds": 0, "absent_seconds": 0},
        )
        cell["intervals"].extend(_subtract(exposure, absent))
        cell["asset_count"] += 1
        cell["exposure_seconds"] += int((exposure[1] - exposure[0]).total_seconds())
        cell["absent_seconds"] += _seconds(absent)

    def pooled(keys: list[tuple[str, str]], pool_limit: int | None) -> dict[str, Any]:
        found = [cells[key] for key in keys if key in cells]
        return _pool(
            [interval for cell in found for interval in cell["intervals"]],
            start,
            end,
            pool_limit,
            sum(cell["asset_count"] for cell in found),
            sum(cell["exposure_seconds"] for cell in found),
            sum(cell["absent_seconds"] for cell in found),
        )

    depot_rows: list[dict[str, Any]] = []
    for depot in depots:
        depot_name = str(depot["code"])
        if depot_filter is not None and depot_name != depot_filter:
            continue
        depot_limits = checked.get(depot_name, {})
        category_rows: list[dict[str, Any]] = []
        for category in categories:
            category_name = str(category["code"])
            if category_filter is not None and category_name != category_filter:
                continue
            cell_limit = depot_limits.get(category_name)
            found = cells.get((depot_name, category_name))
            if cell_limit is None and (found is None or not found["asset_count"]):
                continue
            category_rows.append(
                {
                    "category_code": category_name,
                    "category_name": str(category["name"]),
                    **pooled([(depot_name, category_name)], cell_limit),
                }
            )
        limited_rows = [row for row in category_rows if row["limit"] is not None]
        limited = pooled(
            [(depot_name, row["category_code"]) for row in limited_rows],
            sum(row["limit"] for row in limited_rows) if limited_rows else None,
        )
        total = pooled([(depot_name, row["category_code"]) for row in category_rows], None)
        reasons = [
            reason
            for reason, applies in (
                ("inactive_depot", not depot["active"]),
                ("peak_over_limit", limited["band"] == "over_capacity"),
                ("sustained_over_limit", (limited["over_limit_seconds"] or 0) >= _DAY),
                ("near_capacity", limited["band"] == "critical"),
                ("no_limit", limited["limit"] is None),
                (
                    "unlimited_categories",
                    any(row["limit"] is None and row["asset_count"] for row in category_rows),
                ),
                ("empty_yard", total["peak_occupancy"] == 0),
            )
            if applies
        ]
        depot_rows.append(
            {
                "code": depot_name,
                "name": str(depot["name"]),
                "active": bool(depot["active"]),
                "categories": category_rows,
                "limited": limited,
                "total": total,
                "band": limited["band"],
                "reasons": reasons,
            }
        )

    def rank_key(row: dict[str, Any]) -> tuple[int, Fraction, Fraction, str]:
        limited = row["limited"]
        if not limited["limit"]:
            return (1, Fraction(0), Fraction(0), row["code"])
        return (
            0,
            -Fraction(limited["peak_occupancy"], limited["limit"]),
            -Fraction(limited["occupied_seconds"], limited["capacity_asset_seconds"]),
            row["code"],
        )

    depot_rows.sort(key=rank_key)
    for rank, row in enumerate(depot_rows, start=1):
        row["rank"] = rank

    all_keys = [
        (row["code"], cell["category_code"]) for row in depot_rows for cell in row["categories"]
    ]
    limited_keys = [
        (row["code"], cell["category_code"])
        for row in depot_rows
        for cell in row["categories"]
        if cell["limit"] is not None
    ]
    fleet_limit = sum(
        cell["limit"] for row in depot_rows for cell in row["categories"] if cell["limit"]
    )
    fleet_limited = pooled(limited_keys, fleet_limit if limited_keys else None)
    fleet_total = pooled(all_keys, None)
    fleet_intervals = [
        interval for key in all_keys if key in cells for interval in cells[key]["intervals"]
    ]
    by_day: list[dict[str, Any]] = []
    day = datetime.combine(start.date(), time.min, tzinfo=timezone.utc)
    while day < end:
        day_start, day_end = max(day, start), min(day + timedelta(days=1), end)
        clipped = [
            part
            for interval in fleet_intervals
            if (part := _clip(interval, day_start, day_end)) is not None
        ]
        occupied, peak, _, _ = _sweep(clipped, day_start, day_end, None)
        span = int((day_end - day_start).total_seconds())
        by_day.append(
            {
                "date": day.date().isoformat(),
                "occupied_seconds": occupied,
                "occupied_days": _days(occupied),
                "average_occupancy": _rounded(Fraction(occupied, span)),
                "peak_occupancy": peak,
            }
        )
        day += timedelta(days=1)

    return {
        "starts_at": format_instant(start),
        "ends_at": format_instant(end),
        "depots": depot_rows[:limit] if limit is not None else depot_rows,
        "depot_count": len(depot_rows),
        "by_day": by_day,
        "totals": {
            "limited": fleet_limited,
            "total": fleet_total,
            "band": fleet_limited["band"],
            "band_counts": {
                band: sum(row["band"] == band for row in depot_rows) for band in _BANDS
            },
            "over_capacity_depots": [r["code"] for r in depot_rows if r["band"] == "over_capacity"],
            "out_on_hire_absent_seconds": hire_absent,
            "in_transit_absent_seconds": transit_absent,
            **excluded,
        },
    }


def depot_capacity_utilization(
    store: Store,
    depot_code: str,
    starts_at: Instant,
    ends_at: Instant,
    limits: Mapping[str, Mapping[str, int]],
) -> dict[str, Any]:
    """One depot's utilisation row, keeping its fleet rank."""
    cleaned = _require_registered(store, "depots", depot_code, field="depot_code")
    report = capacity_utilization_report(store, starts_at, ends_at, limits)
    row = next(entry for entry in report["depots"] if entry["code"] == cleaned)
    return {
        **row,
        "starts_at": report["starts_at"],
        "ends_at": report["ends_at"],
        "fleet_peak_utilization_percent": report["totals"]["limited"]["peak_utilization_percent"],
        "fleet_utilization_percent": report["totals"]["limited"]["utilization_percent"],
    }


def capacity_utilization_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flat depot-by-category rows for CSV/table rendering."""
    if not isinstance(report, Mapping) or not isinstance(report.get("depots"), list):
        raise ValidationError("not a capacity utilization report", code="bad_report")
    rows: list[dict[str, Any]] = []
    for depot in report["depots"]:
        if not isinstance(depot, Mapping) or not isinstance(depot.get("categories"), list):
            raise ValidationError("not a capacity utilization report", code="bad_report")
        for cell in depot["categories"]:
            rows.append({"depot_code": depot["code"], "depot_rank": depot["rank"], **cell})
    return rows
