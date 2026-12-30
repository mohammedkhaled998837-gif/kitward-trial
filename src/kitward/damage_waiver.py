"""Paid damage waiver (LDW) sold per reservation.

Opt-in only: a reservation created without a waiver percent behaves
exactly as before. When the customer buys the waiver, the fee is a
whole percent of the quoted rental amount (after any pricing rule),
rounded half away from zero to the cent, snapshotted on the
reservation at creation so later price changes never rewrite it. The
fee is charged at checkout as an ``other`` charge whose note states
the terms, so it lands on the invoice beside the rental line.

Terms, stated wherever the waiver is shown: accidental damage charged
at return is capped at the reservation's snapshotted deposit total;
the shop absorbs the excess, once per rental. Cleaning, late fees and
the rental itself are never waived. Extension days are not charged a
further waiver fee, and the same single cap still applies at return.
"""

from __future__ import annotations

from typing import Any

from kitward.errors import EnvironmentError_, ValidationError
from kitward.money import format_money, percent_of

__all__ = [
    "assess_damage",
    "capped_damage",
    "checked_percent",
    "fee_cents",
    "stored_waiver",
    "terms",
]


def checked_percent(value: int | None) -> int:
    """A whole waiver percent from 1 to 100, or 0 when not bought."""
    if value is None:
        return 0
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 100:
        raise ValidationError(
            "damage_waiver_percent must be a whole percent from 1 to 100",
            code="bad_percent",
        )
    return value


def fee_cents(quoted_cents: int, percent: int) -> int:
    """The waiver fee: ``percent`` of the quoted rental, half away from zero."""
    return percent_of(quoted_cents, percent)


def terms(percent: int, fee: int, cap_cents: int) -> str:
    """The waiver terms in one line, with money shown as 75.00."""
    return (
        f"damage waiver (LDW) {percent}% of quoted rental = {format_money(fee)}; "
        f"accidental damage at return capped at {format_money(cap_cents)} "
        "(the reservation deposit total), shop absorbs the excess once per rental; "
        "cleaning and late fees are not waived"
    )


def stored_waiver(row: dict[str, Any]) -> dict[str, int]:
    """Validate the waiver snapshot on a stored reservation row.

    A half-written or corrupted snapshot is a read error, never read
    as "no waiver": silently dropping a paid waiver would bill the
    customer for damage the shop agreed to absorb.
    """
    try:
        percent = int(row["damage_waiver_percent"])
        fee = int(row["damage_waiver_cents"])
        cap = int(row["damage_waiver_cap_cents"])
    except (KeyError, TypeError, ValueError) as exc:
        raise EnvironmentError_(
            "the stored damage waiver could not be read", code="damage_waiver_read_failed"
        ) from exc
    if percent == 0 and fee == 0 and cap == 0:
        return {"percent": 0, "fee_cents": 0, "cap_cents": 0}
    if not 1 <= percent <= 100 or fee <= 0 or cap <= 0:
        raise EnvironmentError_(
            "the stored damage waiver is inconsistent and could not be read",
            code="damage_waiver_read_failed",
        )
    return {"percent": percent, "fee_cents": fee, "cap_cents": cap}


def capped_damage(
    damage_cents: int, waiver: dict[str, int], already_charged_cents: int = 0
) -> tuple[int, int]:
    """Split assessed damage into (charged to customer, absorbed by shop).

    The cap is once per rental: damage already charged on an earlier
    partial return spends it, so later damage is absorbed once the
    cap is used up.
    """
    if waiver["percent"] == 0:
        return damage_cents, 0
    remaining_cap = max(waiver["cap_cents"] - already_charged_cents, 0)
    charged = min(damage_cents, remaining_cap)
    return charged, damage_cents - charged


def assess_damage(
    store: Any, rental_id: int, reservation_id: int, damage_cents: int
) -> tuple[int, int, dict[str, int]]:
    """Assess return damage under the rental's waiver, whichever path.

    Partial and final returns both come through here, so the single
    cap is spent exactly once across the whole rental: prior damage
    charges on the rental count against it. Returns
    ``(charged, waived, waiver)``.
    """
    row = store.fetch_one(
        "SELECT damage_waiver_percent, damage_waiver_cents, "
        "damage_waiver_cap_cents FROM reservations WHERE id = ?",
        (reservation_id,),
    )
    assert row is not None
    waiver = stored_waiver(row)
    prior = store.fetch_one(
        "SELECT COALESCE(SUM(amount_cents), 0) AS total FROM charges "
        "WHERE rental_id = ? AND kind = 'damage'",
        (rental_id,),
    )
    already_charged = int(prior["total"]) if prior is not None else 0
    charged, waived = capped_damage(damage_cents, waiver, already_charged)
    return charged, waived, waiver
