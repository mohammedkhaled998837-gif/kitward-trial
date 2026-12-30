"""Transfers of assets between depots.

A transfer window is refused when it overlaps a live booking, a live
maintenance order, or another live transfer; that blocking rule lives in
:mod:`kitward.blocks`. Planning or dispatching a transfer does not move the
asset: only receiving it updates the asset's depot, and cancelling leaves
the asset at its origin.

Dispatching and receiving re-check the world the plan was made in: the
asset must still sit at the recorded origin (an earlier transfer may
have moved it), must not be out on a rental, must not have been retired
or lost meanwhile, and the destination must still be active. A stale
plan is refused, never silently reinterpreted. Retired and lost assets
cannot be planned for transfer at all.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.blocks import (
    asset_by_code,
    check_window_free,
    depot_by_code,
    require_serviceable,
    window_text,
)
from kitward.errors import NotFoundError, StateError, ValidationError
from kitward.store import Store, utc_now
from kitward.timeparse import format_instant
from kitward.validation import optional_text, require_actor

TRANSFER_STATUSES = ("planned", "in_transit", "received", "cancelled")

# Largest id SQLite can bind; anything beyond crashes raw on binding.
_MAX_ID = 2**63 - 1


def _checked_id(transfer_id: int) -> int:
    # Hand-checked so an absurd digit count is refused without ever
    # rendering the value (int-to-text limits crash error formatting).
    if isinstance(transfer_id, bool) or not isinstance(transfer_id, int):
        raise ValidationError("transfer_id must be a whole number", code="bad_int")
    if not 1 <= transfer_id <= _MAX_ID:
        raise ValidationError("transfer_id must be a positive whole number", code="bad_int")
    return transfer_id


def _transfer_row(store: Store, transfer_id: int) -> dict[str, Any]:
    row = store.fetch_one(
        "SELECT t.*, a.code AS asset_code, f.code AS from_depot_code, "
        "d.code AS to_depot_code FROM transfers t "
        "JOIN assets a ON a.id = t.asset_id "
        "JOIN depots f ON f.id = t.from_depot_id "
        "JOIN depots d ON d.id = t.to_depot_id WHERE t.id = ?",
        (transfer_id,),
    )
    if row is None:
        raise NotFoundError(f"no transfer with id {transfer_id}", code="transfer_not_found")
    return row


def plan_transfer(
    store: Store,
    actor: str,
    asset_code: str,
    to_depot_code: str,
    starts_at: datetime,
    ends_at: datetime,
    note: str = "",
) -> dict[str, Any]:
    """Plan moving an asset from its current depot to another active depot."""
    actor = require_actor(actor)
    if not isinstance(note, str):
        # optional_text would silently default None to ""; a non-text
        # note is refused, never reinterpreted as no note.
        raise ValidationError("note must be text", code="bad_text")
    note = optional_text(note, field="note")
    for field, moment in (("starts_at", starts_at), ("ends_at", ends_at)):
        if isinstance(moment, datetime) and (moment.tzinfo is None or moment.utcoffset() is None):
            # A tzinfo reporting no offset is naive in effect; comparing
            # or formatting it would crash raw instead of refusing typed.
            raise ValidationError(f"{field} must be a timezone-aware datetime", code="bad_time")
        if isinstance(moment, datetime) and moment.microsecond:
            raise ValidationError(f"{field} must not carry fractional seconds", code="bad_time")
    start_text, end_text = window_text(starts_at, ends_at)
    with store.transaction():
        asset = asset_by_code(store, asset_code)
        require_serviceable(asset, "be transferred")
        destination = depot_by_code(store, to_depot_code, field="to_depot_code")
        if int(destination["id"]) == int(asset["depot_id"]):
            raise ValidationError(
                f"asset {asset['code']} is already at depot {destination['code']}",
                code="same_depot",
            )
        if not destination["active"]:
            raise StateError(
                f"depot {destination['code']} is inactive and cannot receive transfers",
                code="depot_inactive",
            )
        check_window_free(
            store,
            asset,
            start_text,
            end_text,
            error_code="transfer_conflict",
            what="transfer",
        )
        cursor = store.connection.execute(
            "INSERT INTO transfers"
            "(asset_id, from_depot_id, to_depot_id, starts_at, ends_at, status, "
            "note, created_at) VALUES (?, ?, ?, ?, ?, 'planned', ?, ?)",
            (
                asset["id"],
                asset["depot_id"],
                destination["id"],
                start_text,
                end_text,
                note,
                format_instant(utc_now()),
            ),
        )
        transfer_id = int(cursor.lastrowid or 0)
        store.audit(
            actor,
            "transfer.plan",
            "transfer",
            transfer_id,
            f"asset {asset['code']} to depot {destination['code']} {start_text} to {end_text}",
        )
        return _transfer_row(store, transfer_id)


def _check_movable(store: Store, transfer: dict[str, Any]) -> None:
    """Refuse to move an asset that is no longer where the plan expects.

    Runs inside the dispatch/receive transaction, so the facts checked
    are the facts the move then relies on.
    """
    asset = store.fetch_one(
        "SELECT a.code AS code, a.status AS status, a.depot_id AS depot_id, "
        "d.code AS depot_code FROM assets a "
        "JOIN depots d ON d.id = a.depot_id WHERE a.id = ?",
        (transfer["asset_id"],),
    )
    if asset is not None:
        # Retired or lost since planning: the asset is no longer
        # movable, however sound the rest of the plan still looks.
        require_serviceable(asset, "be transferred")
    if asset is None or int(asset["depot_id"]) != int(transfer["from_depot_id"]):
        current = asset["depot_code"] if asset is not None else "nowhere"
        raise StateError(
            f"asset {transfer['asset_code']} is at depot {current}, not at the "
            f"transfer origin {transfer['from_depot_code']}; cancel and replan",
            code="asset_not_at_origin",
        )
    destination = store.fetch_one(
        "SELECT active FROM depots WHERE id = ?", (transfer["to_depot_id"],)
    )
    if destination is None or not destination["active"]:
        raise StateError(
            f"depot {transfer['to_depot_code']} is inactive and cannot receive transfers",
            code="depot_inactive",
        )
    out = store.fetch_one(
        "SELECT rt.id AS id FROM rentals rt "
        "JOIN reservation_lines rl ON rl.reservation_id = rt.reservation_id "
        "WHERE rl.asset_id = ? AND rt.status = 'out' ORDER BY rt.id LIMIT 1",
        (transfer["asset_id"],),
    )
    if out is not None:
        raise StateError(
            f"asset {transfer['asset_code']} is out on rental {out['id']} "
            "and cannot be transferred until it is returned",
            code="asset_out_on_rental",
        )


def dispatch_transfer(store: Store, actor: str, transfer_id: int) -> dict[str, Any]:
    """Mark a planned transfer as on the road."""
    actor = require_actor(actor)
    transfer_id = _checked_id(transfer_id)
    with store.transaction():
        transfer = _transfer_row(store, transfer_id)
        if transfer["status"] != "planned":
            raise StateError(
                f"transfer {transfer_id} is {transfer['status']}, not planned",
                code="bad_transition",
            )
        _check_movable(store, transfer)
        store.connection.execute(
            "UPDATE transfers SET status = 'in_transit' WHERE id = ?", (transfer_id,)
        )
        store.audit(
            actor,
            "transfer.dispatch",
            "transfer",
            transfer_id,
            f"asset {transfer['asset_code']} to depot {transfer['to_depot_code']}",
        )
        return _transfer_row(store, transfer_id)


def receive_transfer(store: Store, actor: str, transfer_id: int) -> dict[str, Any]:
    """Receive an in-transit transfer, moving the asset to its new depot."""
    actor = require_actor(actor)
    transfer_id = _checked_id(transfer_id)
    with store.transaction():
        transfer = _transfer_row(store, transfer_id)
        if transfer["status"] != "in_transit":
            raise StateError(
                f"transfer {transfer_id} is {transfer['status']}, not in transit",
                code="bad_transition",
            )
        _check_movable(store, transfer)
        store.connection.execute(
            "UPDATE transfers SET status = 'received' WHERE id = ?", (transfer_id,)
        )
        store.connection.execute(
            "UPDATE assets SET depot_id = ? WHERE id = ?",
            (transfer["to_depot_id"], transfer["asset_id"]),
        )
        store.audit(
            actor,
            "transfer.receive",
            "transfer",
            transfer_id,
            f"asset {transfer['asset_code']} now at depot {transfer['to_depot_code']}",
        )
        return _transfer_row(store, transfer_id)


def cancel_transfer(store: Store, actor: str, transfer_id: int) -> dict[str, Any]:
    """Cancel a planned or in-transit transfer; the asset stays at its origin."""
    actor = require_actor(actor)
    transfer_id = _checked_id(transfer_id)
    with store.transaction():
        transfer = _transfer_row(store, transfer_id)
        if transfer["status"] not in ("planned", "in_transit"):
            raise StateError(
                f"transfer {transfer_id} is {transfer['status']} and cannot be cancelled",
                code="bad_transition",
            )
        store.connection.execute(
            "UPDATE transfers SET status = 'cancelled' WHERE id = ?", (transfer_id,)
        )
        store.audit(
            actor,
            "transfer.cancel",
            "transfer",
            transfer_id,
            f"asset {transfer['asset_code']} stays at depot {transfer['from_depot_code']}",
        )
        return _transfer_row(store, transfer_id)


def list_transfers(
    store: Store, asset_code: str | None = None, status: str | None = None
) -> list[dict[str, Any]]:
    """Transfers, earliest window first, optionally filtered."""
    asset_id = asset_by_code(store, asset_code)["id"] if asset_code is not None else None
    if status is not None and status not in TRANSFER_STATUSES:
        # Hand-checked so an absurd value is refused without rendering
        # it (int-to-text limits crash error formatting).
        raise ValidationError(
            f"status must be one of {', '.join(TRANSFER_STATUSES)}", code="bad_choice"
        )
    return store.fetch_all(
        "SELECT t.*, a.code AS asset_code, f.code AS from_depot_code, "
        "d.code AS to_depot_code FROM transfers t "
        "JOIN assets a ON a.id = t.asset_id "
        "JOIN depots f ON f.id = t.from_depot_id "
        "JOIN depots d ON d.id = t.to_depot_id "
        "WHERE (? IS NULL OR t.asset_id = ?) AND (? IS NULL OR t.status = ?) "
        "ORDER BY t.starts_at, t.id",
        (asset_id, asset_id, status, status),
    )
