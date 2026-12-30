"""Support helpers for maintenance orders.

Input checks, the order row lookup, the asset-presence guard and the
release of an asset once no in-progress order holds it.
"""

from __future__ import annotations

from typing import Any

from kitward.errors import StateError, ValidationError
from kitward.markers import checked_cents
from kitward.store import Store, row_or_refuse
from kitward.validation import checked_id as _checked_id


def checked_id(order_id: int) -> int:
    return _checked_id(order_id, field="order_id")


def checked_cost(cost_cents: int) -> int:
    if isinstance(cost_cents, int) and not isinstance(cost_cents, bool) and cost_cents < 0:
        raise ValidationError("cost_cents must not be negative", code="bad_money")
    return checked_cents(cost_cents, field="cost_cents")


def maintenance_row(store: Store, order_id: int) -> dict[str, Any]:
    return row_or_refuse(
        store,
        (
            "SELECT m.*, a.code AS asset_code FROM maintenance_orders m "
            "JOIN assets a ON a.id = m.asset_id WHERE m.id = ?"
        ),
        (order_id,),
        f"no maintenance order with id {order_id}",
        error_code="maintenance_not_found",
    )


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
