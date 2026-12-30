"""Depot throughput counting layer: raw window counts per depot.

The queries behind ``depot_throughput``: the depot register with
asset counts, rental checkout/return counts, delivery and
collection jobs, maintenance, inspections and received transfers,
hire durations for rentals returned in the window, the backlog
position at the window end, and the distinct fleet counts beside
the attributed ones. Attribution is by the asset's current home
depot, so a cross-depot rental or job counts once in each depot it
touched. Exact-arithmetic presentation and whole-second instant
checks live here too; the report module shapes rows and ranks.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.depot_staffing_demand import moment as moment
from kitward.store import Store
from kitward.trend_support import percent as percent

Instant = datetime | str
SECONDS_PER_DAY = 86_400
MAX_WINDOW_DAYS = 3_660
_RENTAL_KEYS = ("checkouts", "checkout_lines", "returns", "return_lines")
COUNT_KEYS: tuple[str, ...] = (*_RENTAL_KEYS, "late_returns", "on_time_returns")
COUNT_KEYS += ("deliveries_done", "collections_done", "maintenance_done", "inspections")
COUNT_KEYS += ("inspections_pass", "inspections_fail", "transfers_in", "transfers_out")
MOVEMENT_KEYS: tuple[str, ...] = ("checkout_lines", "return_lines", "deliveries_done")
MOVEMENT_KEYS += ("collections_done", "maintenance_done", "inspections")
MOVEMENT_KEYS += ("transfers_in", "transfers_out")
BACKLOG_KEYS: tuple[str, ...] = ("rentals_out_at_end", "out_lines_at_end")
BACKLOG_KEYS += ("overdue_out_at_end", "maintenance_open_at_end")
# Rental lines reach their depot through the asset's home depot.
_LINE_JOIN = (
    "JOIN reservation_lines rl ON rl.reservation_id = rt.reservation_id "
    "JOIN assets a ON a.id = rl.asset_id JOIN depots d ON d.id = a.depot_id "
)


def depots(store: Store) -> list[dict[str, Any]]:
    rows = store.fetch_all(
        "SELECT d.code AS depot_code, d.name AS name, d.active AS active, "
        "COUNT(a.id) AS asset_count, "
        "COALESCE(SUM(a.status IN ('available', 'maintenance')), 0) "
        "AS rentable_asset_count, "
        "COALESCE(SUM(a.status IN ('retired', 'lost')), 0) AS unrentable_asset_count "
        "FROM depots d LEFT JOIN assets a ON a.depot_id = d.id "
        "GROUP BY d.code, d.name, d.active ORDER BY d.code"
    )
    return [dict(row) for row in rows]


def rental_counts(store: Store, start: str, end: str) -> dict[str, dict[str, int]]:
    rows = store.fetch_all(
        "SELECT d.code AS depot_code, "
        "COUNT(DISTINCT CASE WHEN rt.checked_out_at >= ? AND rt.checked_out_at < ? "
        "THEN rt.id END) AS checkouts, "
        "SUM(rt.checked_out_at >= ? AND rt.checked_out_at < ?) AS checkout_lines, "
        "COUNT(DISTINCT CASE WHEN rt.returned_at >= ? AND rt.returned_at < ? "
        "THEN rt.id END) AS returns, "
        "SUM(rt.returned_at >= ? AND rt.returned_at < ?) AS return_lines, "
        "COUNT(DISTINCT CASE WHEN rt.returned_at >= ? AND rt.returned_at < ? "
        "AND rt.returned_at > rt.due_at THEN rt.id END) AS late_returns, "
        "COUNT(DISTINCT CASE WHEN rt.returned_at >= ? AND rt.returned_at < ? "
        "AND rt.returned_at <= rt.due_at THEN rt.id END) AS on_time_returns "
        "FROM depots d LEFT JOIN assets a ON a.depot_id = d.id "
        "LEFT JOIN reservation_lines rl ON rl.asset_id = a.id "
        "LEFT JOIN rentals rt ON rt.reservation_id = rl.reservation_id GROUP BY d.code",
        (start, end) * 6,
    )
    keys = COUNT_KEYS[:6]
    return {r["depot_code"]: {k: int(r[k] or 0) for k in keys} for r in rows}


def event_counts(store: Store, start: str, end: str) -> dict[str, dict[str, int]]:
    """Jobs, upkeep, inspections and transfers."""
    counts: dict[str, dict[str, int]] = {}

    def add(code: str, key: str, value: int) -> None:
        counts.setdefault(code, dict.fromkeys(COUNT_KEYS[6:], 0))[key] += value

    jobs = store.fetch_all(
        "SELECT depot_code, kind, COUNT(*) AS n FROM ("
        "SELECT DISTINCT dv.id AS job_id, dv.kind AS kind, d.code AS depot_code "
        "FROM deliveries dv JOIN rentals rt ON rt.id = dv.rental_id "
        "JOIN reservation_lines rl ON rl.reservation_id = rt.reservation_id "
        "JOIN assets a ON a.id = rl.asset_id JOIN depots d ON d.id = a.depot_id "
        "WHERE dv.status = 'done' AND dv.completed_at >= ? AND dv.completed_at < ?) "
        "GROUP BY depot_code, kind",
        (start, end),
    )
    for row in jobs:
        add(
            row["depot_code"],
            "deliveries_done" if row["kind"] == "delivery" else "collections_done",
            int(row["n"]),
        )
    events = store.fetch_all(
        "SELECT d.code AS depot_code, 'maintenance_done' AS kind, COUNT(*) AS n "
        "FROM maintenance_orders mo "
        "JOIN assets a ON a.id = mo.asset_id JOIN depots d ON d.id = a.depot_id "
        "WHERE mo.status = 'done' AND mo.starts_at >= ? AND mo.starts_at < ? "
        "GROUP BY d.code UNION ALL "
        "SELECT d.code, 'inspections', COUNT(*) FROM inspections i "
        "JOIN assets a ON a.id = i.asset_id JOIN depots d ON d.id = a.depot_id "
        "WHERE i.created_at >= ? AND i.created_at < ? GROUP BY d.code UNION ALL "
        "SELECT d.code, 'inspections_pass', SUM(i.result = 'pass') FROM inspections i "
        "JOIN assets a ON a.id = i.asset_id JOIN depots d ON d.id = a.depot_id "
        "WHERE i.created_at >= ? AND i.created_at < ? GROUP BY d.code UNION ALL "
        "SELECT d.code, 'inspections_fail', SUM(i.result = 'fail') FROM inspections i "
        "JOIN assets a ON a.id = i.asset_id JOIN depots d ON d.id = a.depot_id "
        "WHERE i.created_at >= ? AND i.created_at < ? GROUP BY d.code UNION ALL "
        "SELECT f.code, 'transfers_out', COUNT(*) FROM transfers tr "
        "JOIN depots f ON f.id = tr.from_depot_id "
        "WHERE tr.status = 'received' AND tr.starts_at >= ? AND tr.starts_at < ? "
        "GROUP BY f.code UNION ALL "
        "SELECT t.code, 'transfers_in', COUNT(*) FROM transfers tr "
        "JOIN depots t ON t.id = tr.to_depot_id "
        "WHERE tr.status = 'received' AND tr.starts_at >= ? AND tr.starts_at < ? "
        "GROUP BY t.code",
        (start, end) * 6,
    )
    for row in events:
        add(row["depot_code"], row["kind"], int(row["n"] or 0))
    return counts


def durations(store: Store, start: str, end: str) -> tuple[dict[str, list[int]], list[int]]:
    """Hire seconds for rentals returned in the window, per depot."""
    rows = store.fetch_all(
        "SELECT DISTINCT d.code AS depot_code, rt.id AS rental_id, "
        "CAST(strftime('%s', rt.returned_at) AS INTEGER) "
        "- CAST(strftime('%s', rt.checked_out_at) AS INTEGER) AS seconds "
        "FROM rentals rt " + _LINE_JOIN + "WHERE rt.returned_at >= ? AND rt.returned_at < ?",
        (start, end),
    )
    per_depot: dict[str, list[int]] = {}
    distinct: dict[int, int] = {}
    for row in rows:
        per_depot.setdefault(row["depot_code"], []).append(int(row["seconds"]))
        distinct[int(row["rental_id"])] = int(row["seconds"])
    return per_depot, list(distinct.values())


def backlog(store: Store, end: str) -> dict[str, dict[str, int]]:
    counts: dict[str, dict[str, int]] = {}

    def add(code: str, key: str, value: int) -> None:
        counts.setdefault(code, dict.fromkeys(BACKLOG_KEYS, 0))[key] += value

    out = store.fetch_all(
        "SELECT d.code AS depot_code, COUNT(DISTINCT rt.id) AS rentals_out_at_end, "
        "COUNT(*) AS out_lines_at_end, "
        "COUNT(DISTINCT CASE WHEN rt.due_at < ? THEN rt.id END) AS overdue_out_at_end "
        "FROM rentals rt " + _LINE_JOIN + "WHERE rt.checked_out_at < ? "
        "AND (rt.returned_at IS NULL OR rt.returned_at >= ?) GROUP BY d.code",
        (end, end, end),
    )
    for row in out:
        for key in BACKLOG_KEYS[:3]:
            add(row["depot_code"], key, int(row[key] or 0))
    open_orders = store.fetch_all(
        "SELECT d.code AS depot_code, COUNT(*) AS n FROM maintenance_orders mo "
        "JOIN assets a ON a.id = mo.asset_id JOIN depots d ON d.id = a.depot_id "
        "WHERE mo.status IN ('scheduled', 'in_progress') "
        "AND mo.created_at < ? AND mo.starts_at < ? GROUP BY d.code",
        (end, end),
    )
    for row in open_orders:
        add(row["depot_code"], "maintenance_open_at_end", int(row["n"]))
    return counts


def distinct_counts(store: Store, start: str, end: str) -> dict[str, int]:
    row = store.fetch_one(
        "SELECT "
        "(SELECT COUNT(*) FROM rentals WHERE checked_out_at >= ? AND checked_out_at < ?) "
        "AS distinct_checkouts, "
        "(SELECT COUNT(*) FROM rentals WHERE returned_at >= ? AND returned_at < ?) "
        "AS distinct_returns, "
        "(SELECT COUNT(*) FROM rentals WHERE returned_at >= ? AND returned_at < ? "
        "AND returned_at > due_at) AS distinct_late_returns, "
        "(SELECT COUNT(*) FROM deliveries WHERE status = 'done' AND kind = 'delivery' "
        "AND completed_at >= ? AND completed_at < ?) AS distinct_deliveries_done, "
        "(SELECT COUNT(*) FROM deliveries WHERE status = 'done' AND kind = 'collection' "
        "AND completed_at >= ? AND completed_at < ?) AS distinct_collections_done",
        (start, end) * 5,
    )
    assert row is not None
    return {key: int(row[key]) for key in row}
