"""Cohort loading for the depot booking trend report.

One set-based read of the reservations created in the window: each
booking belongs to its creation month (UTC) and first line's depot
(depot code, then asset code), line-less bookings sit on the
``unattributed`` row, and the cohort's fate rides beside intake --
confirmed (status, confirmation audit, or rental), checked out, and
the mutually exclusive outcome (a rental wins over status).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.scoped_trend_support import cohort_blank_fn
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant

OUTCOMES = ("returned", "out", "cancelled", "expired", "confirmed_pending", "draft_pending")


def cohort(
    store: Store, starts: datetime, ends: datetime, category: str | None
) -> list[dict[str, Any]]:
    first_line = (
        "FROM reservation_lines l JOIN assets a ON a.id = l.asset_id "
        "JOIN depots d ON d.id = a.depot_id JOIN categories g ON g.id = a.category_id "
        "WHERE l.reservation_id = r.id ORDER BY d.code, a.code LIMIT 1"
    )
    rows = store.fetch_all(
        "SELECT r.id, r.status, r.created_at, r.quoted_cents, rt.id AS rental_id, "  # noqa: S608
        "rt.returned_at, "
        f"(SELECT d.code {first_line}) AS depot_code, "
        f"(SELECT g.code {first_line}) AS category_code, "
        "EXISTS (SELECT 1 FROM audit_log au WHERE au.entity = 'reservation' "
        "AND au.action = 'reservation.confirmed' AND au.entity_id = r.id) AS confirmed_audit "
        "FROM reservations r LEFT JOIN rentals rt ON rt.reservation_id = r.id "
        "WHERE r.created_at >= ? AND r.created_at < ? ORDER BY r.created_at, r.id",
        (format_instant(starts), format_instant(ends)),
    )
    entries: list[dict[str, Any]] = []
    for row in rows:
        if category is not None and row["category_code"] != category:
            continue
        status = str(row["status"])
        has_rental = row["rental_id"] is not None
        returned = row["returned_at"] is not None
        outcome = (
            status
            if status in ("cancelled", "expired")
            else ("confirmed_pending" if status in ("confirmed", "fulfilled") else "draft_pending")
        )
        if returned or has_rental:
            outcome = "returned" if returned else "out"
        created = parse_instant(str(row["created_at"]), field="created_at")
        entries.append(
            dict(
                depot_code=str(row["depot_code"]) if row["depot_code"] else "unattributed",
                month=(created.year, created.month),
                outcome=outcome,
                confirmed=status in ("confirmed", "fulfilled")
                or bool(row["confirmed_audit"])
                or has_rental,
                checked_out=has_rental,
                quoted_cents=int(row["quoted_cents"]),
            )
        )
    return entries


blank_month = cohort_blank_fn(
    ("zero", "bookings confirmed checked_out quoted_cents confirmed_quoted_cents"),
    ("zero", OUTCOMES),
)
