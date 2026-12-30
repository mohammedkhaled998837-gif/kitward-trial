"""Window blockers for kit bundle pricing previews.

Completeness is judged over the whole hire window, not one instant:
this module finds, per component asset, the first thing holding it
during the window in the priority order rental still out, overlapping
confirmed/fulfilled booking, scheduled/in-progress maintenance order,
planned/in-transit transfer. Overlap is half-open, so a booking
ending exactly when the window starts does not block it, and drafts
hold nothing. An overdue rental holds its assets past its due
instant, so no return is assumed for a rental still out. The preview
assembly itself lives in :mod:`kitward.kit_pricing`; register status
is judged there, ahead of every blocker found here. Nothing here
writes.
"""

from __future__ import annotations

import json
from typing import Any

from kitward import selection
from kitward.kit_availability import first_blocker_record
from kitward.store import Store


def blockers(
    store: Store, asset_ids: list[int], starts_text: str, ends_text: str
) -> dict[int, dict[str, Any]]:
    """First window blocker per asset, in priority order, set-based."""
    if not asset_ids:
        return {}
    ids = json.dumps(asset_ids)
    blocking: dict[int, dict[str, Any]] = {}

    def record(rows: list[dict[str, Any]], kind: str) -> None:
        first_blocker_record(blocking, rows, kind)

    record(
        store.fetch_all(
            "SELECT rl.asset_id AS asset_id, r.id AS id, r.status AS status, "
            "r.checked_out_at AS starts_at, r.due_at AS ends_at "
            "FROM rentals AS r "
            "JOIN reservation_lines AS rl ON rl.reservation_id = r.reservation_id "
            "WHERE rl.asset_id IN (SELECT value FROM json_each(?)) "
            "AND r.status = 'out' AND r.checked_out_at < ? "
            "ORDER BY rl.asset_id, r.checked_out_at, r.id",
            (ids, ends_text),
        ),
        "rental_out",
    )
    record(
        store.fetch_all(
            "SELECT rl.asset_id AS asset_id, r.id AS id, r.status AS status, "
            "r.starts_at AS starts_at, r.ends_at AS ends_at "
            "FROM reservation_lines AS rl "
            "JOIN reservations AS r ON r.id = rl.reservation_id "
            "WHERE rl.asset_id IN (SELECT value FROM json_each(?)) "
            "AND r.status IN (?, ?) AND r.starts_at < ? AND ? < r.ends_at "
            "ORDER BY rl.asset_id, r.starts_at, r.id",
            (ids, *selection.BLOCKING_RESERVATION_STATUSES, ends_text, starts_text),
        ),
        "booking",
    )
    record(
        store.fetch_all(
            "SELECT asset_id, id, status, starts_at, ends_at FROM maintenance_orders "
            "WHERE asset_id IN (SELECT value FROM json_each(?)) "
            "AND status IN (?, ?) AND starts_at < ? AND ? < ends_at "
            "ORDER BY asset_id, starts_at, id",
            (ids, *selection.BLOCKING_MAINTENANCE_STATUSES, ends_text, starts_text),
        ),
        "maintenance",
    )
    record(
        store.fetch_all(
            "SELECT asset_id, id, status, starts_at, ends_at FROM transfers "
            "WHERE asset_id IN (SELECT value FROM json_each(?)) "
            "AND status IN (?, ?) AND starts_at < ? AND ? < ends_at "
            "ORDER BY asset_id, starts_at, id",
            (ids, *selection.BLOCKING_TRANSFER_STATUSES, ends_text, starts_text),
        ),
        "transfer",
    )
    return blocking
