"""Fuel/charge level at checkout and return, with a refill charge.

The handover sheet only had a paper checkbox ("Fuel / charge level
noted"); nothing recorded the level or priced the difference. Here the
counter records, per asset on a rental that is out, the level percent
leaving and the refill price per percent point in integer cents, so the
return charge is exact: missing points times the snapshotted price, no
fractional cents anywhere. Returning fuller than it left charges
nothing and earns no credit. The charge can be waived, at return or
afterwards, only with a recorded reason; a later waiver posts an equal
negative charge so the ledger shows both.

The charge is kind ``other`` with an explicit fuel note, linked from
the fuel record; a new charge kind would ripple through every report
that enumerates kinds. Money is integer cents throughout, and a stored
row that cannot be read back raises instead of reading as "no record".
"""

from __future__ import annotations

import sqlite3
from typing import Any

from kitward.errors import (
    ConflictError,
    EnvironmentError_,
    NotFoundError,
    StateError,
    ValidationError,
)
from kitward.ledger import insert_charge, rental_row, reservation_lines
from kitward.money import format_money
from kitward.store import Store, utc_now
from kitward.timeparse import format_instant
from kitward.validation import checked_optional_text, require_actor, require_code

__all__ = ["list_fuel_levels", "record_fuel_in", "record_fuel_out", "waive_fuel_charge"]

_MAX_PRICE_CENTS = 10**12


def _checked_level(value: int, *, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 100:
        raise ValidationError(f"{field} must be a whole percent from 0 to 100", code="bad_int")
    return value


def _checked_price(value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= _MAX_PRICE_CENTS:
        raise ValidationError(
            "refill_price_cents_per_percent must be integer cents from 0 to "
            f"{format_money(_MAX_PRICE_CENTS)}",
            code="bad_money",
        )
    return value


def _asset_on_rental(store: Store, rental: dict[str, Any], asset_code: str) -> dict[str, Any]:
    code = require_code(asset_code, field="asset")
    for line in reservation_lines(store, int(rental["reservation_id"])):
        if line["asset_code"] == code:
            return line
    raise NotFoundError(
        f"asset {code!r} is not on rental {rental['id']}", code="asset_not_on_rental"
    )


def _asset_with_fuel_record(
    store: Store, rental: dict[str, Any], asset_code: str
) -> dict[str, Any]:
    """The line, or the swapped-out asset that still has a fuel record.

    A broken asset swapped mid-rental leaves the reservation lines, but
    its leaving level was recorded and its returning level must still
    close the account instead of reading "not on rental".
    """
    try:
        return _asset_on_rental(store, rental, asset_code)
    except NotFoundError:
        code = require_code(asset_code, field="asset")
        row = store.fetch_one(
            "SELECT a.id AS asset_id, a.code AS asset_code FROM rental_fuel_levels f "
            "JOIN assets a ON a.id = f.asset_id WHERE f.rental_id = ? AND a.code = ?",
            (rental["id"], code),
        )
        if row is None:
            raise
        return row


def _row(store: Store, rental_id: int, asset_id: int) -> dict[str, Any] | None:
    try:
        return store.fetch_one(
            "SELECT f.*, a.code AS asset_code FROM rental_fuel_levels f "
            "JOIN assets a ON a.id = f.asset_id "
            "WHERE f.rental_id = ? AND f.asset_id = ?",
            (rental_id, asset_id),
        )
    except sqlite3.Error as exc:
        raise EnvironmentError_(
            "fuel level records could not be read; this is not an empty rental",
            code="fuel_level_read_failed",
        ) from exc


def _checked_row(row: dict[str, Any]) -> dict[str, Any]:
    """Refuse a stored row that cannot be read back as recorded."""
    for field in ("checkout_level_percent", "return_level_percent"):
        value = row[field]
        if value is not None and (
            isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 100
        ):
            raise EnvironmentError_(
                f"fuel level record {row['id']} has an unreadable {field}",
                code="fuel_level_read_failed",
            )
    price = row["refill_price_cents_per_percent"]
    if isinstance(price, bool) or not isinstance(price, int) or price < 0:
        raise EnvironmentError_(
            f"fuel level record {row['id']} has an unreadable refill price",
            code="fuel_level_read_failed",
        )
    return row


def _present(row: dict[str, Any]) -> dict[str, Any]:
    out = int(row["checkout_level_percent"])
    back = row["return_level_percent"]
    missing = max(0, out - int(back)) if back is not None else None
    return {
        "id": int(row["id"]),
        "rental_id": int(row["rental_id"]),
        "asset_code": row["asset_code"],
        "checkout_level_percent": out,
        "return_level_percent": back,
        "missing_percent": missing,
        "refill_price_cents_per_percent": int(row["refill_price_cents_per_percent"]),
        "charge_cents": (
            missing * int(row["refill_price_cents_per_percent"]) if missing is not None else None
        ),
        "charge_id": row["charge_id"],
        "waived_reason": row["waived_reason"],
        "recorded_by": row["recorded_by"],
    }


def record_fuel_out(
    store: Store,
    actor: str,
    rental_id: int,
    asset_code: str,
    level_percent: int,
    refill_price_cents_per_percent: int,
) -> dict[str, Any]:
    """Record the level an asset leaves with and its refill price."""
    actor = require_actor(actor)
    level = _checked_level(level_percent, field="level_percent")
    price = _checked_price(refill_price_cents_per_percent)
    with store.transaction():
        rental = rental_row(store, rental_id)
        if rental["status"] != "out":
            raise StateError(
                f"rental {rental_id} is {rental['status']}, not out; "
                "a leaving level belongs to a rental that is out",
                code="not_out",
            )
        line = _asset_on_rental(store, rental, asset_code)
        if _row(store, rental_id, int(line["asset_id"])) is not None:
            raise ConflictError(
                f"fuel level already recorded for {line['asset_code']!r} on rental {rental_id}",
                code="fuel_level_exists",
            )
        cursor = store.connection.execute(
            "INSERT INTO rental_fuel_levels(rental_id, asset_id, checkout_level_percent, "
            "return_level_percent, refill_price_cents_per_percent, charge_id, waived_reason, "
            "recorded_by, created_at, returned_at) VALUES (?, ?, ?, NULL, ?, NULL, '', ?, ?, NULL)",
            (
                rental_id,
                line["asset_id"],
                level,
                price,
                actor,
                format_instant(utc_now()),
            ),
        )
        store.audit(
            actor,
            "rental.fuel_out",
            "rental",
            rental_id,
            f"{line['asset_code']} level {level}% refill {price} cents per percent",
        )
        row = _row(store, rental_id, int(line["asset_id"]))
        assert row is not None and int(row["id"]) == int(cursor.lastrowid or 0)
        return _present(_checked_row(row))


def record_fuel_in(
    store: Store,
    actor: str,
    rental_id: int,
    asset_code: str,
    level_percent: int,
    *,
    waive_reason: str = "",
) -> dict[str, Any]:
    """Record the returning level; charge the missing points, or waive."""
    actor = require_actor(actor)
    level = _checked_level(level_percent, field="level_percent")
    waive_reason = checked_optional_text(waive_reason, field="waive_reason")
    with store.transaction():
        rental = rental_row(store, rental_id)
        line = _asset_with_fuel_record(store, rental, asset_code)
        row = _row(store, rental_id, int(line["asset_id"]))
        if row is None:
            raise NotFoundError(
                f"no leaving fuel level recorded for {line['asset_code']!r} "
                f"on rental {rental_id}; record fuel-out first",
                code="fuel_level_missing",
            )
        row = _checked_row(row)
        if row["return_level_percent"] is not None:
            raise ConflictError(
                f"returning fuel level already recorded for {line['asset_code']!r} "
                f"on rental {rental_id}",
                code="fuel_level_returned",
            )
        missing = max(0, int(row["checkout_level_percent"]) - level)
        charge_cents = missing * int(row["refill_price_cents_per_percent"])
        charge_id = None
        if charge_cents > 0 and not waive_reason:
            charge = insert_charge(
                store,
                rental_id,
                "other",
                charge_cents,
                f"fuel refill {line['asset_code']}: {missing}% at "
                f"{format_money(int(row['refill_price_cents_per_percent']))} per percent "
                f"({row['checkout_level_percent']}% -> {level}%)",
            )
            charge_id = int(charge["id"])
        store.connection.execute(
            "UPDATE rental_fuel_levels SET return_level_percent = ?, charge_id = ?, "
            "waived_reason = ?, returned_at = ? WHERE id = ?",
            (level, charge_id, waive_reason, format_instant(utc_now()), row["id"]),
        )
        store.audit(
            actor,
            "rental.fuel_in",
            "rental",
            rental_id,
            f"{line['asset_code']} level {level}% missing {missing}% "
            f"charge {charge_cents if charge_id else 0} waived {waive_reason!r}",
        )
        updated = _row(store, rental_id, int(line["asset_id"]))
        assert updated is not None
        return _present(_checked_row(updated))


def waive_fuel_charge(
    store: Store, actor: str, rental_id: int, asset_code: str, reason: str
) -> dict[str, Any]:
    """Cancel a posted refill charge with a reason, as a reversal."""
    actor = require_actor(actor)
    reason = checked_optional_text(reason, field="reason")
    if not reason:
        raise ValidationError("waiving a fuel charge needs a reason", code="reason_required")
    with store.transaction():
        rental = rental_row(store, rental_id)
        line = _asset_with_fuel_record(store, rental, asset_code)
        row = _row(store, rental_id, int(line["asset_id"]))
        if row is None:
            raise NotFoundError(
                f"no fuel level recorded for {line['asset_code']!r} on rental {rental_id}",
                code="fuel_level_missing",
            )
        row = _checked_row(row)
        if row["waived_reason"]:
            raise ConflictError(
                f"fuel charge for {line['asset_code']!r} on rental {rental_id} was already waived",
                code="fuel_charge_waived",
            )
        if row["charge_id"] is None:
            raise StateError(
                f"no fuel charge was posted for {line['asset_code']!r} "
                f"on rental {rental_id}; nothing to waive",
                code="fuel_charge_missing",
            )
        charge = store.fetch_one("SELECT * FROM charges WHERE id = ?", (row["charge_id"],))
        if charge is None:
            raise EnvironmentError_(
                "the posted fuel charge could not be read back",
                code="fuel_level_read_failed",
            )
        reversal = insert_charge(
            store,
            rental_id,
            "other",
            -int(charge["amount_cents"]),
            f"fuel refill waived {line['asset_code']}: {reason}",
        )
        store.connection.execute(
            "UPDATE rental_fuel_levels SET waived_reason = ? WHERE id = ?",
            (reason, row["id"]),
        )
        store.audit(
            actor,
            "rental.fuel_waive",
            "rental",
            rental_id,
            f"{line['asset_code']} reversal {reversal['id']} reason {reason!r}",
        )
        updated = _row(store, rental_id, int(line["asset_id"]))
        assert updated is not None
        result = _present(_checked_row(updated))
        result["reversal_charge_cents"] = int(reversal["amount_cents"])
        return result


def list_fuel_levels(store: Store, rental_id: int) -> list[dict[str, Any]]:
    """Fuel records for one rental; an unknown rental is not empty."""
    rental_row(store, rental_id)
    try:
        rows = store.fetch_all(
            "SELECT f.*, a.code AS asset_code FROM rental_fuel_levels f "
            "JOIN assets a ON a.id = f.asset_id WHERE f.rental_id = ? ORDER BY a.code",
            (rental_id,),
        )
    except sqlite3.Error as exc:
        raise EnvironmentError_(
            "fuel level records could not be read; this is not an empty rental",
            code="fuel_level_read_failed",
        ) from exc
    return [_present(_checked_row(row)) for row in rows]
