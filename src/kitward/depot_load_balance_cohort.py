"""Loading the depot load-balance cohort.

The report module validates the window and assembles rows; this
module reads the registers and aggregates busy time. Only rentable
assets carry load or capacity; retired/lost are counted beside the
figures, and mid-window registrations contribute capacity only from
registration, booked and maintenance intervals clipped the same way
and merged per asset so overlaps never double-count. Home
depot/category are current register values.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from kitward.depot_load_balance_scoring import merged_seconds
from kitward.scoped_trend_support import merged_intervals as merged
from kitward.store import Store
from kitward.timeparse import parse_instant

RENTABLE = ("available", "maintenance")


@dataclass(frozen=True)
class CohortData:
    """Everything the report assembly reads from the registers."""

    depots: list[dict[str, Any]]
    depot_assets: dict[str, dict[str, int]]
    category_capacity: dict[str, int]
    excluded_not_in_service: int
    demand_lines: dict[str, int]
    maintenance_orders: dict[str, int]
    reservation_ids: set[int]
    depot_load: dict[str, dict[str, int]]
    category_load: dict[str, dict[str, int]]
    depot_booked_intervals: dict[str, list[tuple[datetime, datetime]]]
    fleet_booked_intervals: list[tuple[datetime, datetime]]
    fleet_capacity: int
    fleet_busy: int
    fleet_booked: int
    fleet_maintenance: int


def load(
    store: Store,
    start: datetime,
    end: datetime,
    start_text: str,
    end_text: str,
    category_filter: str | None,
) -> CohortData:
    """Read the cohort and aggregate merged seconds per depot/category."""
    depots = store.fetch_all("SELECT code, name, active FROM depots ORDER BY code")
    categories = store.fetch_all("SELECT code FROM categories ORDER BY code")
    asset_rows = store.fetch_all(
        "SELECT a.id, a.status, a.created_at, d.code AS depot_code, "
        "c.code AS category_code FROM assets a "
        "JOIN depots d ON d.id = a.depot_id JOIN categories c ON c.id = a.category_id "
        "WHERE (? IS NULL OR c.code = ?) ORDER BY a.code",
        (category_filter, category_filter),
    )

    # Per-asset capacity window; rentable assets only carry load.
    asset_depot: dict[int, str] = {}
    asset_category: dict[int, str] = {}
    capacity_from: dict[int, datetime] = {}
    depot_assets: dict[str, dict[str, int]] = {
        str(depot["code"]): {"rentable": 0, "unrentable": 0, "capacity": 0} for depot in depots
    }
    category_capacity: dict[str, int] = {str(row["code"]): 0 for row in categories}
    if category_filter is not None:
        category_capacity = {category_filter: 0}
    excluded_not_in_service = 0
    for row in asset_rows:
        depot_code = str(row["depot_code"])
        if str(row["status"]) not in RENTABLE:
            depot_assets[depot_code]["unrentable"] += 1
            continue
        created = parse_instant(str(row["created_at"]))
        if created >= end:
            excluded_not_in_service += 1
            continue
        asset_id = int(row["id"])
        asset_depot[asset_id] = depot_code
        asset_category[asset_id] = str(row["category_code"])
        capacity_from[asset_id] = max(start, created)
        depot_assets[depot_code]["rentable"] += 1
        seconds = int((end - capacity_from[asset_id]).total_seconds())
        depot_assets[depot_code]["capacity"] += seconds
        category_capacity[str(row["category_code"])] += seconds

    booked: dict[int, list[tuple[datetime, datetime]]] = {}
    maintenance: dict[int, list[tuple[datetime, datetime]]] = {}
    demand_lines: dict[str, int] = {str(depot["code"]): 0 for depot in depots}
    maintenance_orders: dict[str, int] = {str(depot["code"]): 0 for depot in depots}
    reservation_ids: set[int] = set()

    def clipped(asset_id: int, raw_start: str, raw_end: str) -> tuple[datetime, datetime] | None:
        interval_start = max(parse_instant(raw_start), capacity_from[asset_id])
        interval_end = min(parse_instant(raw_end), end)
        if interval_end <= interval_start:
            return None
        return interval_start, interval_end

    line_rows = store.fetch_all(
        "SELECT rl.asset_id, r.id AS reservation_id, r.starts_at, r.ends_at "
        "FROM reservation_lines rl JOIN reservations r ON r.id = rl.reservation_id "
        "WHERE r.status IN ('confirmed', 'fulfilled') AND r.starts_at < ? AND r.ends_at > ?",
        (end_text, start_text),
    )

    def collect(
        rows: list[dict[str, Any]],
        into: dict[int, list[tuple[datetime, datetime]]],
        counts: dict[str, int],
    ) -> None:
        for row in rows:
            asset_id = int(row["asset_id"])
            if asset_id not in asset_depot:
                continue
            interval = clipped(asset_id, str(row["starts_at"]), str(row["ends_at"]))
            if interval is None:
                continue
            into.setdefault(asset_id, []).append(interval)
            counts[asset_depot[asset_id]] += 1
            if "reservation_id" in row:
                reservation_ids.add(int(row["reservation_id"]))

    collect(line_rows, booked, demand_lines)

    order_rows = store.fetch_all(
        "SELECT asset_id, starts_at, ends_at FROM maintenance_orders "
        "WHERE status IN ('scheduled', 'in_progress', 'done') "
        "AND starts_at < ? AND ends_at > ?",
        (end_text, start_text),
    )
    collect(order_rows, maintenance, maintenance_orders)

    # Aggregate merged seconds per depot and per category.
    def blank() -> dict[str, int]:
        return {"booked": 0, "maintenance": 0, "busy": 0}

    depot_load: dict[str, dict[str, int]] = {str(d["code"]): blank() for d in depots}
    category_load: dict[str, dict[str, int]] = {code: blank() for code in category_capacity}
    depot_booked_intervals: dict[str, list[tuple[datetime, datetime]]] = {
        str(d["code"]): [] for d in depots
    }
    fleet_booked_intervals: list[tuple[datetime, datetime]] = []
    for asset_id, depot_code in asset_depot.items():
        category = asset_category[asset_id]
        booked_merged = merged(booked.get(asset_id, []))
        booked_seconds = merged_seconds(booked_merged)
        maintenance_seconds = merged_seconds(maintenance.get(asset_id, []))
        busy_seconds = merged_seconds(booked.get(asset_id, []) + maintenance.get(asset_id, []))
        for bucket in (depot_load[depot_code], category_load[category]):
            bucket["booked"] += booked_seconds
            bucket["maintenance"] += maintenance_seconds
            bucket["busy"] += busy_seconds
        depot_booked_intervals[depot_code].extend(booked_merged)
        fleet_booked_intervals.extend(booked_merged)

    return CohortData(
        depots=depots,
        depot_assets=depot_assets,
        category_capacity=category_capacity,
        excluded_not_in_service=excluded_not_in_service,
        demand_lines=demand_lines,
        maintenance_orders=maintenance_orders,
        reservation_ids=reservation_ids,
        depot_load=depot_load,
        category_load=category_load,
        depot_booked_intervals=depot_booked_intervals,
        fleet_booked_intervals=fleet_booked_intervals,
        fleet_capacity=sum(entry["capacity"] for entry in depot_assets.values()),
        fleet_busy=sum(entry["busy"] for entry in depot_load.values()),
        fleet_booked=sum(entry["booked"] for entry in depot_load.values()),
        fleet_maintenance=sum(entry["maintenance"] for entry in depot_load.values()),
    )
