"""Physical-fleet availability guards for rental checkout.

Confirmation reserved the window, but the fleet may have moved since:
an asset can be retired, lost, sent to maintenance, still out on an
overdue rental, or still in transit between depots. Checkout re-checks
the actual assets at the counter before charging the quote, and an
early pickup must not take equipment an earlier booking, maintenance
order or transfer already holds before this reservation starts.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.errors import ConflictError, StateError
from kitward.selection import (
    BLOCKING_MAINTENANCE_STATUSES,
    BLOCKING_RESERVATION_STATUSES,
    BLOCKING_TRANSFER_STATUSES,
)
from kitward.store import Store
from kitward.timeparse import format_instant

__all__ = ["require_assets_available", "require_early_checkout_clear"]


def require_assets_available(store: Store, reservation_id: int) -> None:
    """Refuse checkout when any reserved asset is not physically free."""
    # Re-check the physical fleet at the counter: an asset may have
    # been retired, lost or sent to maintenance since confirmation,
    # still be out on an overdue rental, or still be in transit
    # between depots past its planned arrival.
    unavailable = store.fetch_one(
        "SELECT a.code AS asset_code, a.status AS status, EXISTS ("
        "SELECT 1 FROM transfers t WHERE t.asset_id = a.id "
        "AND t.status = 'in_transit') AS in_transit, EXISTS ("
        "SELECT 1 FROM turnaround_queue q WHERE q.asset_id = a.id "
        "AND q.ready_at IS NULL) AS in_turnaround "
        "FROM reservation_lines l "
        "JOIN assets a ON a.id = l.asset_id WHERE l.reservation_id = ? AND "
        "(a.status != 'available' OR EXISTS ("
        "SELECT 1 FROM turnaround_queue q WHERE q.asset_id = a.id "
        "AND q.ready_at IS NULL) OR EXISTS ("
        "SELECT 1 FROM rentals rt "
        "JOIN reservation_lines other ON other.reservation_id = rt.reservation_id "
        "WHERE rt.status = 'out' AND other.asset_id = a.id "
        # A line already brought back is on the shelf even while the
        # rest of its rental is still out.
        "AND NOT EXISTS (SELECT 1 FROM rental_line_returns lr "
        "WHERE lr.rental_id = rt.id AND lr.asset_id = a.id)) OR EXISTS ("
        "SELECT 1 FROM transfers t WHERE t.asset_id = a.id "
        "AND t.status = 'in_transit')) "
        "ORDER BY a.code LIMIT 1",
        (reservation_id,),
    )
    if unavailable is not None:
        if int(unavailable["in_turnaround"]) and unavailable["status"] == "available":
            raise StateError(
                f"asset {unavailable['asset_code']!r} is in turnaround "
                "(cleaning/inspection) and not ready for rent; mark it ready first",
                code="asset_in_turnaround",
            )
        if int(unavailable["in_transit"]) and unavailable["status"] == "available":
            raise StateError(
                f"asset {unavailable['asset_code']!r} is still in transit "
                "between depots and cannot be checked out",
                code="asset_in_transit",
            )
        raise StateError(
            f"asset {unavailable['asset_code']!r} is {unavailable['status']} "
            "or still out on another rental and cannot be checked out",
            code="asset_unavailable",
        )


def require_early_checkout_clear(
    store: Store,
    reservation_id: int,
    reservation: dict[str, Any],
    checked_out_at: datetime,
) -> None:
    """Refuse an early pickup that takes equipment already held.

    Early pickup is fine while the asset is free, but it must not take
    equipment an earlier booking, maintenance order or transfer already
    holds before this reservation starts.
    """
    clash = store.fetch_one(
        "SELECT a.code AS asset_code FROM reservation_lines l "
        "JOIN assets a ON a.id = l.asset_id WHERE l.reservation_id = ? AND ("
        "EXISTS (SELECT 1 FROM reservation_lines other "
        "JOIN reservations r ON r.id = other.reservation_id "
        "WHERE other.asset_id = a.id AND r.id <> ? AND r.status IN (?, ?) "
        "AND r.starts_at < ? AND ? < r.ends_at "
        # A fulfilled booking whose rental is already back on
        # the shelf holds nothing, however long its window was.
        "AND NOT EXISTS (SELECT 1 FROM rentals rt "
        "WHERE rt.reservation_id = r.id AND rt.status = 'returned' "
        "AND rt.returned_at <= ?)) "
        "OR EXISTS (SELECT 1 FROM maintenance_orders m "
        "WHERE m.asset_id = a.id AND m.status IN (?, ?) "
        "AND m.starts_at < ? AND ? < m.ends_at) "
        "OR EXISTS (SELECT 1 FROM transfers t "
        "WHERE t.asset_id = a.id AND t.status IN (?, ?) "
        "AND t.starts_at < ? AND ? < t.ends_at)) "
        "ORDER BY a.code LIMIT 1",
        (
            reservation_id,
            reservation_id,
            *BLOCKING_RESERVATION_STATUSES,
            str(reservation["ends_at"]),
            format_instant(checked_out_at),
            format_instant(checked_out_at),
            *BLOCKING_MAINTENANCE_STATUSES,
            str(reservation["ends_at"]),
            format_instant(checked_out_at),
            *BLOCKING_TRANSFER_STATUSES,
            str(reservation["ends_at"]),
            format_instant(checked_out_at),
        ),
    )
    if clash is not None:
        raise ConflictError(
            f"asset {clash['asset_code']!r} is already held before this "
            "reservation starts and cannot be checked out early",
            code="booking_conflict",
        )
