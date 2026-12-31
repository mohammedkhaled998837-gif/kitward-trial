"""Booking funnel cohort loading: created reservations, set-based.

The loading and validation layer behind ``booking_funnel``: bound
and filter checks, then the created cohort with lines, rentals,
money and audit events shaped into per-booking entries whose stage
reach, outcome and contradictions the report layer only totals.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.ledger_rows import owed_extra_cents, stamp_tax_by_reservation
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant
from kitward.trend_support import Instant as Instant
from kitward.trend_support import required_moment as moment  # noqa: F401  (re-exported)

STAGES = ("created", "confirmed", "checked_out", "returned")


def between(later: datetime | None, earlier: datetime | None) -> int | None:
    if later is None or earlier is None:
        return None
    return int((later - earlier).total_seconds())


def cohort(store: Store, start: datetime, end: datetime) -> list[dict[str, Any]]:
    """Created cohort with lines, rentals, money and audit, set-based."""
    reservations = store.fetch_all(
        "SELECT r.id, r.status, r.starts_at, r.created_at, r.quoted_cents, "
        "r.deposit_cents, c.code AS customer_code, c.name AS customer_name, c.blocked, "
        "rt.id AS rental_id, rt.checked_out_at, rt.returned_at, "
        "rt.status AS rental_status, rt.deposit_held_cents FROM reservations r "
        "JOIN customers c ON c.id = r.customer_id "
        "LEFT JOIN rentals rt ON rt.reservation_id = r.id "
        "WHERE r.created_at >= ? AND r.created_at < ? ORDER BY r.created_at, r.id",
        (format_instant(start), format_instant(end)),
    )
    if not reservations:
        return []
    ids = [int(row["id"]) for row in reservations]
    marks = ", ".join("?" for _ in ids)
    lines = store.fetch_all(
        "SELECT l.reservation_id, a.code AS asset_code, d.code AS depot_code, "  # noqa: S608
        "g.code AS category_code FROM reservation_lines l "
        "JOIN assets a ON a.id = l.asset_id JOIN depots d ON d.id = a.depot_id "
        "JOIN categories g ON g.id = a.category_id "
        f"WHERE l.reservation_id IN ({marks}) ORDER BY d.code, a.code",
        tuple(ids),
    )
    audits = store.fetch_all(
        "SELECT entity_id, action, detail, created_at FROM audit_log "  # noqa: S608
        "WHERE entity = 'reservation' AND action IN "
        "('reservation.confirmed', 'reservation.cancelled', 'reservation.expired') "
        f"AND entity_id IN ({marks}) ORDER BY created_at, id",
        tuple(ids),
    )
    money = store.fetch_all(
        "SELECT rt.reservation_id, "  # noqa: S608
        "COALESCE((SELECT SUM(amount_cents) FROM charges WHERE rental_id = rt.id), 0) "
        "AS billed_cents, COALESCE((SELECT SUM(CASE WHEN kind = 'refund' "
        "AND lower(note) LIKE 'deposit refund%' THEN 0 WHEN kind = 'refund' "
        "THEN -amount_cents ELSE amount_cents END) FROM payments "
        "WHERE rental_id = rt.id AND kind IN ('payment', 'writeoff', 'refund')), 0) "
        "AS settled_cents, COALESCE((SELECT SUM(amount_cents) FROM payments "
        "WHERE rental_id = rt.id AND kind = 'refund' "
        "AND lower(note) LIKE 'deposit refund%'), 0) AS deposit_refunded_cents "
        f"FROM rentals rt WHERE rt.reservation_id IN ({marks})",
        tuple(ids),
    )
    lines_by: dict[int, list[Any]] = {}
    for line in lines:
        lines_by.setdefault(int(line["reservation_id"]), []).append(line)
    events: dict[int, dict[str, tuple[datetime, str]]] = {}
    for row in audits:
        kind = str(row["action"]).removeprefix("reservation.")
        per_reservation = events.setdefault(int(row["entity_id"]), {})
        if kind not in per_reservation:  # earliest event wins
            per_reservation[kind] = (
                parse_instant(str(row["created_at"]), field="audit created_at"),
                str(row["detail"]),
            )
    money_by = {int(row["reservation_id"]): row for row in money}
    stamp_tax_by_reservation(store, money_by, ids)

    entries: list[dict[str, Any]] = []
    for row in reservations:
        reservation_id = int(row["id"])
        status = str(row["status"])
        own_lines = lines_by.get(reservation_id, [])
        own_events = events.get(reservation_id, {})
        confirmed_event = own_events.get("confirmed")
        has_rental = row["rental_id"] is not None
        checked_out_at = (
            parse_instant(str(row["checked_out_at"]), field="checked_out_at")
            if has_rental
            else None
        )
        returned_at = (
            parse_instant(str(row["returned_at"]), field="returned_at")
            if row["returned_at"] is not None
            else None
        )
        exit_detail_early = (
            own_events.get("cancelled", (None, ""))[1] or own_events.get("expired", (None, ""))[1]
        )
        confirmed = (
            status in ("confirmed", "fulfilled")
            or confirmed_event is not None
            or has_rental
            or exit_detail_early.split(",")[0] == "was confirmed"
        )
        reached = {
            "created": True,
            "confirmed": confirmed,
            "checked_out": has_rental,
            "returned": returned_at is not None,
        }
        furthest = next(stage for stage in reversed(STAGES) if reached[stage])
        if returned_at is not None:
            outcome = "returned"
        elif has_rental:
            outcome = "out"
        elif status in ("cancelled", "expired"):
            outcome = status
        elif status in ("confirmed", "fulfilled"):
            # Fulfilled with no rental row never actually checked out.
            outcome = "confirmed_pending"
        else:
            outcome = "draft_pending"
        cancelled_detail = own_events.get("cancelled", (None, ""))[1]
        expired_detail = own_events.get("expired", (None, ""))[1]
        exit_detail = cancelled_detail or expired_detail
        exit_from = None
        if outcome in ("cancelled", "expired"):
            exit_from = {"was draft": "draft", "was confirmed": "confirmed"}.get(
                exit_detail.split(",")[0], "confirmed" if confirmed else "draft"
            )
        created = parse_instant(str(row["created_at"]), field="created_at")
        starts = parse_instant(str(row["starts_at"]), field="starts_at")
        confirmed_at = confirmed_event[0] if confirmed_event else None
        own_money = money_by.get(reservation_id)
        entry: dict[str, Any] = dict(
            reservation_id=reservation_id,
            customer_code=str(row["customer_code"]),
            customer_name=str(row["customer_name"]),
            blocked=bool(row["blocked"]),
            status=status,
            outcome=outcome,
            exit_from=exit_from,
            furthest_stage=furthest,
            reached=reached,
            created_at=created,
            starts_at=starts,
            confirmed_at=confirmed_at,
            checked_out_at=checked_out_at,
            returned_at=returned_at,
            asset_codes=[str(line["asset_code"]) for line in own_lines],
            depot_code=str(own_lines[0]["depot_code"]) if own_lines else None,
            category_code=str(own_lines[0]["category_code"]) if own_lines else None,
            quoted_cents=int(row["quoted_cents"]),
            deposit_cents=int(row["deposit_cents"]),
            billed_cents=int(own_money["billed_cents"]) if own_money else 0,
            tax_cents=owed_extra_cents(own_money) if own_money else 0,
            settled_cents=int(own_money["settled_cents"]) if own_money else 0,
            deposit_held_cents=int(row["deposit_held_cents"] or 0),
            deposit_refunded_cents=int(own_money["deposit_refunded_cents"]) if own_money else 0,
            missing_confirmation_audit=confirmed and confirmed_event is None,
            status_rental_mismatch=has_rental and status != "fulfilled",
            rental_status_mismatch=has_rental
            and (str(row["rental_status"]) == "returned") != (returned_at is not None),
            seconds_to_confirm=between(confirmed_at, created),
            seconds_confirm_to_checkout=between(checked_out_at, confirmed_at),
            seconds_to_checkout=between(checked_out_at, created),
            checkout_offset_seconds=between(checked_out_at, starts),
            hire_seconds=between(returned_at, checked_out_at),
        )
        entries.append(entry)
    return entries
