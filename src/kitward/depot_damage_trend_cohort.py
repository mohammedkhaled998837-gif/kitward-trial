"""Cohort loading for the depot damage trend report."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.asset_damage_trend import _DAMAGE_SUMS, _SEVERE_NET_CENTS, _blank_month
from kitward.depot_late_trend import _grouped
from kitward.scoped_trend_support import depot_bucket
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant


def blank() -> dict[str, Any]:
    return depot_bucket(_blank_month)


def depot_of(first: Any) -> str:
    return str(first["depot_code"]) if first["depot_code"] else "unattributed"


def cohort(
    store: Store,
    starts: datetime,
    ends: datetime,
    category: str | None,
    month_index: dict[tuple[int, int], int],
) -> dict[str, list[dict[str, Any]]]:
    """Returned-rental damage figures per depot-month, by return month."""
    rows = store.fetch_all(
        "SELECT rentals.id AS rental_id, reservations.customer_id AS customer_id, "
        "rentals.returned_at AS returned_at, assets.code AS asset_code, "
        "depots.code AS depot_code, categories.code AS category_code, "
        + _DAMAGE_SUMS
        + "FROM rentals "
        "JOIN reservations ON reservations.id = rentals.reservation_id "
        "LEFT JOIN reservation_lines AS lines ON lines.reservation_id = rentals.reservation_id "
        "LEFT JOIN assets ON assets.id = lines.asset_id "
        "LEFT JOIN depots ON depots.id = assets.depot_id "
        "LEFT JOIN categories ON categories.id = assets.category_id "
        "WHERE rentals.status = 'returned' "
        "AND rentals.returned_at >= ? AND rentals.returned_at < ? "
        "ORDER BY rentals.id, depots.code, assets.code",
        (format_instant(starts), format_instant(ends)),
    )
    count = len(month_index)
    per_depot: dict[str, list[dict[str, Any]]] = {}
    for lines in _grouped(rows).values():
        first = lines[0]
        if category is not None and first["category_code"] != category:
            continue
        returned = parse_instant(str(first["returned_at"]))
        position = month_index[(returned.year, returned.month)]
        months = per_depot.setdefault(depot_of(first), [blank() for _ in range(count)])
        month = months[position]
        gross = int(first["gross_cents"])
        credits = int(first["credits_cents"])
        net = gross + credits
        month["returns"] += 1
        month["customers"].add(int(first["customer_id"]))
        if gross > 0:
            month["damaged"] += 1
        month["charges"] += int(first["charges"])
        month["gross_cents"] += gross
        month["credits_cents"] += credits
        month["net_cents"] += net
        month["max_net_cents"] = max(int(month["max_net_cents"]), net)
        if net >= _SEVERE_NET_CENTS:
            month["severe"] += 1
        for row in lines:
            if row["asset_code"] is not None:
                month["lines"] += 1
                month["assets"].add(str(row["asset_code"]))
    return per_depot


def open_damage(store: Store, ends: datetime, category: str | None) -> dict[str, dict[str, int]]:
    """Damage charged on rentals still out at the window end, per depot."""
    rows = store.fetch_all(
        "SELECT rentals.id AS rental_id, depots.code AS depot_code, "
        "categories.code AS category_code, " + _DAMAGE_SUMS + "FROM rentals "
        "LEFT JOIN reservation_lines AS lines ON lines.reservation_id = rentals.reservation_id "
        "LEFT JOIN assets ON assets.id = lines.asset_id "
        "LEFT JOIN depots ON depots.id = assets.depot_id "
        "LEFT JOIN categories ON categories.id = assets.category_id "
        "WHERE rentals.status = 'out' AND rentals.checked_out_at < ? "
        "ORDER BY rentals.id, depots.code, assets.code",
        (format_instant(ends),),
    )
    per_depot: dict[str, dict[str, int]] = {}
    for lines in _grouped(rows).values():
        first = lines[0]
        if category is not None and first["category_code"] != category:
            continue
        gross = int(first["gross_cents"])
        if gross <= 0:
            continue
        entry = per_depot.setdefault(depot_of(first), {"open_damaged": 0, "open_net_cents": 0})
        entry["open_damaged"] += 1
        entry["open_net_cents"] += gross + int(first["credits_cents"])
    return per_depot
