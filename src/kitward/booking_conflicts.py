"""Confirmation conflict checks for reservations.

Every clash is re-checked inside the write transaction at confirm time:
another confirmed or fulfilled reservation for the same asset, a
scheduled or in-progress maintenance order, a planned or in-transit
transfer, or an asset that has since gone into maintenance, retirement
or loss. All windows are half-open, ``[starts_at, ends_at)``, so
back-to-back bookings that only touch never conflict.
"""

from __future__ import annotations

from typing import Any

from kitward.errors import ConflictError
from kitward.selection import (
    BLOCKING_MAINTENANCE_STATUSES,
    BLOCKING_RESERVATION_STATUSES,
    BLOCKING_TRANSFER_STATUSES,
    UNBOOKABLE_ASSET_STATUSES,
)
from kitward.store import Store, utc_now
from kitward.timeparse import format_instant
from kitward.turnaround import open_queue_row


def _conflict(asset_code: str, reason: str) -> ConflictError:
    return ConflictError(
        f"asset {asset_code!r} cannot be booked: {reason}",
        code="booking_conflict",
    )


def _check_asset_free(
    store: Store,
    reservation_id: int,
    asset: dict[str, Any],
    starts_text: str,
    ends_text: str,
) -> str | None:
    """Raise ConflictError naming the asset if anything blocks the window.

    Stored instants are canonical UTC text, so lexicographic comparison
    is chronological comparison. Overlap is half-open: an existing window
    blocks only when it starts before ours ends and ends after ours
    starts, which lets touching windows share an asset.

    Turnaround blocks only a window starting now or in the past: the
    asset cannot go out today until marked ready, but a future booking
    is a promise cleaning can meet, so it is allowed and the caller
    gets a note naming the queue entry. Checkout itself stays blocked
    until ready, whatever the booking said.
    """
    code = str(asset["code"])
    if asset["status"] in UNBOOKABLE_ASSET_STATUSES:
        raise _conflict(code, f"it is {asset['status']}")

    note = None
    queued = open_queue_row(store, int(asset["id"]))
    if queued is not None:
        if starts_text <= format_instant(utc_now()):
            raise _conflict(
                code,
                f"it is in turnaround since {queued['queued_at']} and not ready for rent",
            )
        note = f"{code} still in turnaround since {queued['queued_at']}"

    clash = store.fetch_one(
        "SELECT r.id, r.status FROM reservation_lines AS rl "
        "JOIN reservations AS r ON r.id = rl.reservation_id "
        "WHERE rl.asset_id = ? AND r.id <> ? "
        "AND r.status IN (?, ?) AND r.starts_at < ? AND ? < r.ends_at "
        # A line brought back by a partial return is on the shelf from
        # its return instant, even inside the original window, so a
        # booking starting at or after that instant does not clash.
        "AND NOT EXISTS (SELECT 1 FROM rentals AS rt "
        "JOIN rental_line_returns AS lr ON lr.rental_id = rt.id "
        "WHERE rt.reservation_id = r.id AND lr.asset_id = rl.asset_id "
        "AND lr.returned_at <= ?) "
        "ORDER BY r.starts_at, r.id LIMIT 1",
        (
            asset["id"],
            reservation_id,
            *BLOCKING_RESERVATION_STATUSES,
            ends_text,
            starts_text,
            starts_text,
        ),
    )
    if clash is not None:
        raise _conflict(
            code,
            f"reservation {clash['id']} ({clash['status']}) already holds it "
            "for an overlapping window",
        )

    maintenance = store.fetch_one(
        "SELECT id, status FROM maintenance_orders "
        "WHERE asset_id = ? AND status IN (?, ?) "
        "AND starts_at < ? AND ? < ends_at ORDER BY starts_at, id LIMIT 1",
        (asset["id"], *BLOCKING_MAINTENANCE_STATUSES, ends_text, starts_text),
    )
    if maintenance is not None:
        raise _conflict(
            code,
            f"maintenance order {maintenance['id']} ({maintenance['status']}) "
            "covers part of the window",
        )

    transfer = store.fetch_one(
        "SELECT id, status FROM transfers "
        "WHERE asset_id = ? AND status IN (?, ?) "
        "AND starts_at < ? AND ? < ends_at ORDER BY starts_at, id LIMIT 1",
        (asset["id"], *BLOCKING_TRANSFER_STATUSES, ends_text, starts_text),
    )
    if transfer is not None:
        raise _conflict(
            code,
            f"transfer {transfer['id']} ({transfer['status']}) moves it during the window",
        )

    return note
