"""Cohort loading for the depot cancellation trend report."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.asset_cancellation_trend import _LOST, _SHORT_NOTICE_SECONDS, _blank_month
from kitward.scoped_trend_support import depot_bucket
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant


def blank() -> dict[str, Any]:
    return depot_bucket(_blank_month)


def cohort(
    store: Store,
    starts: datetime,
    ends: datetime,
    category: str | None,
    month_index: dict[tuple[int, int], int],
) -> dict[str, list[dict[str, Any]]]:
    """Cohort figures per depot-month, by reservation creation month."""
    rows = store.fetch_all(
        "SELECT reservations.id AS reservation_id, reservations.customer_id AS customer_id, "
        "reservations.status AS status, reservations.starts_at AS starts_at, "
        "reservations.ends_at AS ends_at, reservations.created_at AS created_at, "
        "reservations.quoted_cents AS quoted_cents, assets.code AS asset_code, "
        "depots.code AS depot_code, categories.code AS category_code, "
        "(SELECT MIN(audit.created_at) FROM audit_log AS audit "
        "WHERE audit.entity = 'reservation' AND audit.entity_id = reservations.id "
        "AND audit.action = 'reservation.cancelled') AS cancelled_at "
        "FROM reservations "
        "LEFT JOIN reservation_lines AS lines ON lines.reservation_id = reservations.id "
        "LEFT JOIN assets ON assets.id = lines.asset_id "
        "LEFT JOIN depots ON depots.id = assets.depot_id "
        "LEFT JOIN categories ON categories.id = assets.category_id "
        "WHERE reservations.created_at >= ? AND reservations.created_at < ? "
        "ORDER BY reservations.id, depots.code, assets.code",
        (format_instant(starts), format_instant(ends)),
    )
    # Group lines per reservation first: the first line (depot code,
    # then asset code) attributes the whole booking to one depot.
    grouped: dict[int, list[Any]] = {}
    for row in rows:
        grouped.setdefault(int(row["reservation_id"]), []).append(row)
    count = len(month_index)
    per_depot: dict[str, list[dict[str, Any]]] = {}
    for lines in grouped.values():
        first = lines[0]
        if category is not None and first["category_code"] != category:
            continue
        created = parse_instant(str(first["created_at"]))
        position = month_index[(created.year, created.month)]
        status = str(first["status"])
        depot = str(first["depot_code"]) if first["depot_code"] else "unattributed"
        months = per_depot.setdefault(depot, [blank() for _ in range(count)])
        month = months[position]
        month["bookings"] += 1
        month[status] += 1
        month["customers"].add(int(first["customer_id"]))
        for row in lines:
            if row["asset_code"] is not None:
                month["lines"] += 1
                month["assets"].add(str(row["asset_code"]))
        if status in _LOST:
            hire_start = parse_instant(str(first["starts_at"]))
            hire_end = parse_instant(str(first["ends_at"]))
            month["released_seconds"] += int((hire_end - hire_start).total_seconds())
            month["quoted_lost_cents"] += int(first["quoted_cents"])
        if status == "cancelled":
            if first["cancelled_at"] is None:
                month["unknown_notice"] += 1
            else:
                notice = int(
                    (
                        parse_instant(str(first["starts_at"]))
                        - parse_instant(str(first["cancelled_at"]))
                    ).total_seconds()
                )
                month["notice_seconds"] += notice
                month["notice_known"] += 1
                if notice < _SHORT_NOTICE_SECONDS:
                    month["short_notice"] += 1
    return per_depot
