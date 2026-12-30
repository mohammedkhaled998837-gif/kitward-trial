"""Depot late trend cohort loading: returned and still-out rentals."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.asset_late_trend import _blank_month
from kitward.rentals import LATE_GRACE
from kitward.scoped_trend_support import depot_bucket
from kitward.store import Store
from kitward.timeparse import format_instant, late_days, parse_instant


def blank() -> dict[str, Any]:
    return depot_bucket(_blank_month)


def grouped(rows: list[Any]) -> dict[int, list[Any]]:
    """Rental lines grouped per rental, first line first."""
    grouped_rows: dict[int, list[Any]] = {}
    for row in rows:
        grouped_rows.setdefault(int(row["rental_id"]), []).append(row)
    return grouped_rows


def cohort(
    store: Store,
    starts: datetime,
    ends: datetime,
    category: str | None,
    month_index: dict[tuple[int, int], int],
) -> dict[str, list[dict[str, Any]]]:
    """Returned-rental figures per depot-month, by return month."""
    rows = store.fetch_all(
        "SELECT rentals.id AS rental_id, reservations.customer_id AS customer_id, "
        "rentals.due_at AS due_at, rentals.returned_at AS returned_at, "
        "lines.daily_rate_cents AS daily_rate_cents, assets.code AS asset_code, "
        "depots.code AS depot_code, categories.code AS category_code, "
        "(SELECT COALESCE(SUM(charges.amount_cents), 0) FROM charges "
        "WHERE charges.rental_id = rentals.id AND charges.kind = 'late') AS charged_cents "
        "FROM rentals "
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
    for lines in grouped(rows).values():
        first = lines[0]
        if category is not None and first["category_code"] != category:
            continue
        due = parse_instant(str(first["due_at"]))
        returned = parse_instant(str(first["returned_at"]))
        position = month_index[(returned.year, returned.month)]
        depot = str(first["depot_code"]) if first["depot_code"] else "unattributed"
        months = per_depot.setdefault(depot, [blank() for _ in range(count)])
        month = months[position]
        days = late_days(due, returned, grace=LATE_GRACE)
        month["returns"] += 1
        month["customers"].add(int(first["customer_id"]))
        if days > 0:
            month["late"] += 1
        elif returned > due:
            month["within_grace"] += 1
        elif returned < due:
            month["early"] += 1
            month["on_time"] += 1
        else:
            month["on_time"] += 1
        month["late_days"] += days
        month["late_seconds"] += max(0, int((returned - due).total_seconds()))
        month["max_late_days"] = max(int(month["max_late_days"]), days)
        month["expected_cents"] += days * sum(int(row["daily_rate_cents"] or 0) for row in lines)
        month["charged_cents"] += int(first["charged_cents"])
        for row in lines:
            if row["asset_code"] is not None:
                month["lines"] += 1
                month["assets"].add(str(row["asset_code"]))
    return per_depot


def still_out(store: Store, ends: datetime, category: str | None) -> dict[str, dict[str, int]]:
    """Rentals still out past due at the window end, per depot."""
    rows = store.fetch_all(
        "SELECT rentals.id AS rental_id, rentals.due_at AS due_at, "
        "depots.code AS depot_code, categories.code AS category_code "
        "FROM rentals "
        "LEFT JOIN reservation_lines AS lines ON lines.reservation_id = rentals.reservation_id "
        "LEFT JOIN assets ON assets.id = lines.asset_id "
        "LEFT JOIN depots ON depots.id = assets.depot_id "
        "LEFT JOIN categories ON categories.id = assets.category_id "
        "WHERE rentals.status = 'out' AND rentals.due_at < ? "
        "ORDER BY rentals.id, depots.code, assets.code",
        (format_instant(ends),),
    )
    per_depot: dict[str, dict[str, int]] = {}
    for lines in grouped(rows).values():
        first = lines[0]
        if category is not None and first["category_code"] != category:
            continue
        depot = str(first["depot_code"]) if first["depot_code"] else "unattributed"
        entry = per_depot.setdefault(
            depot,
            {"still_out_overdue": 0, "still_out_billable": 0, "still_out_max_days": 0},
        )
        days = late_days(parse_instant(str(first["due_at"])), ends, grace=LATE_GRACE)
        entry["still_out_overdue"] += 1
        entry["still_out_billable"] += 1 if days > 0 else 0
        entry["still_out_max_days"] = max(entry["still_out_max_days"], days)
    return per_depot
