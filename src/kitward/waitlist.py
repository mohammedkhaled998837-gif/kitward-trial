"""Waitlist: queue for an asset window, promotion sweeps and notifications.

A customer who cannot book an asset for the window they want joins the
waitlist for that exact asset and window. Joining holds nothing: it is a
place in a queue, not a promise. A promotion sweep walks the queue in
join order and, for every entry whose window has not started yet and
whose asset is free for the whole window, creates a *draft* reservation
with rates snapshotted at promotion time and notifies the customer.
The draft still blocks nothing, exactly like any other draft in
:mod:`kitward.bookings`; the customer must confirm it, and confirmation
re-checks every clash. Entries whose window has already ended, or
whose asset has been retired and can never be offered, expire with a
notification instead of lingering in the queue forever.

Fairness rule: entries are considered strictly in join order (FIFO),
but a blocked entry never blocks the queue behind it. An entry whose
asset is still booked, in maintenance, being transferred or otherwise
unavailable simply stays waiting, and a later entry for a different
asset or a different window may still promote in the same sweep.
Because promotion produces a draft rather than a hold, two waiting
entries for the same asset and overlapping windows may both be offered
drafts in one sweep; the first customer to confirm takes the asset and
the other confirmation then fails with the usual booking conflict.
That mirrors the rest of Kitward, where only a confirmed or fulfilled
reservation holds an asset.

All windows are half-open, ``[starts_at, ends_at)``, matching bookings:
a confirmed reservation ending at 09:00 does not block a waitlist window
starting at 09:00.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.errors import ConflictError, NotFoundError, StateError, ValidationError
from kitward.notifications import (
    NOTIFICATION_KINDS,
    list_notifications,
    mark_notification_read,
)
from kitward.store import Store, utc_now
from kitward.timeparse import format_instant, require_window
from kitward.validation import require_actor, require_code
from kitward.waitlist_checks import asset_row as _asset_row
from kitward.waitlist_checks import checked_choice as _checked_choice
from kitward.waitlist_checks import checked_optional_text as _checked_optional_text
from kitward.waitlist_checks import customer_row as _customer_row
from kitward.waitlist_checks import require_instant as _require_instant
from kitward.waitlist_promotion import (
    _ENTRY_SELECT,
    _asset_free,
    _entry_dict,
    _expire_entry,
    _promote_entry,
)

WAITLIST_STATUSES = ("waiting", "promoted", "cancelled", "expired")

# Re-exported: the inbox lives in kitward.notifications, but callers
# have always reached it through the waitlist that fills it.
__all__ = [
    "NOTIFICATION_KINDS",
    "WAITLIST_STATUSES",
    "join_waitlist",
    "leave_waitlist",
    "list_notifications",
    "list_waitlist",
    "mark_notification_read",
    "promote_waitlist",
]


def join_waitlist(
    store: Store,
    actor: str,
    customer_code: str,
    asset_code: str,
    starts_at: datetime,
    ends_at: datetime,
    note: str = "",
) -> dict[str, Any]:
    """Queue ``customer_code`` for ``asset_code`` over one exact window.

    The customer and asset must exist, the customer must not be blocked
    (a blocked customer cannot confirm, so queueing them would only
    produce an offer they cannot take), and the window must end after
    it starts. One waiting entry per customer, asset and window: an
    exact repeat is a conflict rather than a second place in line, but
    the same customer may queue for other windows or other assets, and
    may rejoin after leaving, expiring or being promoted.

    An asset in maintenance or lost today may be back before the
    window starts, so those statuses queue normally and promotion is
    the moment availability is judged. A retired asset is final,
    though: it can never be offered, so queueing for one is refused
    instead of leaving the customer waiting for an impossible offer.
    Joining for a window that has already passed is accepted and then
    expired by the next sweep, matching how draft reservations treat
    past windows.
    """
    checked_actor = require_actor(actor)
    checked_customer = require_code(customer_code, field="customer_code")
    checked_asset = require_code(asset_code, field="asset_code")
    starts_text = format_instant(_require_instant(starts_at, "starts_at"))
    ends_text = format_instant(_require_instant(ends_at, "ends_at"))
    require_window(starts_at, ends_at, field="waitlist window")
    if ends_text <= starts_text:
        # Stored instants have second precision; a sub-second window
        # would collapse to zero length and trip the schema check.
        raise ValidationError(
            "waitlist window must span at least one whole second",
            code="bad_window",
        )
    checked_note = _checked_optional_text(note, field="note")

    with store.transaction() as conn:
        customer = _customer_row(store, checked_customer)
        if customer["blocked"]:
            raise StateError(
                f"customer {checked_customer!r} is blocked and cannot join a waitlist",
                code="customer_blocked",
            )
        asset = _asset_row(store, checked_asset)
        if asset["status"] == "retired":
            raise StateError(
                f"asset {checked_asset!r} is retired and cannot be waited for",
                code="asset_unavailable",
            )
        duplicate = store.fetch_one(
            "SELECT id FROM waitlist_entries WHERE customer_id = ? AND asset_id = ? "
            "AND starts_at = ? AND ends_at = ? AND status = 'waiting'",
            (customer["id"], asset["id"], starts_text, ends_text),
        )
        if duplicate is not None:
            raise ConflictError(
                f"customer {checked_customer!r} is already waiting for asset "
                f"{checked_asset!r} from {starts_text} to {ends_text} "
                f"(entry {duplicate['id']})",
                code="duplicate_waitlist",
            )
        cursor = conn.execute(
            "INSERT INTO waitlist_entries(customer_id, asset_id, starts_at, ends_at, "
            "status, note, created_at) VALUES (?, ?, ?, ?, 'waiting', ?, ?)",
            (
                customer["id"],
                asset["id"],
                starts_text,
                ends_text,
                checked_note,
                format_instant(utc_now()),
            ),
        )
        entry_id = int(cursor.lastrowid or 0)
        store.audit(
            checked_actor,
            "waitlist.joined",
            "waitlist_entry",
            entry_id,
            f"customer {checked_customer}, asset {checked_asset}, {starts_text} to {ends_text}",
        )
        return _entry_dict(store, entry_id)


def leave_waitlist(store: Store, actor: str, entry_id: int) -> dict[str, Any]:
    """Remove a waiting entry from the queue.

    Only a waiting entry can leave. A promoted entry has already become
    a draft reservation, so cancelling that draft is the way out; a
    cancelled or expired entry is already finished.
    """
    checked_actor = require_actor(actor)
    # Hand-checked so an absurd digit count is refused without ever
    # rendering the value (int-to-text limits crash error formatting).
    if (
        isinstance(entry_id, bool)
        or not isinstance(entry_id, int)
        or not (1 <= entry_id <= 2**63 - 1)
    ):
        raise ValidationError("entry_id must be a positive whole number", code="bad_int")
    checked_id = entry_id
    with store.transaction() as conn:
        row = store.fetch_one("SELECT id, status FROM waitlist_entries WHERE id = ?", (checked_id,))
        if row is None:
            raise NotFoundError(f"waitlist entry {checked_id} does not exist")
        if row["status"] != "waiting":
            raise StateError(
                f"waitlist entry {checked_id} is {row['status']}; only a waiting entry can leave",
                code="bad_transition",
            )
        conn.execute(
            "UPDATE waitlist_entries SET status = 'cancelled' WHERE id = ?",
            (checked_id,),
        )
        store.audit(
            checked_actor,
            "waitlist.cancelled",
            "waitlist_entry",
            checked_id,
            "left the queue while waiting",
        )
        return _entry_dict(store, checked_id)


def list_waitlist(
    store: Store,
    asset_code: str | None = None,
    status: str | None = None,
) -> list[dict[str, Any]]:
    """Waitlist entries in join order, optionally filtered.

    FIFO order is creation time with the entry id breaking ties, so
    entries joined within the same second still list in the order they
    were inserted. Filtering by an unknown asset code matches nothing
    and returns an empty list, as with reservation listing; an unknown
    status is a validation error because it can never match anything.
    """
    checked_asset = require_code(asset_code, field="asset_code") if asset_code is not None else None
    checked_status = (
        _checked_choice(status, WAITLIST_STATUSES, field="status") if status is not None else None
    )
    return store.fetch_all(
        _ENTRY_SELECT + "WHERE (? IS NULL OR a.code = ?) AND (? IS NULL OR w.status = ?) "
        "ORDER BY w.created_at, w.id",
        (checked_asset, checked_asset, checked_status, checked_status),
    )


def promote_waitlist(store: Store, actor: str, now: datetime | None = None) -> list[dict[str, Any]]:
    """Run one promotion sweep over every waiting entry, in join order.

    The whole sweep is a single transaction: either every promotion and
    expiry it decides on is written, with its draft reservation,
    notification and audit row, or none of them is.

    Each waiting entry, oldest first, meets exactly one fate:

    - Its window has already ended (``ends_at`` at or before ``now``),
      or its asset has been retired since joining and can never be
      offered: it expires and the customer is notified which happened.
    - Its window starts at or after ``now`` and the asset is free for
      the whole window: it promotes to a draft reservation and the
      customer is notified. The returned entry dicts carry the new
      ``reservation_id``; that link lives in the notification, the
      reservation note and the audit detail rather than on the entry.
    - Anything else stays waiting: the asset is still blocked, the
      window has started but not yet ended (offering a partly past
      window at the full-window quote would misprice it), or the
      customer has been blocked since joining and could not confirm.

    A waiting entry never holds up the entries behind it: see the
    fairness rule in the module docstring. Returns the promoted
    entries in the order they were promoted; expiries are visible
    through :func:`list_waitlist` and the customers' notifications.
    """
    checked_actor = require_actor(actor)
    moment = utc_now() if now is None else _require_instant(now, "now")
    now_text = format_instant(moment)
    promoted: list[dict[str, Any]] = []
    with store.transaction() as conn:
        waiting = store.fetch_all(
            "SELECT w.id, w.customer_id, w.asset_id, w.starts_at, w.ends_at, "
            "w.note, c.code AS customer_code, c.blocked AS customer_blocked, "
            "a.code AS asset_code, a.status AS asset_status "
            "FROM waitlist_entries AS w "
            "JOIN customers AS c ON c.id = w.customer_id "
            "JOIN assets AS a ON a.id = w.asset_id "
            "WHERE w.status = 'waiting' ORDER BY w.created_at, w.id"
        )
        for entry in waiting:
            if str(entry["ends_at"]) <= now_text:
                _expire_entry(store, conn, checked_actor, entry)
            elif entry["asset_status"] == "retired":
                _expire_entry(store, conn, checked_actor, entry, retired=True)
            elif str(entry["starts_at"]) < now_text or entry["customer_blocked"]:
                continue
            elif _asset_free(
                store,
                int(entry["asset_id"]),
                str(entry["starts_at"]),
                str(entry["ends_at"]),
            ):
                promoted.append(_promote_entry(store, conn, checked_actor, entry))
    return promoted
