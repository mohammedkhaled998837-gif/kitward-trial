"""Swapping a broken asset mid-rental without closing the rental.

The asset out on an ``out`` rental is replaced by an equivalent asset
(same category) for the rest of the window. The reservation line moves
to the replacement at the replacement's current daily rate and deposit
snapshot, so late charges, availability and the return all read the
asset the customer actually holds; the swap itself is recorded in
``rental_swaps`` so the original asset's part in the rental is not
rewritten away.

Money is explicit and in cents. The rate adjustment reprices the
remaining billable days (swap instant to due instant, standard grace)
under the reservation's stored pricing rule -- customer and
long-rental discounts and weekend uplift included, so a 10% customer
discount credits 90.00, not 100.00, on a 20.00/day difference over
five days -- posted as one ``rental`` charge, negative when the
replacement is cheaper. A dearer replacement never raises the agreed
price by itself (the breakdown was not the customer's fault): the
adjustment is 0 and the line keeps the agreed rate unless the
operator explicitly passes ``charge_dearer``. The deposit snapshot moves to the replacement's
deposit and the required difference is reported; custody money only
moves when the operator states it: a positive ``deposit_delta_cents``
is extra deposit taken now, a negative one is deposit handed back now,
capped at what is still refundable. Nothing about the deposit is
guessed from the snapshot.

The broken asset never quietly returns to the shelf: it goes to
``maintenance`` status with an in-progress breakdown order, and only
the ordinary maintenance completion flow frees it. The replacement must
be free for the whole remaining window -- status, other rentals,
bookings, maintenance and transfers are checked under the write lock,
and a clash refuses the swap whole, leaving line, charges, deposit and
audit untouched.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Any

from kitward.blocks import asset_by_code
from kitward.deposit_balance import deposit_balance
from kitward.errors import ConflictError, EnvironmentError_, StateError, ValidationError
from kitward.extensions_conflicts import conflicts as _conflicts
from kitward.ledger import insert_charge, insert_payment, rental_row, reservation_lines
from kitward.ledger_rows import insert_payment_row
from kitward.money import format_money
from kitward.pricing import GRACE, PricingRule, priced_segment_cents
from kitward.store import Store, utc_now
from kitward.timeparse import billable_days, format_instant, parse_instant
from kitward.validation import optional_text, require_actor, require_int

__all__ = ["swap_asset"]

_MAX_STORED_INT = 2**63 - 1


def _stored_int(row: dict[str, Any], field: str, *, what: str) -> int:
    """A stored integer, or a read error -- corrupt data is not ``0``."""
    value = row.get(field)
    if isinstance(value, bool) or not isinstance(value, int):
        raise EnvironmentError_(
            f"{what} {field} could not be read as a whole number; "
            "the record is unreadable, not empty",
            code="swap_read_failed",
        )
    return value


def _checked_swap_time(swapped_at: datetime) -> datetime:
    if not isinstance(swapped_at, datetime) or swapped_at.tzinfo is None:
        raise ValidationError(
            "swapped_at must be an aware datetime with an explicit offset", code="bad_time"
        )
    return parse_instant(format_instant(swapped_at), field="swapped_at")


def swap_asset(
    store: Store,
    actor: str,
    rental_id: int,
    broken_asset_code: str,
    replacement_asset_code: str,
    swapped_at: datetime,
    *,
    deposit_delta_cents: int = 0,
    note: str = "",
    charge_dearer: bool = False,
) -> dict[str, Any]:
    """Replace one asset on an out rental; see the module docstring.

    Returns the rental row plus a ``swap`` summary naming both assets,
    the remaining days, the exact rate adjustment and charge row, the
    deposit snapshot/required/custody movements, and the breakdown
    maintenance order opened for the broken asset.
    """
    checked_actor = require_actor(actor)
    checked_id = require_int(rental_id, field="rental_id", minimum=1, maximum=_MAX_STORED_INT)
    checked_at = _checked_swap_time(swapped_at)
    if isinstance(deposit_delta_cents, bool) or not isinstance(deposit_delta_cents, int):
        raise ValidationError("deposit_delta_cents must be integer cents", code="bad_money")
    if abs(deposit_delta_cents) > 10**14:
        raise ValidationError(
            f"deposit_delta_cents must be at most {format_money(10**14)}", code="bad_money"
        )
    cleaned_note = optional_text(note, field="note")
    try:
        with store.transaction():
            return _swap(
                store,
                checked_actor,
                checked_id,
                broken_asset_code,
                replacement_asset_code,
                checked_at,
                deposit_delta_cents,
                cleaned_note,
                bool(charge_dearer),
            )
    except sqlite3.Error as exc:
        raise EnvironmentError_(
            f"the swap could not be read or written: {exc}; nothing was swapped",
            code="swap_read_failed",
        ) from exc


def _swap(
    store: Store,
    actor: str,
    rental_id: int,
    broken_asset_code: str,
    replacement_asset_code: str,
    swapped_at: datetime,
    deposit_delta_cents: int,
    note: str,
    charge_dearer: bool,
) -> dict[str, Any]:
    rental = rental_row(store, rental_id)
    if rental["status"] != "out":
        raise StateError(
            f"rental {rental_id} is {rental['status']}, not out; its assets cannot be swapped",
            code="not_out",
        )
    checked_out_at = parse_instant(str(rental["checked_out_at"]), field="checked_out_at")
    due_at = parse_instant(str(rental["due_at"]), field="due_at")
    if swapped_at < checked_out_at:
        raise ValidationError(
            f"swapped_at {format_instant(swapped_at)} is before checkout "
            f"{rental['checked_out_at']}",
            code="swap_before_checkout",
        )
    if swapped_at >= due_at:
        raise ValidationError(
            f"swapped_at {format_instant(swapped_at)} is not before the due instant "
            f"{rental['due_at']}; an overdue rental is returned or extended first, "
            "so late days are never repriced by a swap",
            code="swap_after_due",
        )
    broken = asset_by_code(store, broken_asset_code)
    replacement = asset_by_code(store, replacement_asset_code)
    if int(broken["id"]) == int(replacement["id"]):
        raise ValidationError(
            "the replacement must be a different asset from the broken one", code="same_asset"
        )
    lines = reservation_lines(store, int(rental["reservation_id"]))
    line = next((row for row in lines if int(row["asset_id"]) == int(broken["id"])), None)
    if line is None:
        raise StateError(
            f"asset {broken['code']!r} is not on rental {rental_id}; "
            f"it holds {', '.join(str(row['asset_code']) for row in lines) or 'no assets'}",
            code="asset_not_on_rental",
        )
    if store.fetch_one(
        "SELECT id FROM rental_line_returns WHERE rental_id = ? AND asset_id = ?",
        (rental_id, broken["id"]),
    ):
        # Already brought back line by line: swapping it would move the
        # line to the replacement while its return row names an asset
        # no longer on the rental, corrupting deposit shares.
        raise StateError(
            f"asset {broken['code']!r} was already returned on rental {rental_id}; "
            "only an asset still out can be swapped",
            code="already_returned",
        )
    if any(int(row["asset_id"]) == int(replacement["id"]) for row in lines):
        raise StateError(
            f"asset {replacement['code']!r} is already on rental {rental_id}",
            code="asset_already_on_rental",
        )
    if int(replacement["category_id"]) != int(broken["category_id"]):
        raise ValidationError(
            f"replacement {replacement['code']!r} is not in the same category as "
            f"{broken['code']!r}; a swap replaces like with like",
            code="category_mismatch",
        )
    if broken["status"] != "available":
        raise StateError(
            f"asset {broken['code']!r} is {broken['status']}, not out on hire as recorded; "
            "resolve its status before swapping it",
            code="asset_unavailable",
        )
    swap_text = format_instant(swapped_at)
    due_text = format_instant(due_at)
    clashes = _conflicts(
        store,
        rental,
        [{"asset_id": replacement["id"], "asset_code": replacement["code"]}],
        swap_text,
        due_text,
    )
    if clashes:
        raise ConflictError(
            f"rental {rental_id} cannot swap in {replacement['code']!r}: {clashes[0]['reason']}",
            code="booking_conflict",
        )
    old_rate = _stored_int(line, "daily_rate_cents", what="reservation line")
    old_deposit = _stored_int(line, "deposit_cents", what="reservation line")
    new_rate = _stored_int(replacement, "daily_rate_cents", what="replacement asset")
    new_deposit = _stored_int(replacement, "deposit_cents", what="replacement asset")
    remaining_days = billable_days(swapped_at, due_at, grace=GRACE)
    reservation = store.fetch_one(
        "SELECT starts_at, ends_at, quoted_cents, pricing_weekend_uplift_percent, "
        "pricing_long_threshold_days, pricing_long_discount_percent, "
        "pricing_customer_discount_percent, pricing_weekend_days, "
        "pricing_weekend_timezone FROM reservations WHERE id = ?",
        (rental["reservation_id"],),
    )
    if reservation is None:
        raise EnvironmentError_(
            f"reservation {rental['reservation_id']} could not be read; nothing was swapped",
            code="swap_read_failed",
        )
    rule = PricingRule(
        weekend_uplift_percent=_stored_int(
            reservation, "pricing_weekend_uplift_percent", what="reservation"
        ),
        long_rental_threshold_days=reservation["pricing_long_threshold_days"],
        long_rental_discount_percent=_stored_int(
            reservation, "pricing_long_discount_percent", what="reservation"
        ),
        customer_discount_percent=_stored_int(
            reservation, "pricing_customer_discount_percent", what="reservation"
        ),
        weekend_days=tuple(int(day) for day in str(reservation["pricing_weekend_days"]).split(","))
        if reservation["pricing_weekend_days"]
        else None,
        weekend_timezone=reservation["pricing_weekend_timezone"],
    )
    original_days = billable_days(
        parse_instant(str(reservation["starts_at"]), field="starts_at"),
        parse_instant(str(reservation["ends_at"]), field="ends_at"),
        grace=GRACE,
    )
    long_earned = (
        rule.long_rental_threshold_days is not None
        and original_days >= rule.long_rental_threshold_days
    )
    priced_old = priced_segment_cents(
        swapped_at, remaining_days, old_rate, rule, long_discount_earned=long_earned
    )
    priced_new = priced_segment_cents(
        swapped_at, remaining_days, new_rate, rule, long_discount_earned=long_earned
    )
    rate_adjustment = priced_new - priced_old
    if (
        rule.weekend_uplift_percent == 0
        and rule.long_rental_discount_percent == 0
        and rule.customer_discount_percent == 0
    ):
        # Reservation priced before the rule was stored: if its quote
        # differs from the plain window total, scale the difference by
        # the same ratio the quote bore to plain, rather than charging
        # the full daily difference the customer never agreed to.
        plain_total = original_days * sum(
            _stored_int(row, "daily_rate_cents", what="reservation line") for row in lines
        )
        quoted = _stored_int(reservation, "quoted_cents", what="reservation")
        if plain_total > 0 and quoted != plain_total:
            numerator = rate_adjustment * quoted
            rate_adjustment = (
                (2 * numerator + plain_total) // (2 * plain_total)
                if numerator >= 0
                else -((2 * -numerator + plain_total) // (2 * plain_total))
            )
    dearer_not_charged = new_rate > old_rate and not charge_dearer
    if dearer_not_charged:
        rate_adjustment = 0
    if abs(rate_adjustment) > 10**14:
        raise ValidationError(
            f"rate adjustment must be at most {format_money(10**14)}", code="bad_money"
        )
    deposit_required_delta = new_deposit - old_deposit
    held = _stored_int(rental, "deposit_held_cents", what="rental")
    if deposit_delta_cents < 0:
        refundable = deposit_balance(store, rental_id)["remaining_cents"]
        if -deposit_delta_cents > refundable:
            raise ConflictError(
                f"releasing {format_money(-deposit_delta_cents)} would exceed the deposit "
                f"still held ({format_money(refundable)} of {format_money(held)} held)",
                code="deposit_exceeded",
            )

    charge = None
    if rate_adjustment != 0:
        charge = insert_charge(
            store,
            rental_id,
            "rental",
            rate_adjustment,
            f"swap {broken['code']} to {replacement['code']}: {remaining_days} remaining "
            f"day(s) repriced under the reservation pricing rule "
            f"({format_money(old_rate)} to {format_money(new_rate)} per day)",
        )
    deposit_payment = None
    if deposit_delta_cents > 0:
        deposit_payment = insert_payment(
            store,
            int(rental["customer_id"]),
            rental_id,
            "deposit",
            deposit_delta_cents,
            "",
            f"extra deposit held on swap to {replacement['code']}",
        )
        store.connection.execute(
            "UPDATE rentals SET deposit_held_cents = deposit_held_cents + ? WHERE id = ?",
            (deposit_delta_cents, rental_id),
        )
    elif deposit_delta_cents < 0:
        deposit_payment = insert_payment_row(
            store,
            int(rental["customer_id"]),
            rental_id,
            "refund",
            -deposit_delta_cents,
            "",
            f"deposit refund: released on swap to {replacement['code']}",
        )
    store.connection.execute(
        "UPDATE reservation_lines SET asset_id = ?, daily_rate_cents = ?, deposit_cents = ? "
        "WHERE reservation_id = ? AND asset_id = ?",
        (
            replacement["id"],
            old_rate if dearer_not_charged else new_rate,
            new_deposit,
            rental["reservation_id"],
            broken["id"],
        ),
    )
    cursor = store.connection.execute(
        "INSERT INTO maintenance_orders"
        "(asset_id, kind, starts_at, ends_at, status, cost_cents, note, created_at) "
        "VALUES (?, 'breakdown', ?, ?, 'in_progress', 0, ?, ?)",
        (
            broken["id"],
            swap_text,
            due_text,
            note or f"broke down on rental {rental_id}; swapped for {replacement['code']}",
            format_instant(utc_now()),
        ),
    )
    maintenance_order_id = int(cursor.lastrowid or 0)
    store.connection.execute(
        "UPDATE assets SET status = 'maintenance' WHERE id = ?", (broken["id"],)
    )
    cursor = store.connection.execute(
        "INSERT INTO rental_swaps(rental_id, broken_asset_id, replacement_asset_id, "
        "swapped_at, remaining_days, old_daily_rate_cents, new_daily_rate_cents, "
        "rate_adjustment_cents, deposit_required_delta_cents, deposit_delta_cents, "
        "maintenance_order_id, note, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            rental_id,
            broken["id"],
            replacement["id"],
            swap_text,
            remaining_days,
            old_rate,
            new_rate,
            rate_adjustment,
            deposit_required_delta,
            deposit_delta_cents,
            maintenance_order_id,
            note,
            format_instant(utc_now()),
        ),
    )
    swap_id = int(cursor.lastrowid or 0)
    store.audit(
        actor,
        "rental.swap",
        "rental",
        rental_id,
        f"{broken['code']} to {replacement['code']} at {swap_text}, "
        f"{remaining_days} remaining day(s), rate adjustment {rate_adjustment} cents"
        f"{' (dearer replacement not charged)' if dearer_not_charged else ''}, "
        f"deposit required delta {deposit_required_delta} cents, "
        f"deposit custody delta {deposit_delta_cents} cents, "
        f"maintenance order {maintenance_order_id}",
    )
    result = rental_row(store, rental_id)
    result["swap"] = {
        "id": swap_id,
        "rental_id": rental_id,
        "broken_asset_code": broken["code"],
        "replacement_asset_code": replacement["code"],
        "swapped_at": swap_text,
        "remaining_days": remaining_days,
        "old_daily_rate_cents": old_rate,
        "new_daily_rate_cents": new_rate,
        "rate_adjustment_cents": rate_adjustment,
        "charge_dearer": charge_dearer,
        "dearer_not_charged": dearer_not_charged,
        "priced_old_remaining_cents": priced_old,
        "priced_new_remaining_cents": priced_new,
        "charge": charge,
        "old_deposit_cents": old_deposit,
        "new_deposit_cents": new_deposit,
        "deposit_required_delta_cents": deposit_required_delta,
        "deposit_delta_cents": deposit_delta_cents,
        "deposit_payment": deposit_payment,
        "deposit_held_cents": int(result["deposit_held_cents"]),
        "maintenance_order_id": maintenance_order_id,
        "broken_asset_status": "maintenance",
    }
    return result
