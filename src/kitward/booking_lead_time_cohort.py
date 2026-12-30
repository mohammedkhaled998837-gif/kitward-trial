"""Booking lead-time cohort: loading the created-in-window reservations.

The report module owns window validation and assembly; this layer
owns reading the cohort itself: every reservation created in the
half-open window, shaped into one entry per reservation with its
exact lead, same-day and within-24h flags, and the audit-derived
confirmed/cancelled instants beside. The cancellation audit detail
rides along under ``_cancelled_detail`` for the report's
cancelled-from view and is stripped before the entries are returned
to callers.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from kitward.booking_lead_time_support import DAY as _DAY
from kitward.booking_lead_time_support import bucket_name as _bucket_name
from kitward.booking_lead_time_support import rounded as _rounded
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant


def audit_events(
    store: Store, reservation_ids: list[int]
) -> dict[int, dict[str, tuple[datetime, str]]]:
    """Earliest confirmed/cancelled audit instant per reservation.

    One set-based query over the cohort. The earliest row wins: a
    reservation confirmed, cancelled and somehow confirmed again was
    first promised at the earliest confirmation, and first released
    at the earliest cancellation.
    """
    if not reservation_ids:
        return {}
    placeholders = ", ".join("?" for _ in reservation_ids)
    rows = store.fetch_all(
        f"""
        SELECT entity_id, action, detail, created_at
        FROM audit_log
        WHERE entity = 'reservation'
          AND action IN ('reservation.confirmed', 'reservation.cancelled')
          AND entity_id IN ({placeholders})
        ORDER BY created_at, id
        """,  # noqa: S608 - placeholders are generated, ids are bound
        tuple(reservation_ids),
    )
    events: dict[int, dict[str, tuple[datetime, str]]] = {}
    for row in rows:
        kind = "confirmed" if row["action"] == "reservation.confirmed" else "cancelled"
        per_reservation = events.setdefault(int(row["entity_id"]), {})
        if kind not in per_reservation:
            per_reservation[kind] = (
                parse_instant(str(row["created_at"]), field="audit created_at"),
                str(row["detail"]),
            )
    return events


def load(store: Store, start_text: str, end_text: str, wanted: str | None) -> list[dict[str, Any]]:
    """One entry per reservation created in ``[start_text, end_text)``.

    With ``wanted`` the cohort is that customer's reservations only;
    the caller has already refused an unknown code, so an empty
    result here is a customer with no bookings in the window, never
    a missing customer. Entries are in creation order.
    """
    rows = store.fetch_all(
        """
        SELECT r.id, r.status, r.starts_at, r.ends_at, r.created_at,
               r.quoted_cents, r.deposit_cents,
               cu.code AS customer_code, cu.name AS customer_name,
               cu.blocked AS blocked,
               COUNT(rl.asset_id) AS asset_count
        FROM reservations r
        JOIN customers cu ON cu.id = r.customer_id
        LEFT JOIN reservation_lines rl ON rl.reservation_id = r.id
        WHERE r.created_at >= ? AND r.created_at < ?
          AND (? IS NULL OR cu.code = ?)
        GROUP BY r.id, r.status, r.starts_at, r.ends_at, r.created_at,
                 r.quoted_cents, r.deposit_cents, cu.code, cu.name, cu.blocked
        ORDER BY r.created_at, r.id
        """,
        (start_text, end_text, wanted, wanted),
    )
    events = audit_events(store, [int(row["id"]) for row in rows])

    entries: list[dict[str, Any]] = []
    for row in rows:
        created = parse_instant(str(row["created_at"]), field="created_at")
        hire_start = parse_instant(str(row["starts_at"]), field="starts_at")
        hire_end = parse_instant(str(row["ends_at"]), field="ends_at")
        lead = int((hire_start - created).total_seconds())
        per_reservation = events.get(int(row["id"]), {})
        confirmed = per_reservation.get("confirmed")
        cancelled = per_reservation.get("cancelled")
        entries.append(
            {
                "reservation_id": int(row["id"]),
                "customer_code": str(row["customer_code"]),
                "customer_name": str(row["customer_name"]),
                "blocked": bool(row["blocked"]),
                "status": str(row["status"]),
                "created_at": str(row["created_at"]),
                "starts_at": str(row["starts_at"]),
                "ends_at": str(row["ends_at"]),
                "asset_count": int(row["asset_count"]),
                "quoted_cents": int(row["quoted_cents"]),
                "deposit_cents": int(row["deposit_cents"]),
                "lead_seconds": lead,
                "lead_days": _rounded(Decimal(lead) / Decimal(_DAY)),
                "bucket": _bucket_name(lead),
                "same_day": created.date() == hire_start.date(),
                "within_24h": 0 <= lead < _DAY,
                "hire_seconds": int((hire_end - hire_start).total_seconds()),
                "confirmed_at": format_instant(confirmed[0]) if confirmed else None,
                "confirmed_lead_seconds": (
                    int((hire_start - confirmed[0]).total_seconds()) if confirmed else None
                ),
                "cancelled_at": format_instant(cancelled[0]) if cancelled else None,
                "cancellation_notice_seconds": (
                    int((hire_start - cancelled[0]).total_seconds()) if cancelled else None
                ),
                "_cancelled_detail": cancelled[1] if cancelled else None,
            }
        )
    return entries
