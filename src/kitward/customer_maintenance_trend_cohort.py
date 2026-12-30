"""Cohort loading for the customer maintenance trend.

Orders, hire history and the attribution rule: an order follows
the customer whose returned rental most recently held the asset
before it starts, within ninety days and with no other checkout
in between. Association, not causation; orders with no such
return are unattributed, never invented.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any

from kitward.depot_maintenance_trend_reading import blank as _blank
from kitward.maintenance import MAINTENANCE_STATUSES
from kitward.scoped_trend_support import checked_maintenance_order
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant

ATTRIBUTION_DAYS = 90
OPEN = ("scheduled", "in_progress")
SEVERE_DOWNTIME_SECONDS = 14 * 86400
EXPENSIVE_CENTS = 50000


def month() -> dict[str, Any]:
    """One customer-month bucket, depot shape plus return context."""
    bucket = _blank()
    bucket.update(max_done_cost_cents=0, returns=0, rentals=set())
    return bucket


def orders(store: Store, starts: datetime, ends: datetime, *, overdue_only: bool) -> list[Any]:
    """Maintenance orders in the window, or open past the window end."""
    flag = 1 if overdue_only else 0
    params = (flag, format_instant(starts), format_instant(ends), flag, format_instant(ends))
    rows = store.fetch_all(
        "SELECT orders.kind AS kind, orders.starts_at AS starts_at, "
        "orders.ends_at AS ends_at, orders.status AS status, "
        "orders.cost_cents AS cost_cents, assets.code AS asset_code, "
        "depots.code AS depot_code, categories.code AS category_code "
        "FROM maintenance_orders AS orders "
        "JOIN assets ON assets.id = orders.asset_id "
        "JOIN depots ON depots.id = assets.depot_id "
        "JOIN categories ON categories.id = assets.category_id "
        "WHERE (? = 0 AND orders.starts_at >= ? AND orders.starts_at < ?) "
        "OR (? = 1 AND orders.status IN ('scheduled', 'in_progress') "
        "AND orders.ends_at < ?) ORDER BY orders.id",
        params,
    )
    loaded: list[dict[str, Any]] = []
    for row in rows:
        status, cost, order_start, order_end = checked_maintenance_order(row, MAINTENANCE_STATUSES)
        loaded.append(
            dict(
                kind=str(row["kind"]),
                starts_at=order_start,
                ends_at=order_end,
                status=str(status),
                cost_cents=cost,
                asset_code=str(row["asset_code"]),
                depot_code=str(row["depot_code"]),
                category_code=str(row["category_code"]),
            )
        )
    return loaded


def hire_history(
    store: Store, bound: datetime, ends: datetime
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, list[tuple[datetime, int]]], list[Any]]:
    """Returned lines, checkouts and returned rentals since the bound."""
    returned = store.fetch_all(
        "SELECT r.id AS rental_id, r.returned_at AS returned_at, "
        "c.code AS customer_code, a.code AS asset_code, "
        "d.code AS depot_code, g.code AS category_code "
        "FROM rentals r JOIN reservations v ON v.id = r.reservation_id "
        "JOIN customers c ON c.id = v.customer_id "
        "JOIN reservation_lines l ON l.reservation_id = r.reservation_id "
        "JOIN assets a ON a.id = l.asset_id JOIN depots d ON d.id = a.depot_id "
        "JOIN categories g ON g.id = a.category_id "
        "WHERE r.status = 'returned' AND r.returned_at >= ? AND r.returned_at < ? "
        "ORDER BY r.id, d.code, a.code",
        (format_instant(bound), format_instant(ends)),
    )
    checkouts = store.fetch_all(
        "SELECT r.id AS rental_id, r.checked_out_at AS checked_out_at, "
        "a.code AS asset_code FROM rentals r "
        "JOIN reservation_lines l ON l.reservation_id = r.reservation_id "
        "JOIN assets a ON a.id = l.asset_id "
        "WHERE r.checked_out_at >= ? AND r.checked_out_at < ? ORDER BY r.id",
        (format_instant(bound), format_instant(ends)),
    )
    returns_by_asset: dict[str, list[dict[str, Any]]] = {}
    for row in returned:
        entry = dict(
            rental_id=int(row["rental_id"]),
            returned_at=parse_instant(str(row["returned_at"]), field="returned_at"),
            customer_code=str(row["customer_code"]),
        )
        returns_by_asset.setdefault(str(row["asset_code"]), []).append(entry)
    checkouts_by_asset: dict[str, list[tuple[datetime, int]]] = {}
    for row in checkouts:
        moment = parse_instant(str(row["checked_out_at"]), field="checked_out_at")
        checkouts_by_asset.setdefault(str(row["asset_code"]), []).append(
            (moment, int(row["rental_id"]))
        )
    return returns_by_asset, checkouts_by_asset, returned


def attribute(
    order: Mapping[str, Any],
    returns_by_asset: Mapping[str, list[dict[str, Any]]],
    checkouts_by_asset: Mapping[str, list[tuple[datetime, int]]],
) -> dict[str, Any] | None:
    """The return an order follows, or None when unattributed."""
    start: datetime = order["starts_at"]
    candidates = [
        entry
        for entry in returns_by_asset.get(str(order["asset_code"]), [])
        if entry["returned_at"] <= start
        and start - entry["returned_at"] <= timedelta(days=ATTRIBUTION_DAYS)
    ]
    if not candidates:
        return None
    latest = max(candidates, key=lambda e: (e["returned_at"], e["rental_id"]))
    for checked_out, rental_id in checkouts_by_asset.get(str(order["asset_code"]), []):
        if latest["returned_at"] < checked_out <= start and rental_id != latest["rental_id"]:
            return None
    return latest
