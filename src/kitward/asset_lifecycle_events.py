"""Event collection for the asset lifecycle timeline.

Table rows (registration, reservations, rentals, maintenance,
inspections, transfers) and audit/marker rows (status moves, meter
updates, documents, insurance, rate changes, warranty claims, fuel,
disposal) are gathered here into uniform event mappings; ordering,
filtering and presentation stay with the timeline report.
"""

from __future__ import annotations

from typing import Any

from kitward import markers
from kitward.errors import ValidationError
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant

EVENT_KINDS = (
    "registered",
    "status_change",
    "meter_update",
    "reservation",
    "rental_checkout",
    "rental_return",
    "maintenance",
    "inspection",
    "transfer",
    "document",
    "insurance",
    "rate_change",
    "warranty_claim_opened",
    "warranty_claim_resolved",
    "fuel_purchase",
    "disposal_proposed",
    "disposal_approved",
    "disposal_rejected",
    "disposal_completed",
)

RANK = {kind: rank for rank, kind in enumerate(EVENT_KINDS)}

# Audit actions that are the only record of their event, mapped to the
# timeline kind they become. Marker actions are handled separately
# because their detail is structured JSON.
AUDIT_KINDS = {
    "asset.status": "status_change",
    "asset.meter": "meter_update",
}

# Marker action -> (timeline kind, detail field holding the business
# instant, or None to sit at the recorded instant).
MARKER_KINDS: dict[str, tuple[str, str | None]] = {
    "asset_document.registered": ("document", None),
    "insurance.policy_recorded": ("insurance", None),
    "asset.rate_change": ("rate_change", "changed_at"),
    "warranty_claim.opened": ("warranty_claim_opened", "opened_at"),
    "warranty_claim.resolved": ("warranty_claim_resolved", "resolved_at"),
    "fuel.purchase": ("fuel_purchase", "bought_at"),
    "asset_disposal.proposed": ("disposal_proposed", "proposed_at"),
    "asset_disposal.approved": ("disposal_approved", "approved_at"),
    "asset_disposal.rejected": ("disposal_rejected", "rejected_at"),
    "asset_disposal.completed": ("disposal_completed", "completed_at"),
}

TITLES = {
    "registered": "Registered",
    "status_change": "Status changed",
    "meter_update": "Meter updated",
    "reservation": "Reservation",
    "rental_checkout": "Checked out",
    "rental_return": "Returned",
    "maintenance": "Maintenance",
    "inspection": "Inspection",
    "transfer": "Transfer",
    "document": "Document registered",
    "insurance": "Insurance policy recorded",
    "rate_change": "Daily rate changed",
    "warranty_claim_opened": "Warranty claim opened",
    "warranty_claim_resolved": "Warranty claim resolved",
    "fuel_purchase": "Fuel purchased",
    "disposal_proposed": "Disposal proposed",
    "disposal_approved": "Disposal approved",
    "disposal_rejected": "Disposal rejected",
    "disposal_completed": "Disposal completed",
}


def event(
    at: str,
    kind: str,
    source: str,
    source_id: int,
    detail: dict[str, Any],
) -> dict[str, Any]:
    return {
        "at": at,
        "kind": kind,
        "source": source,
        "source_id": source_id,
        "title": TITLES[kind],
        "detail": detail,
    }


def table_events(store: Store, asset: dict[str, Any]) -> list[dict[str, Any]]:
    asset_id = int(asset["id"])
    events = [
        event(
            str(asset["created_at"]),
            "registered",
            "table",
            asset_id,
            {
                "asset_code": asset["code"],
                "name": asset["name"],
                "serial": asset["serial"],
                "depot_code": asset["depot_code"],
                "daily_rate_cents": asset["daily_rate_cents"],
                "deposit_cents": asset["deposit_cents"],
                "replacement_cents": asset["replacement_cents"],
            },
        )
    ]
    for row in store.fetch_all(
        "SELECT r.id AS id, r.status AS status, r.starts_at AS starts_at, "
        "r.ends_at AS ends_at, r.quoted_cents AS quoted_cents, "
        "cu.code AS customer_code, rl.daily_rate_cents AS daily_rate_cents, "
        "rl.deposit_cents AS deposit_cents "
        "FROM reservation_lines rl "
        "JOIN reservations r ON r.id = rl.reservation_id "
        "JOIN customers cu ON cu.id = r.customer_id "
        "WHERE rl.asset_id = ? ORDER BY r.starts_at, r.id",
        (asset_id,),
    ):
        events.append(
            event(
                str(row["starts_at"]),
                "reservation",
                "table",
                int(row["id"]),
                {
                    "reservation_id": int(row["id"]),
                    "customer_code": row["customer_code"],
                    "status": row["status"],
                    "starts_at": row["starts_at"],
                    "ends_at": row["ends_at"],
                    "quoted_cents": row["quoted_cents"],
                    "daily_rate_cents": row["daily_rate_cents"],
                    "deposit_cents": row["deposit_cents"],
                },
            )
        )
    for row in store.fetch_all(
        "SELECT rt.id AS id, rt.reservation_id AS reservation_id, "
        "rt.checked_out_at AS checked_out_at, rt.due_at AS due_at, "
        "rt.returned_at AS returned_at, rt.status AS status, "
        "rt.deposit_held_cents AS deposit_held_cents, cu.code AS customer_code "
        "FROM reservation_lines rl "
        "JOIN rentals rt ON rt.reservation_id = rl.reservation_id "
        "JOIN reservations r ON r.id = rt.reservation_id "
        "JOIN customers cu ON cu.id = r.customer_id "
        "WHERE rl.asset_id = ? ORDER BY rt.checked_out_at, rt.id",
        (asset_id,),
    ):
        detail = {
            "rental_id": int(row["id"]),
            "reservation_id": int(row["reservation_id"]),
            "customer_code": row["customer_code"],
            "status": row["status"],
            "checked_out_at": row["checked_out_at"],
            "due_at": row["due_at"],
            "returned_at": row["returned_at"],
            "deposit_held_cents": row["deposit_held_cents"],
        }
        events.append(
            event(str(row["checked_out_at"]), "rental_checkout", "table", int(row["id"]), detail)
        )
        if row["returned_at"] is not None:
            events.append(
                event(str(row["returned_at"]), "rental_return", "table", int(row["id"]), detail)
            )
    for row in store.fetch_all(
        "SELECT id, kind, starts_at, ends_at, status, cost_cents, "
        "meter_at_service, note FROM maintenance_orders "
        "WHERE asset_id = ? ORDER BY starts_at, id",
        (asset_id,),
    ):
        events.append(
            event(
                str(row["starts_at"]),
                "maintenance",
                "table",
                int(row["id"]),
                {
                    "maintenance_id": int(row["id"]),
                    "kind": row["kind"],
                    "status": row["status"],
                    "starts_at": row["starts_at"],
                    "ends_at": row["ends_at"],
                    "cost_cents": row["cost_cents"],
                    "meter_at_service": row["meter_at_service"],
                    "note": row["note"],
                },
            )
        )
    for row in store.fetch_all(
        "SELECT id, rental_id, result, damage_cents, note, created_at "
        "FROM inspections WHERE asset_id = ? ORDER BY created_at, id",
        (asset_id,),
    ):
        events.append(
            event(
                str(row["created_at"]),
                "inspection",
                "table",
                int(row["id"]),
                {
                    "inspection_id": int(row["id"]),
                    "rental_id": row["rental_id"],
                    "result": row["result"],
                    "damage_cents": row["damage_cents"],
                    "note": row["note"],
                },
            )
        )
    for row in store.fetch_all(
        "SELECT t.id AS id, t.starts_at AS starts_at, t.ends_at AS ends_at, "
        "t.status AS status, t.note AS note, fd.code AS from_depot_code, "
        "td.code AS to_depot_code FROM transfers t "
        "JOIN depots fd ON fd.id = t.from_depot_id "
        "JOIN depots td ON td.id = t.to_depot_id "
        "WHERE t.asset_id = ? ORDER BY t.starts_at, t.id",
        (asset_id,),
    ):
        events.append(
            event(
                str(row["starts_at"]),
                "transfer",
                "table",
                int(row["id"]),
                {
                    "transfer_id": int(row["id"]),
                    "status": row["status"],
                    "from_depot_code": row["from_depot_code"],
                    "to_depot_code": row["to_depot_code"],
                    "starts_at": row["starts_at"],
                    "ends_at": row["ends_at"],
                    "note": row["note"],
                },
            )
        )
    return events


def audit_events(store: Store, asset_id: int) -> tuple[list[dict[str, Any]], int]:
    """Status/meter audit rows plus every marker register entry."""
    actions = (*AUDIT_KINDS, *MARKER_KINDS)
    placeholders = ", ".join("?" for _ in actions)
    rows = store.fetch_all(
        "SELECT id, actor, action, detail, created_at FROM audit_log "  # noqa: S608
        f"WHERE entity = 'asset' AND entity_id = ? AND action IN ({placeholders}) "
        "ORDER BY id",
        (asset_id, *actions),
    )
    events: list[dict[str, Any]] = []
    unreadable = 0
    for row in rows:
        action = str(row["action"])
        if action in AUDIT_KINDS:
            events.append(
                event(
                    str(row["created_at"]),
                    AUDIT_KINDS[action],
                    "audit",
                    int(row["id"]),
                    {"actor": row["actor"], "text": row["detail"]},
                )
            )
            continue
        kind, instant_field = MARKER_KINDS[action]
        detail = markers.parse_detail(row)
        if detail is None:
            unreadable += 1
            continue
        at = str(row["created_at"])
        if instant_field is not None:
            raw = detail.get(instant_field)
            if not isinstance(raw, str):
                unreadable += 1
                continue
            try:
                at = format_instant(parse_instant(raw, field=instant_field))
            except ValidationError:
                unreadable += 1
                continue
        events.append(
            event(
                at,
                kind,
                "marker",
                int(row["id"]),
                {**detail, "recorded_by": row["actor"], "recorded_at": row["created_at"]},
            )
        )
    return events, unreadable
