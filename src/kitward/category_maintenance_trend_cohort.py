"""Category maintenance trend cohort: the orders behind the trend.

Loading only: maintenance figures per category-month by the UTC
month each order's window starts, in the asset's current category,
optionally narrowed to assets currently homed at one depot, plus
the chase list of orders still open past their booked end at the
window end. Judgement -- trend reading, reasons, ranking -- stays
in ``category_maintenance_trend``.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.depot_maintenance_trend_reading import blank as _blank
from kitward.kit_maintenance_trend import _book
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant


def cohort(
    store: Store,
    starts: datetime,
    ends: datetime,
    depot: str | None,
    month_index: dict[tuple[int, int], int],
) -> dict[str, list[dict[str, Any]]]:
    """Maintenance figures per category-month, by window-start month."""
    rows = store.fetch_all(
        "SELECT orders.kind AS kind, orders.starts_at AS starts_at, "
        "orders.ends_at AS ends_at, orders.status AS status, "
        "orders.cost_cents AS cost_cents, assets.code AS asset_code, "
        "depots.code AS depot_code, categories.code AS category_code "
        "FROM maintenance_orders AS orders "
        "JOIN assets ON assets.id = orders.asset_id "
        "JOIN depots ON depots.id = assets.depot_id "
        "JOIN categories ON categories.id = assets.category_id "
        "WHERE orders.starts_at >= ? AND orders.starts_at < ? "
        "ORDER BY orders.id",
        (format_instant(starts), format_instant(ends)),
    )
    count = len(month_index)
    per_category: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        if depot is not None and row["depot_code"] != depot:
            continue
        order_start = parse_instant(str(row["starts_at"]))
        position = month_index[(order_start.year, order_start.month)]
        months = per_category.setdefault(
            str(row["category_code"]), [_blank() for _ in range(count)]
        )
        _book(months[position], row)
    return per_category


def open_overdue(store: Store, ends: datetime, depot: str | None) -> dict[str, dict[str, int]]:
    """Orders still open past their booked end at the window end."""
    rows = store.fetch_all(
        "SELECT orders.ends_at AS ends_at, depots.code AS depot_code, "
        "categories.code AS category_code "
        "FROM maintenance_orders AS orders "
        "JOIN assets ON assets.id = orders.asset_id "
        "JOIN depots ON depots.id = assets.depot_id "
        "JOIN categories ON categories.id = assets.category_id "
        "WHERE orders.status IN ('scheduled', 'in_progress') AND orders.ends_at < ? "
        "ORDER BY orders.id",
        (format_instant(ends),),
    )
    per_category: dict[str, dict[str, int]] = {}
    for row in rows:
        if depot is not None and row["depot_code"] != depot:
            continue
        entry = per_category.setdefault(
            str(row["category_code"]), {"open_overdue": 0, "open_overdue_max_seconds": 0}
        )
        overdue = int((ends - parse_instant(str(row["ends_at"]))).total_seconds())
        entry["open_overdue"] += 1
        entry["open_overdue_max_seconds"] = max(entry["open_overdue_max_seconds"], overdue)
    return per_category
