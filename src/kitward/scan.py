"""Barcode/serial scan entry for checkout and return.

A counter scanner types what the label or the machine plate says and
presses Enter. That text is either the asset code printed on the
label or the serial recorded for the machine; this module resolves it
to exactly one asset and then hands the work to
:mod:`kitward.rentals`, so checkout and return keep one implementation
(charges, deposit, credit limit, late days) whether the clerk typed
an id or scanned a plate.

Resolution is deliberately strict: an unknown code is a typed
not-found, a code that matches one asset's label and another asset's
serial is a typed conflict naming both, and a database that cannot
be read is a typed read error — never an empty answer that looks
like "no such machine". Money stays integer cents; the CLI renders
``*_cents`` fields as decimals, so 7500 shows as 75.00.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Any

from kitward import rentals
from kitward.errors import (
    ConflictError,
    EnvironmentError_,
    NotFoundError,
    StateError,
    ValidationError,
)
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.validation import cleaned_identifier, require_actor, serial_keys

__all__ = ["resolve_scan", "scan_checkout", "scan_return", "scan_status"]

_MAX_SCAN_LENGTH = 200


def _read(store: Store, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
    try:
        return store.fetch_all(sql, params)
    except sqlite3.Error as exc:
        raise EnvironmentError_(
            f"the database could not be read while resolving a scan ({exc}); "
            "this is a read failure, not an empty shop",
            code="scan_read_failed",
        ) from exc


def _clean_scanned(scanned: object) -> str:
    if not isinstance(scanned, str):
        raise ValidationError("scanned code must be text", code="bad_scan")
    # Scanners append Enter; a clerk pasting a plate may add spaces.
    cleaned = cleaned_identifier(scanned.strip())
    if not cleaned:
        raise ValidationError(
            "scanned code is empty; scan the label or plate again", code="bad_scan"
        )
    if len(cleaned) > _MAX_SCAN_LENGTH:
        raise ValidationError(
            f"scanned code is longer than {_MAX_SCAN_LENGTH} characters; "
            "that is not a label or serial",
            code="bad_scan",
        )
    return cleaned


def _stored_text(row: dict[str, Any], field: str) -> str:
    value = row.get(field)
    if not isinstance(value, str):
        raise EnvironmentError_(
            f"stored asset {field} is not text and cannot be matched against a scan; "
            "the database needs repair, this is not an empty shop",
            code="scan_read_failed",
        )
    return value


def resolve_scan(store: Store, scanned: str) -> dict[str, Any]:
    """Resolve scanned label/serial text to exactly one asset.

    Matching ignores case and the hidden/look-alike spellings the
    registry already refuses for serials, so a plate typed by hand
    finds the same machine a scanner reads. Returns the asset row
    plus ``matched_by`` (``code`` or ``serial``) and ``scanned``.
    """
    cleaned = _clean_scanned(scanned)
    wanted = cleaned.casefold()
    rows = _read(
        store,
        "SELECT assets.*, depots.code AS depot_code FROM assets "
        "JOIN depots ON depots.id = assets.depot_id ORDER BY assets.code",
    )
    matches: dict[int, tuple[dict[str, Any], str]] = {}
    for row in rows:
        code = _stored_text(row, "code")
        serial = _stored_text(row, "serial")
        if cleaned_identifier(code).casefold() == wanted:
            matches[int(row["id"])] = (row, "code")
        elif serial and wanted in serial_keys(serial):
            matches.setdefault(int(row["id"]), (row, "serial"))
    if not matches:
        raise NotFoundError(
            f"no asset label or serial matches scan {cleaned!r}; "
            "check the plate, or register the machine first",
            code="scan_not_found",
        )
    if len(matches) > 1:
        codes = ", ".join(sorted(str(row["code"]) for row, _ in matches.values()))
        raise ConflictError(
            f"scan {cleaned!r} matches more than one asset ({codes}); "
            "use the rental id instead so the wrong machine is not moved",
            code="ambiguous_scan",
        )
    row, matched_by = next(iter(matches.values()))
    result = dict(row)
    result["matched_by"] = matched_by
    result["scanned"] = cleaned
    return result


def _summary(asset: dict[str, Any]) -> dict[str, Any]:
    return {
        "scanned": asset["scanned"],
        "matched_by": asset["matched_by"],
        "asset_code": asset["code"],
        "asset_name": asset["name"],
        "serial": asset["serial"],
        "depot_code": asset["depot_code"],
        "status": asset["status"],
        "daily_rate_cents": asset["daily_rate_cents"],
        "deposit_cents": asset["deposit_cents"],
    }


def _out_rentals(store: Store, asset_id: int) -> list[dict[str, Any]]:
    return _read(
        store,
        "SELECT rentals.id AS rental_id, rentals.due_at, rentals.checked_out_at, "
        "customers.code AS customer_code FROM rentals "
        "JOIN reservations ON reservations.id = rentals.reservation_id "
        "JOIN reservation_lines ON reservation_lines.reservation_id = reservations.id "
        "JOIN customers ON customers.id = reservations.customer_id "
        "WHERE reservation_lines.asset_id = ? AND rentals.status = 'out' "
        "ORDER BY rentals.id",
        (asset_id,),
    )


def _confirmed_reservations(store: Store, asset_id: int, at: datetime) -> list[dict[str, Any]]:
    return _read(
        store,
        "SELECT reservations.id AS reservation_id, reservations.starts_at, "
        "reservations.ends_at, reservations.quoted_cents, "
        "customers.code AS customer_code FROM reservations "
        "JOIN reservation_lines ON reservation_lines.reservation_id = reservations.id "
        "JOIN customers ON customers.id = reservations.customer_id "
        "WHERE reservation_lines.asset_id = ? AND reservations.status = 'confirmed' "
        "AND reservations.ends_at > ? ORDER BY reservations.starts_at, reservations.id",
        (asset_id, format_instant(at)),
    )


def scan_status(store: Store, scanned: str) -> dict[str, Any]:
    """What a scan finds: the asset, its out rental, its next booking."""
    asset = resolve_scan(store, scanned)
    result = _summary(asset)
    out = _out_rentals(store, int(asset["id"]))
    result["out_rental"] = out[0] if out else None
    upcoming = _read(
        store,
        "SELECT reservations.id AS reservation_id, reservations.starts_at, "
        "reservations.ends_at, customers.code AS customer_code FROM reservations "
        "JOIN reservation_lines ON reservation_lines.reservation_id = reservations.id "
        "JOIN customers ON customers.id = reservations.customer_id "
        "WHERE reservation_lines.asset_id = ? AND reservations.status = 'confirmed' "
        "ORDER BY reservations.starts_at, reservations.id LIMIT 1",
        (int(asset["id"]),),
    )
    result["next_confirmed_reservation"] = upcoming[0] if upcoming else None
    return result


def scan_checkout(
    store: Store,
    actor: str,
    scanned: str,
    checked_out_at: datetime,
    deposit_held_cents: int = 0,
    pickup_name: str | None = None,
    pickup_timezone: str | None = None,
) -> dict[str, Any]:
    """Check out the one confirmed reservation holding the scanned asset.

    Refuses typed when there is no such reservation or more than one,
    rather than guessing which customer the machine is leaving with.
    """
    actor = require_actor(actor)
    asset = resolve_scan(store, scanned)
    candidates = _confirmed_reservations(store, int(asset["id"]), checked_out_at)
    if not candidates:
        raise NotFoundError(
            f"asset {asset['code']!r} has no confirmed reservation to check out; "
            "book and confirm it first",
            code="scan_no_confirmed_reservation",
        )
    if len(candidates) > 1:
        ids = ", ".join(str(row["reservation_id"]) for row in candidates)
        raise ConflictError(
            f"asset {asset['code']!r} sits on confirmed reservations {ids}; "
            "check out by reservation id so the right customer gets the machine",
            code="ambiguous_scan",
        )
    rental = rentals.checkout(
        store,
        actor,
        int(candidates[0]["reservation_id"]),
        checked_out_at,
        deposit_held_cents=deposit_held_cents,
        pickup_name=pickup_name,
        pickup_timezone=pickup_timezone,
    )
    result = _summary(asset)
    result["rental"] = rental
    return result


def scan_return(
    store: Store,
    actor: str,
    scanned: str,
    returned_at: datetime,
    damage_cents: int = 0,
    cleaning_cents: int = 0,
    meter_hours: int | None = None,
    note: str = "",
) -> dict[str, Any]:
    """Return the out rental holding the scanned asset, charges included."""
    actor = require_actor(actor)
    asset = resolve_scan(store, scanned)
    out = _out_rentals(store, int(asset["id"]))
    if not out:
        raise StateError(
            f"asset {asset['code']!r} is not out on any rental; there is nothing to return",
            code="scan_not_out",
        )
    if len(out) > 1:
        ids = ", ".join(str(row["rental_id"]) for row in out)
        raise ConflictError(
            f"asset {asset['code']!r} is out on rentals {ids}; "
            "return by rental id so the right rental is closed",
            code="ambiguous_scan",
        )
    # A line already brought back on its own must not close the whole
    # rental on a rescan while the rest is still with the customer.
    already = _read(
        store,
        "SELECT asset_id FROM rental_line_returns WHERE rental_id = ? AND asset_id = ?",
        (int(out[0]["rental_id"]), int(asset["id"])),
    )
    if already:
        raise StateError(
            f"asset {asset['code']!r} was already returned on rental "
            f"{out[0]['rental_id']}; the rest of that rental is still out",
            code="already_returned",
        )
    rental = rentals.return_rental(
        store,
        actor,
        int(out[0]["rental_id"]),
        returned_at,
        damage_cents=damage_cents,
        cleaning_cents=cleaning_cents,
        meter_hours=meter_hours,
        note=note,
    )
    result = _summary(asset)
    result["rental"] = rental
    return result
