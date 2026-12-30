"""Cohort loading for the customer booking trend report.

Reservations cohort by the UTC month they were created in; each booking
lands whole in its customer's month bucket and the fleet month bucket,
with line/asset counts covering in-scope lines only under a depot or
category scope.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from kitward.scoped_trend_support import cohort_blank_fn
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant

STATUSES = ("draft", "confirmed", "fulfilled", "cancelled", "expired")

blank = cohort_blank_fn(
    ("zero", "bookings quoted_cents converted_quoted_cents deposit_cents lines"),
    ("zero", "lead_seconds short_lead_bookings duration_seconds line_seconds"),
    ("set", "assets"),
    ("none", "last_created"),
    ("zero", STATUSES),
)


def add(bucket: dict[str, Any], booking: Mapping[str, Any]) -> None:
    bucket["bookings"] += 1
    bucket[str(booking["status"])] += 1
    for key in ("quoted_cents", "deposit_cents", "lines", "lead_seconds", "duration_seconds"):
        bucket[key] += int(booking[key])
    if booking["status"] in ("confirmed", "fulfilled"):
        bucket["converted_quoted_cents"] += int(booking["quoted_cents"])
    bucket["assets"].update(booking["assets"])
    bucket["short_lead_bookings"] += 1 if int(booking["lead_seconds"]) < 86400 else 0
    bucket["line_seconds"] += int(booking["duration_seconds"]) * int(booking["lines"])
    created = booking["created"]
    if bucket["last_created"] is None or created > bucket["last_created"]:
        bucket["last_created"] = created


def cohort(
    store: Store,
    starts: datetime,
    ends: datetime,
    month_index: dict[tuple[int, int], int],
    depot: str | None,
    category: str | None,
) -> tuple[dict[str, list[dict[str, Any]]], list[dict[str, Any]]]:
    """Booking buckets per customer-month and per fleet month."""
    rows = store.fetch_all(
        "SELECT r.id AS reservation_id, c.code AS customer_code, r.status, r.quoted_cents, "
        "r.deposit_cents, r.created_at, r.starts_at, r.ends_at, lines.asset_id, "
        "d.code AS depot_code, cat.code AS category_code FROM reservations AS r "
        "JOIN customers AS c ON c.id = r.customer_id "
        "LEFT JOIN reservation_lines AS lines ON lines.reservation_id = r.id "
        "LEFT JOIN assets ON assets.id = lines.asset_id "
        "LEFT JOIN depots AS d ON d.id = assets.depot_id "
        "LEFT JOIN categories AS cat ON cat.id = assets.category_id "
        "WHERE r.created_at >= ? AND r.created_at < ? ORDER BY r.id",
        (format_instant(starts), format_instant(ends)),
    )
    bookings: dict[int, dict[str, Any]] = {}
    for row in rows:
        booking = bookings.get(int(row["reservation_id"]))
        if booking is None:
            created = parse_instant(str(row["created_at"]))
            hire_start = parse_instant(str(row["starts_at"]))
            booking = dict(
                customer_code=str(row["customer_code"]),
                status=str(row["status"]),
                quoted_cents=int(row["quoted_cents"]),
                deposit_cents=int(row["deposit_cents"]),
                created=created,
                lead_seconds=int((hire_start - created).total_seconds()),
                duration_seconds=int(
                    (parse_instant(str(row["ends_at"])) - hire_start).total_seconds()
                ),
                lines=0,
                assets=set(),
                in_scope=depot is None and category is None,
            )
            bookings[int(row["reservation_id"])] = booking
        if (
            row["asset_id"] is not None
            and (depot is None or row["depot_code"] == depot)
            and (category is None or row["category_code"] == category)
        ):
            booking["lines"] += 1
            booking["assets"].add(int(row["asset_id"]))
            booking["in_scope"] = True
    count = len(month_index)
    by_customer: dict[str, list[dict[str, Any]]] = {}
    fleet: list[dict[str, Any]] = [blank() for _ in range(count)]
    for booking in bookings.values():
        if not booking["in_scope"]:
            continue
        created = booking["created"]
        position = month_index[(created.year, created.month)]
        series = by_customer.setdefault(
            str(booking["customer_code"]), [blank() for _ in range(count)]
        )
        add(series[position], booking)
        add(fleet[position], booking)
    return by_customer, fleet
