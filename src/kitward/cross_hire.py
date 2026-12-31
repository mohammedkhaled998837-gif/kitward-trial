"""Cross-hire: a supplier's asset hired in for one customer booking.

When the fleet is fully out, the shop hires an equivalent asset from
another rental firm and re-hires it to the customer. The temporary
asset is deliberately not a fleet asset: no ``assets`` row is created,
so fleet counts, valuation and utilization never treat it as owned.
What is recorded is the supplier, the customer reservation it covers,
the agreed supplier cost against the agreed customer charge (the
margin between them, in exact cents), and the instant it must go back
to the supplier, so an overdue return is visible before the supplier
charges another day. The customer charge is the agreed figure for the
margin; it is not posted to the rental ledger by this slice.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from kitward.errors import (
    ConflictError,
    EnvironmentError_,
    NotFoundError,
    StateError,
    ValidationError,
)
from kitward.money import require_cents
from kitward.scoped_trend_support import UTC as UTC
from kitward.store import Store, read_fetchers, utc_now
from kitward.timeparse import aware_instant, format_instant, parse_instant
from kitward.validation import checked_optional_text, require_actor, require_text
from kitward.vendors import _vendor_row

CROSS_HIRE_STATUSES = ("planned", "on_hire", "returned", "cancelled")


def _read_failed(exc: object) -> EnvironmentError_:
    return EnvironmentError_(
        f"cross-hire records could not be read: {exc}; this is a read "
        "failure, not an empty cross-hire list",
        code="cross_hire_read_failed",
    )


_fetch_all, _fetch_one = read_fetchers(_read_failed)


def _shop_zone(store: Store) -> tuple[ZoneInfo | timezone, str]:
    """Configured shop timezone for display; UTC until the shop is set up.

    A stored name that no longer resolves is a read failure, never a
    silent fall back to some other zone.
    """
    row = _fetch_one(store, "SELECT timezone FROM shop_settings WHERE id = 1")
    if row is None:
        return UTC, "UTC"
    name = str(row["timezone"]).strip()
    try:
        return ZoneInfo(name), name
    except (ZoneInfoNotFoundError, ValueError, KeyError) as exc:
        raise _read_failed(f"configured shop timezone {name!r} is unreadable") from exc


def _checked_id(value: int, *, field: str = "cross_hire_id") -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValidationError(f"{field} must be a positive whole number", code="bad_int")
    return value


def _row(store: Store, cross_hire_id: int) -> dict[str, Any]:
    row = _fetch_one(
        store,
        "SELECT ch.*, v.code AS vendor_code, c.code AS customer_code, "
        "r.status AS reservation_status, r.starts_at AS reservation_starts_at, "
        "r.ends_at AS reservation_ends_at, rt.id AS rental_id "
        "FROM cross_hires ch "
        "JOIN vendors v ON v.id = ch.vendor_id "
        "JOIN reservations r ON r.id = ch.reservation_id "
        "JOIN customers c ON c.id = r.customer_id "
        "LEFT JOIN rentals rt ON rt.reservation_id = r.id "
        "WHERE ch.id = ?",
        (cross_hire_id,),
    )
    if row is None:
        raise NotFoundError(f"no cross-hire with id {cross_hire_id}", code="cross_hire_not_found")
    return row


def _present(store: Store, row: dict[str, Any], *, as_of: datetime | None = None) -> dict[str, Any]:
    zone, zone_name = _shop_zone(store)
    try:
        due = parse_instant(str(row["supplier_return_due_at"]), field="supplier_return_due_at")
        cost = row["supplier_cost_cents"]
        charge = row["customer_charge_cents"]
        if type(cost) is not int or type(charge) is not int:
            raise ValueError("stored cross-hire amounts are not integer cents")
    except (ValidationError, ValueError) as exc:
        raise _read_failed(exc) from exc
    moment = as_of or utc_now()
    overdue = row["status"] in ("planned", "on_hire") and due < moment
    presented = dict(row)
    presented["margin_cents"] = charge - cost
    presented["supplier_return_due_local"] = due.astimezone(zone).strftime("%Y-%m-%d %H:%M")
    presented["timezone"] = zone_name
    presented["overdue"] = 1 if overdue else 0
    return presented


def create_cross_hire(
    store: Store,
    actor: str,
    vendor_code: str,
    reservation_id: int,
    description: str,
    starts_at: datetime,
    supplier_return_due_at: datetime,
    supplier_cost_cents: int,
    customer_charge_cents: int,
    supplier_ref: str = "",
    note: str = "",
) -> dict[str, Any]:
    """Hire a supplier asset in against one customer reservation.

    The supplier window must overlap the reservation window; the asset
    itself never joins the fleet.
    """
    actor = require_actor(actor)
    cleaned_description = require_text(description, field="description")
    cleaned_ref = checked_optional_text(supplier_ref, field="supplier_ref", max_length=100)
    cleaned_note = checked_optional_text(note, field="note")
    start = aware_instant(starts_at, field="starts_at", fractional="refuse")
    due = aware_instant(supplier_return_due_at, field="supplier_return_due_at", fractional="refuse")
    if due <= start:
        raise ValidationError(
            "supplier return due must be after the cross-hire starts", code="bad_window"
        )
    cost = require_cents(supplier_cost_cents, field="supplier_cost", minimum=0)
    charge = require_cents(customer_charge_cents, field="customer_charge", minimum=0)
    reservation_id = _checked_id(reservation_id, field="reservation_id")
    with store.transaction() as conn:
        vendor = _vendor_row(store, vendor_code)
        if not vendor["active"]:
            raise StateError(
                f"vendor {vendor['code']!r} is inactive and cannot supply a cross-hire",
                code="vendor_inactive",
            )
        reservation = _fetch_one(
            store, "SELECT * FROM reservations WHERE id = ?", (reservation_id,)
        )
        if reservation is None:
            raise NotFoundError(
                f"no reservation with id {reservation_id}", code="reservation_not_found"
            )
        if reservation["status"] in ("cancelled", "expired"):
            raise StateError(
                f"reservation {reservation_id} is {reservation['status']} and cannot "
                "take a cross-hire",
                code="reservation_closed",
            )
        res_start = parse_instant(str(reservation["starts_at"]), field="reservation starts_at")
        res_end = parse_instant(str(reservation["ends_at"]), field="reservation ends_at")
        if not (start < res_end and res_start < due):
            raise ValidationError(
                "cross-hire window must overlap the reservation window "
                f"({reservation['starts_at']} to {reservation['ends_at']})",
                code="bad_window",
            )
        if cleaned_ref:
            clash = _fetch_one(
                store,
                "SELECT id FROM cross_hires WHERE vendor_id = ? AND supplier_ref = ? "
                "AND status != 'cancelled'",
                (vendor["id"], cleaned_ref),
            )
            if clash is not None:
                raise ConflictError(
                    f"supplier reference {cleaned_ref!r} is already cross-hire "
                    f"{clash['id']} from this vendor",
                    code="duplicate_supplier_ref",
                )
        cursor = conn.execute(
            "INSERT INTO cross_hires(vendor_id, reservation_id, description, supplier_ref, "
            "starts_at, supplier_return_due_at, status, supplier_cost_cents, "
            "customer_charge_cents, note, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, 'planned', ?, ?, ?, ?)",
            (
                vendor["id"],
                reservation_id,
                cleaned_description,
                cleaned_ref,
                format_instant(start),
                format_instant(due),
                cost,
                charge,
                cleaned_note,
                format_instant(utc_now()),
            ),
        )
        store.audit(actor, "cross_hire.create", "cross_hire", cursor.lastrowid, cleaned_ref)
        return _present(store, _row(store, int(cursor.lastrowid or 0)))


def transfer_cross_hires(
    store: Store,
    reservation_id: int,
    new_reservation_id: int,
    starts_at: datetime,
    ends_at: datetime,
) -> None:
    """Move a booking's live cross-hires to its replacement booking.

    Moving a booking cancels the old reservation and confirms a new
    one; a planned or on-hire supplier asset covers the customer
    booking, not the cancelled row, so it moves with the booking
    instead of stranding the supplier cost there. The supplier
    window is the agreed one and does not move: a replacement window
    it no longer overlaps refuses by name, so the clerk renegotiates
    with the supplier instead of the screen silently promising an
    asset that will not be there. Returned and cancelled cross-hires
    are history and stay on the old booking. Runs inside the move's
    transaction, so a refusal rolls the whole move back.
    """
    reservation_id = _checked_id(reservation_id, field="reservation_id")
    new_reservation_id = _checked_id(new_reservation_id, field="new_reservation_id")
    start = aware_instant(starts_at, field="starts_at", fractional="refuse")
    end = aware_instant(ends_at, field="ends_at", fractional="refuse")
    rows = _fetch_all(
        store,
        "SELECT id, starts_at, supplier_return_due_at FROM cross_hires "
        "WHERE reservation_id = ? AND status IN ('planned', 'on_hire') ORDER BY id",
        (reservation_id,),
    )
    for row in rows:
        try:
            hired_from = parse_instant(str(row["starts_at"]), field="cross-hire starts_at")
            due = parse_instant(str(row["supplier_return_due_at"]), field="supplier_return_due_at")
        except ValidationError as exc:
            raise _read_failed(exc) from exc
        if not (hired_from < end and start < due):
            raise ConflictError(
                f"cross-hire {row['id']} covers {row['starts_at']} to "
                f"{row['supplier_return_due_at']} and does not cover the moved "
                "booking window; nothing was moved — renegotiate the supplier "
                "window or cancel the cross-hire first",
                code="cross_hire_window",
            )
    store.connection.execute(
        "UPDATE cross_hires SET reservation_id = ? "
        "WHERE reservation_id = ? AND status IN ('planned', 'on_hire')",
        (new_reservation_id, reservation_id),
    )


def get_cross_hire(
    store: Store, cross_hire_id: int, as_of: datetime | None = None
) -> dict[str, Any]:
    moment = aware_instant(as_of, field="as_of", fractional="refuse") if as_of is not None else None
    return _present(store, _row(store, _checked_id(cross_hire_id)), as_of=moment)


def list_cross_hires(
    store: Store, status: str | None = None, overdue: bool = False, as_of: datetime | None = None
) -> list[dict[str, Any]]:
    """Cross-hires by supplier return due; overdue ones only when asked."""
    if status is not None and status not in CROSS_HIRE_STATUSES:
        raise ValidationError(
            f"status must be one of {', '.join(CROSS_HIRE_STATUSES)}", code="bad_choice"
        )
    moment = aware_instant(as_of, field="as_of", fractional="refuse") if as_of is not None else None
    rows = _fetch_all(
        store,
        "SELECT ch.*, v.code AS vendor_code, c.code AS customer_code, "
        "r.status AS reservation_status, r.starts_at AS reservation_starts_at, "
        "r.ends_at AS reservation_ends_at, rt.id AS rental_id "
        "FROM cross_hires ch "
        "JOIN vendors v ON v.id = ch.vendor_id "
        "JOIN reservations r ON r.id = ch.reservation_id "
        "JOIN customers c ON c.id = r.customer_id "
        "LEFT JOIN rentals rt ON rt.reservation_id = r.id "
        "ORDER BY ch.supplier_return_due_at, ch.id",
    )
    presented = [_present(store, row, as_of=moment) for row in rows]
    if status is not None:
        presented = [row for row in presented if row["status"] == status]
    if overdue:
        presented = [row for row in presented if row["overdue"]]
    return presented


def _transition(
    store: Store,
    actor: str,
    cross_hire_id: int,
    *,
    from_statuses: tuple[str, ...],
    to_status: str,
    action: str,
    at: datetime | None = None,
    detail: str = "",
) -> dict[str, Any]:
    actor = require_actor(actor)
    cross_hire_id = _checked_id(cross_hire_id)
    moment = aware_instant(at, field="at", fractional="refuse") if at is not None else utc_now()
    with store.transaction() as conn:
        row = _row(store, cross_hire_id)
        if row["status"] not in from_statuses:
            raise StateError(
                f"cross-hire {cross_hire_id} is {row['status']} and cannot become {to_status}",
                code="cross_hire_state",
            )
        if to_status == "returned":
            conn.execute(
                "UPDATE cross_hires SET status = 'returned', returned_to_supplier_at = ? "
                "WHERE id = ?",
                (format_instant(moment), cross_hire_id),
            )
        else:
            conn.execute(
                "UPDATE cross_hires SET status = ? WHERE id = ?", (to_status, cross_hire_id)
            )
        store.audit(actor, action, "cross_hire", cross_hire_id, detail)
        return _present(store, _row(store, cross_hire_id))


def receive_cross_hire(
    store: Store, actor: str, cross_hire_id: int, at: datetime | None = None
) -> dict[str, Any]:
    """The supplier asset has arrived; it is now on hire to the shop."""
    return _transition(
        store,
        actor,
        cross_hire_id,
        from_statuses=("planned",),
        to_status="on_hire",
        action="cross_hire.receive",
        at=at,
    )


def return_cross_hire(
    store: Store, actor: str, cross_hire_id: int, at: datetime | None = None
) -> dict[str, Any]:
    """The temporary asset has gone back to the supplier."""
    return _transition(
        store,
        actor,
        cross_hire_id,
        from_statuses=("on_hire",),
        to_status="returned",
        action="cross_hire.return",
        at=at,
    )


def cancel_cross_hire(
    store: Store, actor: str, cross_hire_id: int, reason: str = ""
) -> dict[str, Any]:
    """Cancel before the supplier asset arrives; on hire must be returned."""
    cleaned_reason = checked_optional_text(reason, field="reason")
    return _transition(
        store,
        actor,
        cross_hire_id,
        from_statuses=("planned",),
        to_status="cancelled",
        action="cross_hire.cancel",
        detail=cleaned_reason,
    )


__all__ = [
    "CROSS_HIRE_STATUSES",
    "cancel_cross_hire",
    "create_cross_hire",
    "get_cross_hire",
    "list_cross_hires",
    "receive_cross_hire",
    "return_cross_hire",
    "transfer_cross_hires",
]
