"""Shared window-blocking rules for maintenance, inspections and transfers.

An asset cannot be in two places at once. A new maintenance window or
transfer window is refused when it overlaps, half-open, a confirmed or
fulfilled booking for the asset, another live maintenance order, or another
live transfer. Windows that only touch at an endpoint do not clash, so an
asset can come off hire at 09:00 and go on the lift at 09:00.

This module also holds the small lookups those operations share, so the
blocking rule and its error codes live in exactly one place.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.asset_report_support import asset_row
from kitward.errors import ConflictError, NotFoundError, StateError, ValidationError
from kitward.store import Store
from kitward.timeparse import format_instant, require_window
from kitward.validation import require_code

# Statuses that hold the asset for a window and therefore block new windows.
BLOCKING_BOOKINGS = ("confirmed", "fulfilled")
BLOCKING_MAINTENANCE = ("scheduled", "in_progress")
BLOCKING_TRANSFERS = ("planned", "in_transit")


def asset_by_code(store: Store, asset_code: str) -> dict[str, Any]:
    return asset_row(store, asset_code, "SELECT * FROM assets WHERE code = ?")


def depot_by_code(store: Store, depot_code: str, *, field: str) -> dict[str, Any]:
    code = require_code(depot_code, field=field)
    depot = store.fetch_one("SELECT * FROM depots WHERE code = ?", (code,))
    if depot is None:
        raise NotFoundError(f"no depot with code {code!r}", code="depot_not_found")
    return depot


def require_serviceable(asset: dict[str, Any], action: str) -> None:
    if asset["status"] in ("retired", "lost"):
        raise StateError(
            f"asset {asset['code']} is {asset['status']} and cannot {action}",
            code=f"asset_{asset['status']}",
        )


def window_text(starts_at: datetime, ends_at: datetime) -> tuple[str, str]:
    for field, moment in (("starts_at", starts_at), ("ends_at", ends_at)):
        if not isinstance(moment, datetime) or moment.tzinfo is None:
            raise ValidationError(f"{field} must be a timezone-aware datetime", code="bad_time")
    require_window(starts_at, ends_at)
    return format_instant(starts_at), format_instant(ends_at)


def check_window_free(
    store: Store,
    asset: dict[str, Any],
    start_text: str,
    end_text: str,
    *,
    error_code: str,
    what: str,
) -> None:
    """Refuse a window that overlaps a booking, maintenance order or transfer.

    Stored instants are canonical UTC text, so text comparison is chronological
    comparison; the strict inequalities give half-open semantics.
    """
    booking = store.fetch_one(
        "SELECT r.id AS id, r.starts_at AS starts_at, r.ends_at AS ends_at, "
        "r.status AS status FROM reservations r "
        "JOIN reservation_lines rl ON rl.reservation_id = r.id "
        "WHERE rl.asset_id = ? AND r.status IN (?, ?) "
        "AND r.starts_at < ? AND ? < r.ends_at ORDER BY r.starts_at, r.id LIMIT 1",
        (asset["id"], *BLOCKING_BOOKINGS, end_text, start_text),
    )
    if booking is not None:
        raise ConflictError(
            f"{what} for asset {asset['code']} overlaps {booking['status']} booking "
            f"{booking['id']} ({booking['starts_at']} to {booking['ends_at']})",
            code=error_code,
        )
    order = store.fetch_one(
        "SELECT id, starts_at, ends_at, status FROM maintenance_orders "
        "WHERE asset_id = ? AND status IN (?, ?) "
        "AND starts_at < ? AND ? < ends_at ORDER BY starts_at, id LIMIT 1",
        (asset["id"], *BLOCKING_MAINTENANCE, end_text, start_text),
    )
    if order is not None:
        raise ConflictError(
            f"{what} for asset {asset['code']} overlaps {order['status']} maintenance "
            f"order {order['id']} ({order['starts_at']} to {order['ends_at']})",
            code=error_code,
        )
    transfer = store.fetch_one(
        "SELECT id, starts_at, ends_at, status FROM transfers "
        "WHERE asset_id = ? AND status IN (?, ?) "
        "AND starts_at < ? AND ? < ends_at ORDER BY starts_at, id LIMIT 1",
        (asset["id"], *BLOCKING_TRANSFERS, end_text, start_text),
    )
    if transfer is not None:
        raise ConflictError(
            f"{what} for asset {asset['code']} overlaps {transfer['status']} transfer "
            f"{transfer['id']} ({transfer['starts_at']} to {transfer['ends_at']})",
            code=error_code,
        )
