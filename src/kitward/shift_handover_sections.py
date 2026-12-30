"""Section loaders for the shift handover snapshot.

Each loader reads one live section — rentals still out, maintenance
in progress, pending deliveries, unread notifications, open claims —
in report order, shaped exactly as the handover report carries it.
Classification against ``as_of`` (overdue, due today) stays with the
report; only the delivery overdue flag is judged here, against the
``as_of`` text the report passes in.
"""

from __future__ import annotations

from typing import Any

from kitward.store import Store

OPEN_CLAIM_STATUSES = ("open", "assessed", "approved")
PENDING_DELIVERY_STATUSES = ("scheduled", "en_route")


def rental_items(store: Store) -> list[dict[str, Any]]:
    rows = store.fetch_all(
        """
        SELECT rt.id AS id,
               rt.reservation_id AS reservation_id,
               cu.code AS customer_code,
               cu.name AS customer_name,
               rt.checked_out_at AS checked_out_at,
               rt.due_at AS due_at,
               rt.deposit_held_cents AS deposit_held_cents,
               a.code AS asset_code
        FROM rentals rt
        JOIN reservations r ON r.id = rt.reservation_id
        JOIN customers cu ON cu.id = r.customer_id
        LEFT JOIN reservation_lines rl ON rl.reservation_id = r.id
        LEFT JOIN assets a ON a.id = rl.asset_id
        WHERE rt.status = 'out'
        ORDER BY rt.due_at, rt.id, a.code
        """
    )
    items: list[dict[str, Any]] = []
    for row in rows:
        if items and items[-1]["id"] == row["id"]:
            if row["asset_code"] is not None:
                items[-1]["asset_codes"].append(row["asset_code"])
            continue
        items.append(
            {
                "id": int(row["id"]),
                "reservation_id": int(row["reservation_id"]),
                "customer_code": row["customer_code"],
                "customer_name": row["customer_name"],
                "checked_out_at": row["checked_out_at"],
                "due_at": row["due_at"],
                "asset_codes": [row["asset_code"]] if row["asset_code"] is not None else [],
                "deposit_held_cents": int(row["deposit_held_cents"]),
            }
        )
    return items


def maintenance_items(store: Store) -> list[dict[str, Any]]:
    rows = store.fetch_all(
        """
        SELECT mo.id AS id,
               a.code AS asset_code,
               a.name AS asset_name,
               d.code AS depot_code,
               mo.kind AS kind,
               mo.starts_at AS starts_at,
               mo.ends_at AS ends_at,
               mo.cost_cents AS cost_cents,
               mo.note AS note
        FROM maintenance_orders mo
        JOIN assets a ON a.id = mo.asset_id
        JOIN depots d ON d.id = a.depot_id
        WHERE mo.status = 'in_progress'
        ORDER BY mo.ends_at, mo.id
        """
    )
    return [
        {
            "id": int(row["id"]),
            "asset_code": row["asset_code"],
            "asset_name": row["asset_name"],
            "depot_code": row["depot_code"],
            "kind": row["kind"],
            "starts_at": row["starts_at"],
            "ends_at": row["ends_at"],
            "cost_cents": int(row["cost_cents"]),
            "note": row["note"],
        }
        for row in rows
    ]


def delivery_items(store: Store, as_of_text: str) -> list[dict[str, Any]]:
    rows = store.fetch_all(
        """
        SELECT dv.id AS id,
               dv.rental_id AS rental_id,
               dv.kind AS kind,
               dv.address AS address,
               dv.scheduled_at AS scheduled_at,
               dv.status AS status,
               dv.fee_cents AS fee_cents,
               cu.code AS customer_code
        FROM deliveries dv
        JOIN rentals rt ON rt.id = dv.rental_id
        JOIN reservations r ON r.id = rt.reservation_id
        JOIN customers cu ON cu.id = r.customer_id
        WHERE dv.status IN (?, ?)
        ORDER BY dv.scheduled_at, dv.id
        """,
        PENDING_DELIVERY_STATUSES,
    )
    return [
        {
            "id": int(row["id"]),
            "rental_id": int(row["rental_id"]),
            "kind": row["kind"],
            "address": row["address"],
            "scheduled_at": row["scheduled_at"],
            "status": row["status"],
            "fee_cents": int(row["fee_cents"]),
            "customer_code": row["customer_code"],
            # Strictly before as_of: a delivery scheduled for exactly
            # now is due, not yet late.
            "overdue": row["scheduled_at"] < as_of_text,
        }
        for row in rows
    ]


def notification_items(store: Store) -> list[dict[str, Any]]:
    rows = store.fetch_all(
        """
        SELECT n.id AS id,
               cu.code AS customer_code,
               n.kind AS kind,
               n.message AS message,
               n.created_at AS created_at
        FROM notifications n
        JOIN customers cu ON cu.id = n.customer_id
        WHERE n.read_at IS NULL
        ORDER BY n.created_at, n.id
        """
    )
    return [
        {
            "id": int(row["id"]),
            "customer_code": row["customer_code"],
            "kind": row["kind"],
            "message": row["message"],
            "created_at": row["created_at"],
        }
        for row in rows
    ]


def claim_items(store: Store) -> list[dict[str, Any]]:
    rows = store.fetch_all(
        """
        SELECT cl.id AS id,
               cl.rental_id AS rental_id,
               a.code AS asset_code,
               cl.status AS status,
               cl.claimed_cents AS claimed_cents,
               cl.assessed_cents AS assessed_cents,
               cl.insurer AS insurer,
               cl.created_at AS created_at
        FROM claims cl
        JOIN assets a ON a.id = cl.asset_id
        WHERE cl.status IN (?, ?, ?)
        ORDER BY cl.created_at, cl.id
        """,
        OPEN_CLAIM_STATUSES,
    )
    return [
        {
            "id": int(row["id"]),
            "rental_id": int(row["rental_id"]),
            "asset_code": row["asset_code"],
            "status": row["status"],
            "claimed_cents": int(row["claimed_cents"]),
            "assessed_cents": (
                int(row["assessed_cents"]) if row["assessed_cents"] is not None else None
            ),
            "insurer": row["insurer"],
            "created_at": row["created_at"],
        }
        for row in rows
    ]
