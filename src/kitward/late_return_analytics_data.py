"""Data loading for late-return analytics.

Split from kitward.late_return_analytics at the loading seam: the
returned-rental cohort in the window, with its lines and late
charges, and the still-out overdue chase list. Summarising,
grouping and ranking the cohort stay in the parent module.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.rentals import LATE_GRACE
from kitward.store import Store
from kitward.timeparse import format_instant, late_days, parse_instant


def _cohort(store: Store, start: datetime, end: datetime) -> list[dict[str, Any]]:
    """Returned rentals in the window with lines and late charges.

    Three set-based queries: the rentals, their reservation lines
    (for rates and depot/category attribution) and their late
    charges. Nothing is fetched per rental.
    """
    rentals = store.connection.execute(
        "SELECT r.id, r.due_at, r.returned_at, c.code AS customer_code, "
        "c.name AS customer_name, c.contact AS customer_contact, c.blocked "
        "FROM rentals r "
        "JOIN reservations v ON v.id = r.reservation_id "
        "JOIN customers c ON c.id = v.customer_id "
        "WHERE r.status = 'returned' AND r.returned_at >= ? AND r.returned_at < ? "
        "ORDER BY r.returned_at, r.id",
        (format_instant(start), format_instant(end)),
    ).fetchall()
    if not rentals:
        return []
    ids = [int(row["id"]) for row in rentals]
    marks = ", ".join("?" for _ in ids)
    lines = store.connection.execute(
        "SELECT r.id AS rental_id, a.code AS asset_code, d.code AS depot_code, "  # noqa: S608
        "g.code AS category_code, l.daily_rate_cents "
        "FROM rentals r "
        "JOIN reservation_lines l ON l.reservation_id = r.reservation_id "
        "JOIN assets a ON a.id = l.asset_id "
        "JOIN depots d ON d.id = a.depot_id "
        "JOIN categories g ON g.id = a.category_id "
        f"WHERE r.id IN ({marks}) "
        "ORDER BY d.code, a.code",
        ids,
    ).fetchall()
    charges = store.connection.execute(
        "SELECT rental_id, SUM(amount_cents) AS total, COUNT(*) AS n "  # noqa: S608
        f"FROM charges WHERE kind = 'late' AND rental_id IN ({marks}) "
        "GROUP BY rental_id",
        ids,
    ).fetchall()
    lines_by_rental: dict[int, list[Any]] = {}
    for line in lines:
        lines_by_rental.setdefault(int(line["rental_id"]), []).append(line)
    charged = {int(row["rental_id"]): (int(row["total"]), int(row["n"])) for row in charges}

    entries: list[dict[str, Any]] = []
    for row in rentals:
        rental_id = int(row["id"])
        due = parse_instant(str(row["due_at"]), field="due_at")
        returned = parse_instant(str(row["returned_at"]), field="returned_at")
        rental_lines = lines_by_rental.get(rental_id, [])
        daily_total = sum(int(line["daily_rate_cents"]) for line in rental_lines)
        days = late_days(due, returned, grace=LATE_GRACE)
        late_charged, late_charge_count = charged.get(rental_id, (0, 0))
        entries.append(
            {
                "rental_id": rental_id,
                "customer_code": str(row["customer_code"]),
                "customer_name": str(row["customer_name"]),
                "customer_contact": str(row["customer_contact"]),
                "blocked": bool(row["blocked"]),
                "due_at": due,
                "returned_at": returned,
                "late_seconds": max(0, int((returned - due).total_seconds())),
                "early_seconds": max(0, int((due - returned).total_seconds())),
                "late_days": days,
                "late": days > 0,
                "within_grace": days == 0 and returned > due,
                "daily_rate_cents": daily_total,
                "late_expected_cents": days * daily_total,
                "late_charged_cents": late_charged,
                "late_charge_count": late_charge_count,
                "depot_code": str(rental_lines[0]["depot_code"]) if rental_lines else None,
                "category_code": (str(rental_lines[0]["category_code"]) if rental_lines else None),
                "asset_codes": [str(line["asset_code"]) for line in rental_lines],
            }
        )
    return entries


def _still_out_overdue(store: Store, end: datetime) -> dict[str, Any]:
    rows = store.connection.execute(
        "SELECT r.id, r.due_at, c.code AS customer_code FROM rentals r "
        "JOIN reservations v ON v.id = r.reservation_id "
        "JOIN customers c ON c.id = v.customer_id "
        "WHERE r.status = 'out' AND r.due_at < ? ORDER BY r.due_at, r.id",
        (format_instant(end),),
    ).fetchall()
    overdue: list[dict[str, Any]] = []
    for row in rows:
        due = parse_instant(str(row["due_at"]), field="due_at")
        seconds = int((end - due).total_seconds())
        overdue.append(
            {
                "rental_id": int(row["id"]),
                "customer_code": str(row["customer_code"]),
                "due_at": format_instant(due),
                "overdue_seconds": seconds,
                "late_days": late_days(due, end, grace=LATE_GRACE),
            }
        )
    return {
        "as_of": format_instant(end),
        "count": len(overdue),
        "billable_count": sum(1 for item in overdue if item["late_days"] > 0),
        "total_overdue_seconds": sum(item["overdue_seconds"] for item in overdue),
        "max_overdue_seconds": max((item["overdue_seconds"] for item in overdue), default=None),
        "rentals": overdue,
    }
