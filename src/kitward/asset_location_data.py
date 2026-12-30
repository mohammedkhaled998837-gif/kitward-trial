"""Data loading for asset location history.

Split from kitward.asset_location_history at the loading seam: the
asset row plus its rentals, transfers and completed deliveries, in
the order the timeline fold consumes them.
"""

from __future__ import annotations

from typing import Any

from kitward import markers
from kitward.store import Store

_ASSET_COLUMNS = (
    "a.id AS id, a.code AS code, a.name AS name, a.status AS status, "
    "a.created_at AS created_at, d.code AS depot_code"
)


def _load(store: Store, asset_code: str) -> dict[str, Any]:
    """The asset plus its rentals, transfers and completed deliveries."""
    asset = markers.asset_row(store, asset_code, columns=_ASSET_COLUMNS)
    asset_id = int(asset["id"])
    rentals = store.fetch_all(
        "SELECT rt.id AS id, rt.checked_out_at AS checked_out_at, "
        "rt.due_at AS due_at, rt.returned_at AS returned_at, "
        "rt.status AS status, cu.code AS customer_code "
        "FROM reservation_lines rl "
        "JOIN rentals rt ON rt.reservation_id = rl.reservation_id "
        "JOIN reservations r ON r.id = rt.reservation_id "
        "JOIN customers cu ON cu.id = r.customer_id "
        "WHERE rl.asset_id = ? ORDER BY rt.checked_out_at, rt.id",
        (asset_id,),
    )
    transfers = store.fetch_all(
        "SELECT t.id AS id, t.starts_at AS starts_at, t.ends_at AS ends_at, "
        "t.status AS status, fd.code AS from_depot_code, "
        "td.code AS to_depot_code FROM transfers t "
        "JOIN depots fd ON fd.id = t.from_depot_id "
        "JOIN depots td ON td.id = t.to_depot_id "
        "WHERE t.asset_id = ? ORDER BY t.starts_at, t.id",
        (asset_id,),
    )
    deliveries = store.fetch_all(
        "SELECT d.id AS id, d.rental_id AS rental_id, d.kind AS kind, "
        "d.address AS address, d.scheduled_at AS scheduled_at, "
        "d.completed_at AS completed_at FROM deliveries d "
        "JOIN reservation_lines rl ON rl.reservation_id = "
        "(SELECT reservation_id FROM rentals WHERE id = d.rental_id) "
        "WHERE rl.asset_id = ? AND d.status = 'done' "
        "ORDER BY COALESCE(d.completed_at, d.scheduled_at), d.id",
        (asset_id,),
    )
    return {
        "asset": asset,
        "rentals": rentals,
        "transfers": transfers,
        "deliveries": deliveries,
    }
