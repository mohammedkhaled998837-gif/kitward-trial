"""Support helpers for maintenance orders.

Input checks, the order row lookup, the asset-presence guard and the
release of an asset once no in-progress order holds it.
"""

from __future__ import annotations

from typing import Any

from kitward.errors import NotFoundError, StateError, ValidationError
from kitward.markers import checked_cents
from kitward.store import Store


def checked_id(order_id: int) -> int:
    if isinstance(order_id, bool) or not isinstance(order_id, int):
        raise ValidationError("order_id must be a whole number", code="bad_int")
    if not 1 <= order_id <= 2**63 - 1:
        raise ValidationError("order_id is out of range", code="bad_int")
    return order_id


def checked_cost(cost_cents: int) -> int:
    if isinstance(cost_cents, int) and not isinstance(cost_cents, bool) and cost_cents < 0:
        raise ValidationError("cost_cents must not be negative", code="bad_money")
    return checked_cents(cost_cents, field="cost_cents")


def maintenance_row(store: Store, order_id: int) -> dict[str, Any]:
    row = store.fetch_one(
        "SELECT m.*, a.code AS asset_code FROM maintenance_orders m "
        "JOIN assets a ON a.id = m.asset_id WHERE m.id = ?",
        (order_id,),
    )
    if row is None:
        raise NotFoundError(
            f"no maintenance order with id {order_id}", code="maintenance_not_found"
        )
    return row


def require_asset_present(store: Store, asset_id: int, asset_code: str) -> None:
    """Refuse workshop work on an asset that is not physically here.

    Scheduling a future window while the asset is out is fine; starting
    or completing the work is not, because the asset is with a customer
    or on the road between depots.
    """
    out = store.fetch_one(
        "SELECT rt.id AS id FROM rentals rt "
        "JOIN reservation_lines rl ON rl.reservation_id = rt.reservation_id "
        "WHERE rl.asset_id = ? AND rt.status = 'out' ORDER BY rt.id LIMIT 1",
        (asset_id,),
    )
    if out is not None:
        raise StateError(
            f"asset {asset_code} is out on rental {out['id']} "
            "and cannot go into maintenance until it is returned",
            code="asset_out_on_rental",
        )
    transfer = store.fetch_one(
        "SELECT id FROM transfers WHERE asset_id = ? AND status = 'in_transit' ORDER BY id LIMIT 1",
        (asset_id,),
    )
    if transfer is not None:
        raise StateError(
            f"asset {asset_code} is in transit on transfer {transfer['id']} "
            "and cannot go into maintenance until it is received",
            code="asset_in_transit",
        )


def release_asset_if_idle(store: Store, asset_id: int) -> None:
    """Return an asset to ``available`` once no in-progress order holds it."""
    asset = store.fetch_one("SELECT status FROM assets WHERE id = ?", (asset_id,))
    if asset is None or asset["status"] != "maintenance":
        return
    holding = store.fetch_one(
        "SELECT id FROM maintenance_orders WHERE asset_id = ? AND status = 'in_progress' LIMIT 1",
        (asset_id,),
    )
    if holding is None:
        store.connection.execute("UPDATE assets SET status = 'available' WHERE id = ?", (asset_id,))
