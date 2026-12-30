"""What holds an extension's assets during the extension window.

The extension window ``[due_at, new_due_at)`` must be free for every
asset on the rental, half-open like every other window: no overlapping
confirmed or fulfilled reservation (the rental's own reservation
excluded), no scheduled or in-progress maintenance, no planned or
in-transit transfer, and the asset must not have gone into maintenance,
retirement or loss since checkout. Quoting reports these clashes
without writing anything; extending refuses on the first one and
leaves due date, charges and audit untouched.
"""

from __future__ import annotations

from typing import Any

from kitward.selection import (
    BLOCKING_MAINTENANCE_STATUSES,
    BLOCKING_RESERVATION_STATUSES,
    BLOCKING_TRANSFER_STATUSES,
    UNBOOKABLE_ASSET_STATUSES,
)
from kitward.store import Store

__all__ = ["conflicts"]


def conflicts(
    store: Store,
    rental: dict[str, Any],
    lines: list[dict[str, Any]],
    due_text: str,
    new_due_text: str,
) -> list[dict[str, Any]]:
    """Everything holding a line asset during the extension window.

    One entry per clash, in asset-code order, each naming the asset and
    what holds it. Stored instants are canonical UTC text, so text
    comparison is chronological comparison and the strict inequalities
    give half-open semantics: a booking starting exactly at the new due
    instant, or maintenance ending exactly at the current one, is not
    a clash.
    """
    found: list[dict[str, Any]] = []
    for line in lines:
        asset_id = line["asset_id"]
        code = str(line["asset_code"])
        asset = store.fetch_one("SELECT status FROM assets WHERE id = ?", (asset_id,))
        assert asset is not None  # the line joins to a real asset
        if asset["status"] in UNBOOKABLE_ASSET_STATUSES:
            found.append(
                {
                    "asset_code": code,
                    "kind": "status",
                    "id": None,
                    "status": asset["status"],
                    "starts_at": None,
                    "ends_at": None,
                    "reason": f"asset {code!r} is {asset['status']}",
                }
            )
        bookings = store.fetch_all(
            "SELECT r.id AS id, r.status AS status, r.starts_at AS starts_at, "
            "r.ends_at AS ends_at FROM reservation_lines AS rl "
            "JOIN reservations AS r ON r.id = rl.reservation_id "
            "WHERE rl.asset_id = ? AND r.id <> ? AND r.status IN (?, ?) "
            "AND r.starts_at < ? AND ? < r.ends_at ORDER BY r.starts_at, r.id",
            (
                asset_id,
                rental["reservation_id"],
                *BLOCKING_RESERVATION_STATUSES,
                new_due_text,
                due_text,
            ),
        )
        for booking in bookings:
            found.append(
                {
                    "asset_code": code,
                    "kind": "booking",
                    "id": booking["id"],
                    "status": booking["status"],
                    "starts_at": booking["starts_at"],
                    "ends_at": booking["ends_at"],
                    "reason": (
                        f"reservation {booking['id']} ({booking['status']}) already "
                        f"holds asset {code!r} for an overlapping window"
                    ),
                }
            )
        orders = store.fetch_all(
            "SELECT id, status, starts_at, ends_at FROM maintenance_orders "
            "WHERE asset_id = ? AND status IN (?, ?) "
            "AND starts_at < ? AND ? < ends_at ORDER BY starts_at, id",
            (asset_id, *BLOCKING_MAINTENANCE_STATUSES, new_due_text, due_text),
        )
        for order in orders:
            found.append(
                {
                    "asset_code": code,
                    "kind": "maintenance",
                    "id": order["id"],
                    "status": order["status"],
                    "starts_at": order["starts_at"],
                    "ends_at": order["ends_at"],
                    "reason": (
                        f"maintenance order {order['id']} ({order['status']}) "
                        f"covers part of the extension window for asset {code!r}"
                    ),
                }
            )
        transfers = store.fetch_all(
            "SELECT id, status, starts_at, ends_at FROM transfers "
            "WHERE asset_id = ? AND status IN (?, ?) "
            "AND starts_at < ? AND ? < ends_at ORDER BY starts_at, id",
            (asset_id, *BLOCKING_TRANSFER_STATUSES, new_due_text, due_text),
        )
        for transfer in transfers:
            found.append(
                {
                    "asset_code": code,
                    "kind": "transfer",
                    "id": transfer["id"],
                    "status": transfer["status"],
                    "starts_at": transfer["starts_at"],
                    "ends_at": transfer["ends_at"],
                    "reason": (
                        f"transfer {transfer['id']} ({transfer['status']}) moves "
                        f"asset {code!r} during the extension window"
                    ),
                }
            )
        # Another rental still out with the same asset should be
        # impossible -- checkout refuses it -- but if the data says
        # otherwise, the asset is physically elsewhere and the
        # extension must not promise it.
        others = store.fetch_all(
            "SELECT rt.id AS id, rt.due_at AS due_at FROM rentals AS rt "
            "JOIN reservation_lines AS rl ON rl.reservation_id = rt.reservation_id "
            "WHERE rl.asset_id = ? AND rt.id <> ? AND rt.status = 'out' "
            "ORDER BY rt.id",
            (asset_id, rental["id"]),
        )
        for other in others:
            found.append(
                {
                    "asset_code": code,
                    "kind": "rental",
                    "id": other["id"],
                    "status": "out",
                    "starts_at": None,
                    "ends_at": other["due_at"],
                    "reason": (f"asset {code!r} is still out on rental {other['id']}"),
                }
            )
    return found
