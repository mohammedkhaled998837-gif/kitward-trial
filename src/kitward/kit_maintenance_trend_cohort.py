"""Cohort loading for the kit maintenance trend report.

Orders are read once and booked into per-kit month buckets plus a
distinct set counting each order on a kitted asset once; orders
still open past their booked end at the window end are loaded
beside them as the chase list. Corrupt stored rows are refused
typed, never guessed at.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from kitward.depot_maintenance_trend_reading import blank as _blank
from kitward.maintenance import MAINTENANCE_STATUSES
from kitward.scoped_trend_support import (
    book_maintenance_order,
    checked_maintenance_order,
    record_open_overdue,
)
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant

OPEN = ("scheduled", "in_progress")


def checked_order(row: Mapping[str, Any]) -> tuple[str, int, datetime, datetime]:
    """Status, cost and window of one order, corrupt rows refused."""
    return checked_maintenance_order(row, MAINTENANCE_STATUSES)


def book(month: dict[str, Any], row: Mapping[str, Any]) -> None:
    """Book one checked order into a month bucket."""
    book_maintenance_order(month, row, MAINTENANCE_STATUSES)


def cohort(
    store: Store,
    starts: datetime,
    ends: datetime,
    month_index: dict[tuple[int, int], int],
    components: dict[int, list[dict[str, Any]]],
    kits_of_asset: dict[int, list[int]],
) -> tuple[dict[int, list[dict[str, Any]]], list[dict[str, Any]]]:
    """Maintenance figures per kit-month, plus distinct months."""
    count = len(month_index)
    per_kit: dict[int, list[dict[str, Any]]] = {
        kit_id: [_blank() for _ in range(count)] for kit_id in components
    }
    distinct = [_blank() for _ in range(count)]
    rows = store.fetch_all(
        "SELECT orders.kind AS kind, orders.starts_at AS starts_at, "
        "orders.ends_at AS ends_at, orders.status AS status, "
        "orders.cost_cents AS cost_cents, orders.asset_id AS asset_id, "
        "assets.code AS asset_code "
        "FROM maintenance_orders AS orders "
        "JOIN assets ON assets.id = orders.asset_id "
        "WHERE orders.starts_at >= ? AND orders.starts_at < ? "
        "ORDER BY orders.id",
        (format_instant(starts), format_instant(ends)),
    )
    for row in rows:
        kit_ids = kits_of_asset.get(int(row["asset_id"]), [])
        if not kit_ids:
            continue
        order_start = parse_instant(str(row["starts_at"]))
        position = month_index[(order_start.year, order_start.month)]
        book(distinct[position], row)
        for kit_id in kit_ids:
            book(per_kit[kit_id][position], row)
    return per_kit, distinct


def open_overdue(
    store: Store,
    ends: datetime,
    components: dict[int, list[dict[str, Any]]],
    kits_of_asset: dict[int, list[int]],
) -> tuple[dict[int, dict[str, int]], int]:
    """Orders still open past their booked end at the window end."""
    rows = store.fetch_all(
        "SELECT orders.ends_at AS ends_at, orders.asset_id AS asset_id "
        "FROM maintenance_orders AS orders "
        "WHERE orders.status IN ('scheduled', 'in_progress') AND orders.ends_at < ? "
        "ORDER BY orders.id",
        (format_instant(ends),),
    )
    per_kit: dict[int, dict[str, int]] = {
        kit_id: {"open_overdue": 0, "open_overdue_max_seconds": 0} for kit_id in components
    }
    distinct = 0
    for row in rows:
        kit_ids = kits_of_asset.get(int(row["asset_id"]), [])
        if not kit_ids:
            continue
        distinct += 1
        for kit_id in kit_ids:
            record_open_overdue(per_kit[kit_id], ends, row["ends_at"])
    return per_kit, distinct
