"""Availability assessment for reservation quotes.

For each selected asset this finds the first blocker confirmation would
hit, in confirmation's priority order -- asset status, then an
overlapping confirmed or fulfilled booking, then scheduled or
in-progress maintenance, then a planned or in-transit transfer. Windows
are half-open, so a booking that ends exactly when the quoted window
starts does not block it, and draft reservations never block: a draft is
only someone else's quote.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from kitward import selection
from kitward.store import Store


def blocking_by_asset(
    store: Store,
    selected: list[dict[str, Any]],
    starts_text: str,
    ends_text: str,
) -> dict[int, dict[str, Any]]:
    """The first confirmation blocker per asset, keyed by asset id.

    Priority matches confirmation's clash checks: status, booking,
    maintenance, transfer. Three queries cover every selected asset, so
    quoting a large kit costs the same round trips as quoting one asset.
    Stored instants are canonical UTC text, so the strict inequalities
    give half-open overlap.
    """
    blocking: dict[int, dict[str, Any]] = {}
    for asset in selected:
        if asset["status"] in selection.UNBOOKABLE_ASSET_STATUSES:
            blocking[int(asset["id"])] = {
                "kind": "status",
                "id": None,
                "status": asset["status"],
                "starts_at": None,
                "ends_at": None,
                "reason": f"asset {asset['code']!r} is {asset['status']}",
            }
    # The selected ids travel as one bound JSON array, expanded by
    # json_each, so the SQL text never depends on how many assets were
    # selected and every value stays a bound parameter.
    asset_ids = json.dumps([int(asset["id"]) for asset in selected])
    code_by_id = {int(asset["id"]): str(asset["code"]) for asset in selected}

    def record(
        rows: list[dict[str, Any]],
        kind: str,
        reason: Callable[[dict[str, Any], str], str],
    ) -> None:
        for row in rows:
            asset_id = int(row["asset_id"])
            if asset_id not in blocking:
                blocking[asset_id] = {
                    "kind": kind,
                    "id": row["id"],
                    "status": row["status"],
                    "starts_at": row["starts_at"],
                    "ends_at": row["ends_at"],
                    "reason": reason(row, code_by_id[asset_id]),
                }

    record(
        store.fetch_all(
            "SELECT rl.asset_id AS asset_id, r.id AS id, r.status AS status, "
            "r.starts_at AS starts_at, r.ends_at AS ends_at "
            "FROM reservation_lines AS rl "
            "JOIN reservations AS r ON r.id = rl.reservation_id "
            "WHERE rl.asset_id IN (SELECT value FROM json_each(?)) "
            "AND r.status IN (?, ?) AND r.starts_at < ? AND ? < r.ends_at "
            "ORDER BY rl.asset_id, r.starts_at, r.id",
            (asset_ids, *selection.BLOCKING_RESERVATION_STATUSES, ends_text, starts_text),
        ),
        "booking",
        lambda row, code: (
            f"reservation {row['id']} ({row['status']}) already holds "
            f"asset {code!r} for an overlapping window"
        ),
    )
    record(
        store.fetch_all(
            "SELECT asset_id, id, status, starts_at, ends_at FROM maintenance_orders "
            "WHERE asset_id IN (SELECT value FROM json_each(?)) "
            "AND status IN (?, ?) AND starts_at < ? AND ? < ends_at "
            "ORDER BY asset_id, starts_at, id",
            (asset_ids, *selection.BLOCKING_MAINTENANCE_STATUSES, ends_text, starts_text),
        ),
        "maintenance",
        lambda row, code: (
            f"maintenance order {row['id']} ({row['status']}) covers part of "
            f"the window for asset {code!r}"
        ),
    )
    record(
        store.fetch_all(
            "SELECT asset_id, id, status, starts_at, ends_at FROM transfers "
            "WHERE asset_id IN (SELECT value FROM json_each(?)) "
            "AND status IN (?, ?) AND starts_at < ? AND ? < ends_at "
            "ORDER BY asset_id, starts_at, id",
            (asset_ids, *selection.BLOCKING_TRANSFER_STATUSES, ends_text, starts_text),
        ),
        "transfer",
        lambda row, code: (
            f"transfer {row['id']} ({row['status']}) moves asset {code!r} during the window"
        ),
    )
    return blocking
