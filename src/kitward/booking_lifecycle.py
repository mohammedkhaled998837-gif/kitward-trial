"""Reservation lifecycle transitions: confirmation, cancellation, expiry.

A draft blocks nothing; confirmation is the moment the booking becomes a
promise, so every clash is re-checked inside the write transaction at
confirm time. Cancellation releases a draft or confirmed reservation,
and expiry retires drafts and confirmed bookings whose half-open window
has fully passed. Each transition is audited with its actor.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.booking_checks import checked_instant as _checked_instant
from kitward.booking_checks import checked_reservation_id as _checked_reservation_id
from kitward.booking_checks import reservation_dict as _reservation_dict
from kitward.booking_conflicts import _check_asset_free
from kitward.errors import NotFoundError, StateError, ValidationError
from kitward.store import Store
from kitward.validation import require_actor

__all__ = [
    "cancel_reservation",
    "confirm_reservation",
    "expire_reservations",
]


def confirm_reservation(store: Store, actor: str, reservation_id: int) -> dict[str, Any]:
    """Confirm a draft, re-checking every clash under the write lock.

    Only a draft can be confirmed. A blocked customer cannot take new
    bookings even if the draft predates the block. Every asset must be
    free for the whole window: no overlapping confirmed or fulfilled
    reservation, no overlapping scheduled or in-progress maintenance, no
    overlapping planned or in-transit transfer, and the asset itself must
    not be in maintenance, retired or lost.
    """
    checked_actor = require_actor(actor)
    checked_id = _checked_reservation_id(reservation_id)
    with store.transaction() as conn:
        row = store.fetch_one(
            "SELECT r.id, r.status, r.starts_at, r.ends_at, "
            "c.code AS customer_code, c.blocked FROM reservations AS r "
            "JOIN customers AS c ON c.id = r.customer_id WHERE r.id = ?",
            (checked_id,),
        )
        if row is None:
            raise NotFoundError(f"reservation {checked_id} does not exist")
        if row["status"] != "draft":
            raise StateError(
                f"reservation {checked_id} is {row['status']}; only a draft can be confirmed",
                code="bad_transition",
            )
        if row["blocked"]:
            raise StateError(
                f"customer {row['customer_code']!r} is blocked and cannot confirm new bookings",
                code="customer_blocked",
            )
        assets = store.fetch_all(
            "SELECT a.id, a.code, a.status FROM reservation_lines AS rl "
            "JOIN assets AS a ON a.id = rl.asset_id "
            "WHERE rl.reservation_id = ? ORDER BY a.code",
            (checked_id,),
        )
        if not assets:
            raise ValidationError(
                "a reservation needs at least one asset or kit", code="empty_selection"
            )
        notes = []
        for asset in assets:
            note = _check_asset_free(
                store,
                checked_id,
                asset,
                str(row["starts_at"]),
                str(row["ends_at"]),
            )
            if note is not None:
                notes.append(note)
        conn.execute(
            "UPDATE reservations SET status = 'confirmed' WHERE id = ?",
            (checked_id,),
        )
        store.audit(
            checked_actor,
            "reservation.confirmed",
            "reservation",
            checked_id,
            f"customer {row['customer_code']}, {len(assets)} asset(s)",
        )
        result = _reservation_dict(store, checked_id)
        if notes:
            result["turnaround_notes"] = notes
        return result


def cancel_reservation(store: Store, actor: str, reservation_id: int) -> dict[str, Any]:
    """Cancel a draft or confirmed reservation, releasing its assets."""
    checked_actor = require_actor(actor)
    checked_id = _checked_reservation_id(reservation_id)
    with store.transaction() as conn:
        row = store.fetch_one("SELECT id, status FROM reservations WHERE id = ?", (checked_id,))
        if row is None:
            raise NotFoundError(f"reservation {checked_id} does not exist")
        if row["status"] not in ("draft", "confirmed"):
            raise StateError(
                f"reservation {checked_id} is {row['status']} and cannot be cancelled",
                code="bad_transition",
            )
        conn.execute(
            "UPDATE reservations SET status = 'cancelled' WHERE id = ?",
            (checked_id,),
        )
        store.audit(
            checked_actor,
            "reservation.cancelled",
            "reservation",
            checked_id,
            f"was {row['status']}",
        )
        return _reservation_dict(store, checked_id)


def expire_reservations(store: Store, actor: str, now: datetime) -> int:
    """Expire drafts and confirmed bookings whose window has fully passed.

    A reservation ending exactly at ``now`` has passed: its half-open
    window no longer contains the present instant. Fulfilled, cancelled
    and already-expired reservations are untouched. Returns how many
    reservations expired.
    """
    checked_actor = require_actor(actor)
    now_text = _checked_instant(now, field="now")
    with store.transaction() as conn:
        stale = store.fetch_all(
            "SELECT id, status FROM reservations "
            "WHERE status IN ('draft', 'confirmed') AND ends_at <= ? "
            "ORDER BY ends_at, id",
            (now_text,),
        )
        for row in stale:
            conn.execute(
                "UPDATE reservations SET status = 'expired' WHERE id = ?",
                (row["id"],),
            )
            store.audit(
                checked_actor,
                "reservation.expired",
                "reservation",
                int(row["id"]),
                f"was {row['status']}, window ended by {now_text}",
            )
        return len(stale)
