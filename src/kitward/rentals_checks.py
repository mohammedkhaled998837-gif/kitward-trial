"""Boundary checks and row reading for rentals.

Checkout, return and listing live in :mod:`kitward.rentals`; the typed
argument checks and the reservation read they share live here so each
operation validates its inputs exactly one way. The out-rental guard
and the late/damage/cleaning charges a return writes also live here,
so a partial return (:mod:`kitward.partial_returns`) and a full return
price and record them exactly one way.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from kitward import damage_waiver
from kitward.errors import StateError, ValidationError
from kitward.ledger import insert_charge, rental_row, require_storable_cents
from kitward.money import format_money, require_cents
from kitward.store import Store, row_or_refuse
from kitward.timeparse import format_instant, parse_instant
from kitward.validation import checked_id as _checked_id
from kitward.validation import require_aware as _require_aware

LATE_GRACE = timedelta(hours=2)
RENTAL_STATUSES = ("out", "returned")

# SQLite integers are signed 64-bit; anything larger cannot be stored or
# even bound as a query parameter, so refuse it typed instead of crashing.


def checked_id(value: int, *, field: str) -> int:
    return _checked_id(value, field=field, wording="must be a whole number in the stored range")


def checked_nonnegative_cents(value: int, *, field: str) -> int:
    # The storable cap runs first: it refuses absurd magnitudes without
    # rendering them, so the minimum check only ever formats bounded
    # amounts.
    return require_cents(require_storable_cents(value, field=field), field=field, minimum=0)


def require_aware(moment: datetime, *, field: str) -> datetime:
    return _require_aware(
        moment,
        field=field,
        fractional_message=f"{field} must be a whole second, without fractional seconds",
    )


def out_rental(
    store: Store, rental_id: int, returned_at: datetime, *, refusal: str
) -> dict[str, Any]:
    """The rental row, refusing a rental not out or returned early.

    ``refusal`` ends the not-out message, so each return path keeps
    its own wording for what cannot happen.
    """
    rental = rental_row(store, rental_id)
    if rental["status"] != "out":
        raise StateError(
            f"rental {rental_id} is {rental['status']}, not out; {refusal}",
            code="not_out",
        )
    checked_out_at = parse_instant(str(rental["checked_out_at"]), field="checked_out_at")
    if returned_at < checked_out_at:
        raise ValidationError(
            f"returned_at {format_instant(returned_at)} is before checkout "
            f"{rental['checked_out_at']}",
            code="return_before_checkout",
        )
    return rental


def return_charges(
    store: Store,
    rental: dict[str, Any],
    *,
    late_cents: int | None,
    late_note: str,
    damage_cents: int,
    cleaning_cents: int,
    note: str,
    returned_at: datetime,
) -> tuple[list[dict[str, Any]], int, int]:
    """Write a return's late, damage and cleaning charges, in that order.

    ``late_cents`` is ``None`` when no late charge is written; the
    caller prices it, because a partial return charges only the
    lines coming back. Damage goes through the waiver assessment,
    whose cap is once per rental, spent across both return paths.
    Returns the charge rows, the damage charged and the damage waived.
    """
    rental_id = int(rental["id"])
    charges_added: list[dict[str, Any]] = []
    if late_cents is not None:
        charges_added.append(
            insert_charge(store, rental_id, "late", late_cents, late_note, event_at=returned_at)
        )
    damage_charged, damage_waived, waiver = damage_waiver.assess_damage(
        store, rental_id, int(rental["reservation_id"]), damage_cents
    )
    if damage_charged > 0:
        damage_note = note or "damage"
        if damage_waived > 0:
            damage_note += (
                f"; damage waiver capped assessed {format_money(damage_cents)} "
                f"at {format_money(waiver['cap_cents'])}, "
                f"shop absorbed {format_money(damage_waived)}"
            )
        charges_added.append(
            insert_charge(
                store, rental_id, "damage", damage_charged, damage_note, event_at=returned_at
            )
        )
    if cleaning_cents > 0:
        charges_added.append(
            insert_charge(
                store,
                rental_id,
                "cleaning",
                cleaning_cents,
                note or "cleaning",
                event_at=returned_at,
            )
        )
    return charges_added, damage_charged, damage_waived


def reservation_row(store: Store, reservation_id: int) -> dict[str, Any]:
    return row_or_refuse(
        store,
        "SELECT r.*, c.code AS customer_code, c.blocked AS customer_blocked, "
        "c.credit_limit_cents AS credit_limit_cents "
        "FROM reservations r JOIN customers c ON c.id = r.customer_id WHERE r.id = ?",
        (reservation_id,),
        f"reservation {reservation_id} does not exist",
    )
