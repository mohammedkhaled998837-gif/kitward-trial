"""The one deposit balance every surface reads.

Deposit custody was computed in several places and they disagreed: a
share applied by hand still looked refundable, and releasable shares
stored at each partial return summed past what the returned lines were
worth after a swap changed a line's deposit. This module is the single
computation: held, custody out (cash handed back plus applied),
applied, remaining, the releasable share of lines already back
(recomputed from the current lines, never summed from stored shares),
and what may be handed back right now. Ledger refunds, statements,
the swap cap, the checkout page and reports read these figures
instead of deriving their own.

Money is integer cents throughout.
"""

from __future__ import annotations

from typing import Any

from kitward.ledger_rows import (
    DEPOSIT_REFUND_MARKER,
    deposit_refunded_cents,
    is_deposit_method,
    is_deposit_refund,
    method_identity,
    rental_row,
    reservation_lines,
)
from kitward.store import Store

__all__ = [
    "applied_from_rows",
    "checkout_deposit_position",
    "correction_releases_custody",
    "customer_deposit_held",
    "deposit_balance",
]

APPLIED_CUSTODY_NOTE = DEPOSIT_REFUND_MARKER + ": applied to balance"
_CORRECTION_NOTE = "payment correction"


def correction_releases_custody(method: object) -> bool:
    """Whether a payment correction by this method frees kept deposit.

    A correction handed back by a real method (cash, card, bank)
    returns money that crossed the counter, so it undoes a real
    payment and the deposit kept against the balance stays kept;
    releasing it as well would hand the same money out twice on a
    mixed cash-and-deposit settlement. Only a correction by the
    deposit method itself, or with no method named, releases kept
    deposit back to refundable custody.
    """
    return method_identity(method) in ("", "deposit")


def applied_from_rows(rows: list[dict[str, Any]]) -> tuple[int, int]:
    """(applied net of corrections, held adjustment) for one rental's rows.

    The adjustment is what a held total computed as "deposit held less
    deposit-refund marker rows" must still subtract: deposit applied by
    hand has no custody marker row, and a correction that released
    applied deposit back to custody must be added back there.
    """
    applied = 0
    linked = 0
    for row in rows:
        amount = int(row["amount_cents"])
        if row["kind"] == "payment" and is_deposit_method(row["method"]):
            applied += amount
        elif row["kind"] == "refund" and str(row["note"]).lower().startswith(APPLIED_CUSTODY_NOTE):
            linked += amount
        elif (
            row["kind"] == "refund"
            and str(row["note"]).strip().lower().startswith(_CORRECTION_NOTE)
            and correction_releases_custody(row["method"])
        ):
            # Only a correction that hands nothing back across the
            # counter -- by deposit, or with no method named --
            # releases applied deposit back to custody. A correction
            # paid by a real method (cash, card) already returned
            # that money, so releasing the applied part as well
            # would make the same deposit refundable twice.
            applied -= min(applied, amount)
    return applied, applied - linked


def _weights(lines: list[dict[str, Any]]) -> dict[int, int]:
    deposits = {int(line["asset_id"]): int(line["deposit_cents"]) for line in lines}
    if sum(deposits.values()) > 0:
        return deposits
    rates = {int(line["asset_id"]): int(line["daily_rate_cents"]) for line in lines}
    if sum(rates.values()) > 0:
        return rates
    return {int(line["asset_id"]): 1 for line in lines}


def _releasable_cents(store: Store, rental: dict[str, Any], held: int) -> int:
    """Share of held belonging to lines already back, from current lines.

    Recomputed, not summed from the shares stored at each return: a
    swap rewrites a line's deposit, so stored shares from before and
    after the swap are fractions of different totals and sum past the
    returned lines' worth. The current lines' deposits are the one
    denominator: A, B, C at 10.00 with 30.00 held, A back, B swapped
    for D at 30.00, D back releases (10 + 30) / 50 of 30.00 = 24.00.
    """
    if rental["status"] == "returned":
        return held
    lines = reservation_lines(store, int(rental["reservation_id"]))
    if not lines:
        return 0
    returned = {
        int(row["asset_id"])
        for row in store.fetch_all(
            "SELECT asset_id FROM rental_line_returns WHERE rental_id = ?", (int(rental["id"]),)
        )
    }
    weights = _weights(lines)
    total_weight = sum(weights.values())
    returned_weight = sum(weights.get(asset_id, 0) for asset_id in returned)
    if returned_weight >= total_weight:
        return held
    # Rounded half up, cumulatively, exactly as partial returns price it.
    return (2 * held * returned_weight + total_weight) // (2 * total_weight)


def deposit_balance(store: Store, rental_id: int, as_of: str | None = None) -> dict[str, Any]:
    """The deposit position of one rental, computed once for everyone.

    ``custody_out_cents`` is every cent that has left custody: cash
    handed back, linked applies (marker rows) and deposit applied by
    hand. ``refundable_now_cents`` caps a refund while the rental is
    still out at the returned lines' share less everything already
    out — applied money counts against that share first, so applying
    the returned line's 50.00 leaves 0 refundable, not another 50.00.

    ``as_of`` is a stored-instant text bound: only custody movements
    recorded at or before it count, and a rental checked out after it
    held nothing yet, so a document issued then keeps its figures
    after later movements land.
    """
    rental = rental_row(store, rental_id)
    held = int(rental["deposit_held_cents"])
    if as_of is not None and str(rental["checked_out_at"]) > as_of:
        held = 0
    custody_marker = deposit_refunded_cents(store, rental_id, as_of=as_of)
    rows = store.fetch_all(
        "SELECT kind, method, note, amount_cents FROM payments WHERE rental_id = ? "
        "AND (? IS NULL OR created_at <= ?) ORDER BY id",
        (rental_id, as_of, as_of),
    )
    linked = sum(
        int(row["amount_cents"])
        for row in rows
        if row["kind"] == "refund" and str(row["note"]).lower().startswith(APPLIED_CUSTODY_NOTE)
    )
    applied, adjustment = applied_from_rows(rows)
    custody_out = custody_marker + adjustment
    remaining = max(held - custody_out, 0)
    returned = rental["status"] == "returned" and (
        as_of is None or str(rental["returned_at"] or "") <= as_of
    )
    if returned:
        releasable = held
    elif rental["status"] == "returned":
        # Returned after as_of: at that moment it was still out.
        releasable = _releasable_cents(store, {**rental, "status": "out"}, held)
    else:
        releasable = _releasable_cents(store, rental, held)
    refundable_now = remaining if returned else min(remaining, max(releasable - custody_out, 0))
    return {
        "rental_id": rental_id,
        "status": rental["status"],
        "held_cents": held,
        "custody_out_cents": custody_out,
        "cash_refunded_cents": custody_marker - linked,
        "applied_cents": applied,
        "adjustment_cents": adjustment,
        "remaining_cents": remaining,
        # Unfloored, for aggregate reports: an over-refunded rental
        # contributes its negative excess there, named separately.
        "custody_remaining_cents": held - custody_out,
        "releasable_cents": releasable,
        "refundable_now_cents": refundable_now,
        "over_refunded_cents": max(custody_out - held, 0),
    }


def customer_deposit_held(store: Store, customer_id: int) -> int:
    """One customer's held deposit, from the one balance per rental.

    Sum of each rental's custody remaining, less deposit refunds
    recorded against the customer with no rental linked: held 20000
    with an unlinked refund of 5000 is 15000 held, not 20000. Linked
    marker rows already left custody inside ``deposit_balance``, so
    only unlinked rows are subtracted here — never twice.
    """
    held = 0
    for rental in store.fetch_all(
        "SELECT rt.id AS rental_id FROM rentals rt "
        "JOIN reservations r ON r.id = rt.reservation_id "
        "WHERE r.customer_id = ?",
        (customer_id,),
    ):
        held += int(deposit_balance(store, int(rental["rental_id"]))["custody_remaining_cents"])
    for row in store.fetch_all(
        "SELECT note, amount_cents FROM payments "
        "WHERE customer_id = ? AND rental_id IS NULL AND kind = 'refund'",
        (customer_id,),
    ):
        if is_deposit_refund(row["note"]):
            held -= int(row["amount_cents"])
    return held


def checkout_deposit_position(store: Store, reservation_id: int) -> dict[str, Any]:
    """Agreed deposit, paid on account, and what the counter still owes.

    The agreed figure is the instalment plan total when a plan exists,
    else the booking deposit. ``counter_due_cents`` is the only figure
    a checkout form may prefill: a plan of 100.00 paid in full suggests
    0 at the counter, so held stays 100.00 instead of doubling to
    200.00. Taking more than the agreed total needs confirmation.
    """
    from kitward import deposit_instalments

    row = store.fetch_one("SELECT deposit_cents FROM reservations WHERE id = ?", (reservation_id,))
    booking_deposit = int(row["deposit_cents"]) if row is not None else 0
    plan = deposit_instalments.checkout_position(store, reservation_id)
    if plan is None:
        agreed, paid = booking_deposit, 0
    else:
        agreed, paid = plan
    return {
        "reservation_id": reservation_id,
        "booking_deposit_cents": booking_deposit,
        "agreed_cents": agreed,
        "paid_on_account_cents": paid,
        "counter_due_cents": max(agreed - paid, 0),
        "has_plan": plan is not None,
    }
