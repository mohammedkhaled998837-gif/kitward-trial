"""Booking cancellation cohort loading: created bookings and timing.

The cohort is reservations created in the half-open window, with
their lines and earliest confirmed/cancelled audit events, loaded
in three set-based queries. Notice/lead bucket ranges live here
because each entry is stamped with its notice bucket at load time;
the report layer reads the same ranges for its bucket tables.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant

DAY = 86400

# (minimum inclusive, maximum exclusive); names differ only below zero.
_LOWS: list[int | None] = [None, 0, DAY, 7 * DAY, 14 * DAY, 30 * DAY]
_HIGHS: list[int | None] = [0, DAY, 7 * DAY, 14 * DAY, 30 * DAY, None]
_RANGES = tuple(zip(_LOWS, _HIGHS, strict=True))
_NAMES = ["under_24h", "days_1_to_6", "days_7_to_13", "days_14_to_29", "days_30_plus"]


def _buckets(first: str) -> tuple[tuple[str, int | None, int | None], ...]:
    names = (first, *_NAMES)
    return tuple((name, low, high) for name, (low, high) in zip(names, _RANGES, strict=True))


NOTICE_BUCKETS = _buckets("after_start")
LEAD_BUCKETS = _buckets("negative")


def bucket_name(value: int, buckets: tuple[tuple[str, int | None, int | None], ...]) -> str:
    for name, minimum, maximum in buckets:
        if (minimum is None or value >= minimum) and (maximum is None or value < maximum):
            return name
    raise AssertionError("bucket ranges cover every value")  # pragma: no cover


def cohort(store: Store, start: datetime, end: datetime) -> list[dict[str, Any]]:
    """Created cohort with lines and audit events, in three queries."""
    reservations = store.fetch_all(
        "SELECT r.id, r.status, r.starts_at, r.ends_at, r.created_at, "
        "r.quoted_cents, r.deposit_cents, c.code AS customer_code, "
        "c.name AS customer_name, c.contact AS customer_contact, c.blocked "
        "FROM reservations r JOIN customers c ON c.id = r.customer_id "
        "WHERE r.created_at >= ? AND r.created_at < ? "
        "ORDER BY r.created_at, r.id",
        (format_instant(start), format_instant(end)),
    )
    if not reservations:
        return []
    ids = [int(row["id"]) for row in reservations]
    marks = ", ".join("?" for _ in ids)
    lines = store.fetch_all(
        "SELECT l.reservation_id, a.code AS asset_code, d.code AS depot_code, "  # noqa: S608
        "g.code AS category_code, l.daily_rate_cents, l.deposit_cents "
        "FROM reservation_lines l JOIN assets a ON a.id = l.asset_id "
        "JOIN depots d ON d.id = a.depot_id "
        "JOIN categories g ON g.id = a.category_id "
        f"WHERE l.reservation_id IN ({marks}) ORDER BY d.code, a.code",
        tuple(ids),
    )
    audits = store.fetch_all(
        "SELECT entity_id, action, detail, created_at FROM audit_log "  # noqa: S608
        "WHERE entity = 'reservation' "
        "AND action IN ('reservation.confirmed', 'reservation.cancelled') "
        f"AND entity_id IN ({marks}) ORDER BY created_at, id",
        tuple(ids),
    )
    lines_by_reservation: dict[int, list[Any]] = {}
    for line in lines:
        lines_by_reservation.setdefault(int(line["reservation_id"]), []).append(line)
    events: dict[int, dict[str, tuple[datetime, str]]] = {}
    for row in audits:
        kind = "confirmed" if row["action"] == "reservation.confirmed" else "cancelled"
        per_reservation = events.setdefault(int(row["entity_id"]), {})
        if kind not in per_reservation:  # earliest event wins
            per_reservation[kind] = (
                parse_instant(str(row["created_at"]), field="audit created_at"),
                str(row["detail"]),
            )

    entries: list[dict[str, Any]] = []
    for row in reservations:
        reservation_id = int(row["id"])
        created = parse_instant(str(row["created_at"]), field="created_at")
        hire_start = parse_instant(str(row["starts_at"]), field="starts_at")
        hire_end = parse_instant(str(row["ends_at"]), field="ends_at")
        own_lines = lines_by_reservation.get(reservation_id, [])
        hire_seconds = int((hire_end - hire_start).total_seconds())
        status = str(row["status"])
        per_reservation = events.get(reservation_id, {})
        confirmed = per_reservation.get("confirmed")
        cancelled_event = per_reservation.get("cancelled")
        cancelled = status == "cancelled"
        cancelled_at = cancelled_event[0] if cancelled and cancelled_event else None
        detail = cancelled_event[1] if cancelled and cancelled_event else None
        cancelled_from = None
        if cancelled:
            cancelled_from = {"was draft": "draft", "was confirmed": "confirmed"}.get(
                detail or "", "unknown"
            )
        notice = int((hire_start - cancelled_at).total_seconds()) if cancelled_at else None
        entry = dict(reservation_id=reservation_id, customer_code=str(row["customer_code"]))
        entry.update(customer_name=str(row["customer_name"]), blocked=bool(row["blocked"]))
        entry.update(customer_contact=str(row["customer_contact"]), status=status)
        entry.update(created_at=created, starts_at=hire_start, ends_at=hire_end)
        entry.update(lead_seconds=int((hire_start - created).total_seconds()))
        entry.update(hire_seconds=hire_seconds, asset_count=len(own_lines))
        entry.update(asset_codes=[str(line["asset_code"]) for line in own_lines])
        entry.update(depot_code=str(own_lines[0]["depot_code"]) if own_lines else None)
        entry.update(category_code=str(own_lines[0]["category_code"]) if own_lines else None)
        entry.update(quoted_cents=int(row["quoted_cents"]), deposit_cents=int(row["deposit_cents"]))
        entry.update(line_daily_rate_cents=sum(int(x["daily_rate_cents"]) for x in own_lines))
        entry.update(line_deposit_cents=sum(int(x["deposit_cents"]) for x in own_lines))
        entry.update(released_asset_seconds=hire_seconds * len(own_lines) if cancelled else 0)
        entry.update(cancelled=cancelled, cancelled_at=cancelled_at)
        entry.update(cancelled_from=cancelled_from, notice_seconds=notice)
        entry["notice_bucket"] = (
            bucket_name(notice, NOTICE_BUCKETS)
            if notice is not None
            else "unknown_notice"
            if cancelled
            else None
        )
        entry["age_at_cancellation_seconds"] = (
            int((cancelled_at - created).total_seconds()) if cancelled_at else None
        )
        entry.update(confirmed_at=confirmed[0] if confirmed else None)
        entry["confirmed_age_at_cancellation_seconds"] = (
            int((cancelled_at - confirmed[0]).total_seconds())
            if cancelled_at and confirmed
            else None
        )
        entry.update(has_cancellation_audit=cancelled_event is not None)
        entries.append(entry)
    return entries
