"""Pass/fail inspections of assets, optionally linked to a rental.

Failing an inspection puts the asset into ``maintenance``; a later pass
does not by itself return it to service. Retired and lost assets keep
their status either way and are never resurrected by an inspection.
"""

from __future__ import annotations

from typing import Any

from kitward.blocks import asset_by_code
from kitward.errors import NotFoundError, ValidationError
from kitward.markers import checked_cents
from kitward.store import Store, utc_now
from kitward.timeparse import format_instant
from kitward.validation import optional_text, require_actor, require_choice

INSPECTION_RESULTS = ("pass", "fail")


def _checked_rental_id(rental_id: int) -> int:
    if isinstance(rental_id, bool) or not isinstance(rental_id, int):
        raise ValidationError("rental_id must be a whole number", code="bad_int")
    if not 1 <= rental_id <= 2**63 - 1:
        raise ValidationError("rental_id is out of range", code="bad_int")
    return rental_id


def _checked_damage(damage_cents: int) -> int:
    if isinstance(damage_cents, int) and not isinstance(damage_cents, bool) and damage_cents < 0:
        raise ValidationError("damage_cents must not be negative", code="bad_money")
    return checked_cents(damage_cents, field="damage_cents")


def _inspection_row(store: Store, inspection_id: int) -> dict[str, Any]:
    row = store.fetch_one(
        "SELECT i.*, a.code AS asset_code FROM inspections i "
        "JOIN assets a ON a.id = i.asset_id WHERE i.id = ?",
        (inspection_id,),
    )
    if row is None:  # pragma: no cover - only called for a row just inserted
        raise NotFoundError(f"no inspection with id {inspection_id}", code="inspection_not_found")
    return row


def record_inspection(
    store: Store,
    actor: str,
    asset_code: str,
    result: str,
    damage_cents: int = 0,
    note: str = "",
    rental_id: int | None = None,
) -> dict[str, Any]:
    """Record a pass/fail inspection; a failure takes the asset off hire.

    Damage may be recorded on a pass (cosmetic wear worth noting) as well as
    on a failure. A retired or lost asset keeps its status either way.
    """
    actor = require_actor(actor)
    result = require_choice(result, INSPECTION_RESULTS, field="result")
    damage_cents = _checked_damage(damage_cents)
    note = optional_text(note, field="note")
    if rental_id is not None:
        rental_id = _checked_rental_id(rental_id)
    with store.transaction():
        asset = asset_by_code(store, asset_code)
        if rental_id is not None:
            rental = store.fetch_one(
                "SELECT r.id AS id, rl.asset_id AS asset_id FROM rentals r "
                "JOIN reservation_lines rl ON rl.reservation_id = r.reservation_id "
                "WHERE r.id = ? AND rl.asset_id = ?",
                (rental_id, asset["id"]),
            )
            if rental is None:
                exists = store.fetch_one("SELECT id FROM rentals WHERE id = ?", (rental_id,))
                if exists is None:
                    raise NotFoundError(f"no rental with id {rental_id}", code="rental_not_found")
                raise ValidationError(
                    f"rental {rental_id} does not include asset {asset['code']}",
                    code="rental_asset_mismatch",
                )
        cursor = store.connection.execute(
            "INSERT INTO inspections"
            "(asset_id, rental_id, result, damage_cents, note, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                asset["id"],
                rental_id,
                result,
                damage_cents,
                note,
                format_instant(utc_now()),
            ),
        )
        inspection_id = int(cursor.lastrowid or 0)
        if result == "fail" and asset["status"] not in ("retired", "lost"):
            store.connection.execute(
                "UPDATE assets SET status = 'maintenance' WHERE id = ?", (asset["id"],)
            )
        store.audit(
            actor,
            "inspection.record",
            "inspection",
            inspection_id,
            f"asset {asset['code']} {result} damage {damage_cents}",
        )
        return _inspection_row(store, inspection_id)


def list_inspections(
    store: Store, asset_code: str | None = None, rental_id: int | None = None
) -> list[dict[str, Any]]:
    """Inspections in recording order, optionally filtered."""
    asset_id = asset_by_code(store, asset_code)["id"] if asset_code is not None else None
    if rental_id is not None:
        rental_id = _checked_rental_id(rental_id)
    return store.fetch_all(
        "SELECT i.*, a.code AS asset_code FROM inspections i "
        "JOIN assets a ON a.id = i.asset_id "
        "WHERE (? IS NULL OR i.asset_id = ?) AND (? IS NULL OR i.rental_id = ?) "
        "ORDER BY i.created_at, i.id",
        (asset_id, asset_id, rental_id, rental_id),
    )
