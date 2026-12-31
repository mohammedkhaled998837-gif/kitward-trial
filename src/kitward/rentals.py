"""Checkout, return and listing for rentals.

A rental begins when a confirmed reservation is checked out: the quoted
amount becomes a ``rental`` charge, any deposit held is recorded as a
``deposit`` payment, and the reservation is marked fulfilled. Returning
the equipment adds late, damage and cleaning charges as applicable.

Charges, payments, balances, statements and deposit refunds live in
:mod:`kitward.ledger`; checkout and return write through its row
helpers so every charge and payment is inserted exactly one way. Money
is integer cents throughout.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward import damage_waiver, deposit_instalments
from kitward.authorized_pickup import require_pickup_for_checkout
from kitward.errors import ConflictError, StateError, ValidationError
from kitward.ledger import (
    balance_for_customer_id,
    insert_charge,
    insert_payment,
    rental_row,
    reservation_lines,
)
from kitward.ledger_rows import is_deposit_method
from kitward.money import format_money
from kitward.rentals_availability import require_assets_available as _require_assets_available
from kitward.rentals_availability import (
    require_early_checkout_clear as _require_early_checkout_clear,
)
from kitward.rentals_checks import LATE_GRACE, RENTAL_STATUSES
from kitward.rentals_checks import checked_id as _checked_id
from kitward.rentals_checks import checked_nonnegative_cents as _checked_nonnegative_cents
from kitward.rentals_checks import require_aware as _require_aware
from kitward.rentals_checks import reservation_row as _reservation_row
from kitward.store import Store, refuse_future_money_event, utc_now
from kitward.timeparse import format_instant, late_days, parse_instant
from kitward.turnaround import queue_returned_assets
from kitward.validation import MAX_ID as _MAX_STORED_INT
from kitward.validation import optional_text, require_actor

__all__ = ["LATE_GRACE", "RENTAL_STATUSES", "checkout", "list_rentals", "return_rental"]


def checkout(
    store: Store,
    actor: str,
    reservation_id: int,
    checked_out_at: datetime,
    deposit_held_cents: int = 0,
    pickup_name: str | None = None,
    pickup_timezone: str | None = None,
    deposit_excess_ok: bool = False,
    deposit_method: str = "",
) -> dict[str, Any]:
    """Check out a confirmed reservation, creating its rental and first charge.

    The quoted amount is charged immediately. A deposit held at the counter
    offsets the customer's projected balance for the credit-limit check,
    because that money is already in hand. ``deposit_method`` records how
    the counter deposit was taken (cash, card, ...), so the cash drawer
    can prove a cash deposit and exclude a card one; left blank it stays
    unrecorded, exactly as deposits taken before the field existed.
    """
    actor = require_actor(actor)
    reservation_id = _checked_id(reservation_id, field="reservation_id")
    checked_out_at = _require_aware(checked_out_at, field="checked_out_at")
    deposit_held_cents = _checked_nonnegative_cents(deposit_held_cents, field="deposit_held_cents")
    deposit_method = optional_text(deposit_method, field="deposit_method", max_length=60)
    if is_deposit_method(deposit_method):
        raise ValidationError(
            "deposit_method names how the counter deposit was taken "
            "(cash, card, ...); 'deposit' is the internal method for "
            "deposit kept against a balance",
            code="bad_choice",
        )
    refuse_future_money_event(store, checked_out_at, event="checkout")
    with store.transaction():
        reservation = _reservation_row(store, reservation_id)
        if reservation["status"] != "confirmed":
            raise StateError(
                f"reservation {reservation_id} is {reservation['status']}, not confirmed; "
                "only a confirmed reservation can be checked out",
                code="not_confirmed",
            )
        ends_at = parse_instant(str(reservation["ends_at"]), field="ends_at")
        if checked_out_at >= ends_at:
            raise ValidationError(
                f"checked_out_at {format_instant(checked_out_at)} is not before the "
                f"reservation end {reservation['ends_at']}",
                code="checkout_after_end",
            )
        if int(reservation["customer_blocked"]):
            raise StateError(
                f"customer {reservation['customer_code']!r} is blocked and cannot "
                "check out equipment",
                code="customer_blocked",
            )
        if not reservation_lines(store, reservation_id):
            # An imported reservation can carry no lines; charging its
            # quote would bill for equipment that does not exist.
            raise StateError(
                f"reservation {reservation_id} has no asset lines and cannot be checked out",
                code="empty_selection",
            )
        pickup = require_pickup_for_checkout(
            store,
            str(reservation["customer_code"]),
            pickup_name,
            at=checked_out_at,
            timezone=pickup_timezone,
        )
        _require_assets_available(store, reservation_id)
        starts_at = parse_instant(str(reservation["starts_at"]), field="starts_at")
        if checked_out_at < starts_at:
            _require_early_checkout_clear(store, reservation_id, reservation, checked_out_at)
        waiver = damage_waiver.stored_waiver(reservation)
        # Deposit instalments paid before checkout convert into deposit
        # held here; the counter part is what is taken today. A plan
        # short of its total blocks checkout with the exact shortfall.
        plan_position = deposit_instalments.checkout_position(store, reservation_id)
        instalments_paid = 0
        if plan_position is not None:
            plan_total, instalments_paid = plan_position
            if instalments_paid + deposit_held_cents < plan_total:
                shortfall = plan_total - instalments_paid - deposit_held_cents
                raise ConflictError(
                    f"deposit instalment plan for reservation {reservation_id} is "
                    f"{format_money(shortfall)} short of its {format_money(plan_total)} "
                    f"total ({format_money(instalments_paid)} paid on account, "
                    f"{format_money(deposit_held_cents)} at the counter); collect the "
                    "shortfall before checkout",
                    code="deposit_instalments_outstanding",
                )
        if plan_position is not None and not deposit_excess_ok:
            # Paid on account plus counter money may not pass the
            # agreed plan total unconfirmed: a plan paid in full
            # suggests 0 at the counter, and another full deposit
            # there would double the held money to twice the agreed.
            plan_total = plan_position[0]
            if instalments_paid + deposit_held_cents > plan_total:
                raise ConflictError(
                    f"deposit for reservation {reservation_id} would be "
                    f"{format_money(instalments_paid + deposit_held_cents)} held "
                    f"({format_money(instalments_paid)} paid on account, "
                    f"{format_money(deposit_held_cents)} at the counter), over "
                    f"the agreed {format_money(plan_total)}; collect only the "
                    f"{format_money(max(plan_total - instalments_paid, 0))} still "
                    "due, or confirm the excess deliberately",
                    code="deposit_exceeds_agreed",
                )
        held_total = instalments_paid + deposit_held_cents
        credit_limit = int(reservation["credit_limit_cents"])
        if credit_limit > 0:
            projected = (
                balance_for_customer_id(store, int(reservation["customer_id"]))
                + int(reservation["quoted_cents"])
                + waiver["fee_cents"]
                - held_total
            )
            if projected > credit_limit:
                raise ConflictError(
                    f"checkout would take customer {reservation['customer_code']!r} to "
                    f"{format_money(projected)}, over the credit limit of "
                    f"{format_money(credit_limit)}",
                    code="credit_limit",
                )
        cursor = store.connection.execute(
            "INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, "
            "status, deposit_held_cents, created_at) VALUES (?, ?, ?, NULL, 'out', ?, ?)",
            (
                reservation_id,
                format_instant(checked_out_at),
                str(reservation["ends_at"]),
                held_total,
                format_instant(utc_now()),
            ),
        )
        rental_id = int(cursor.lastrowid or 0)
        insert_charge(
            store,
            rental_id,
            "rental",
            int(reservation["quoted_cents"]),
            "quoted rental",
            event_at=checked_out_at,
        )
        if waiver["percent"]:
            insert_charge(
                store,
                rental_id,
                "other",
                waiver["fee_cents"],
                damage_waiver.terms(waiver["percent"], waiver["fee_cents"], waiver["cap_cents"]),
                event_at=checked_out_at,
            )
        if deposit_held_cents > 0:
            insert_payment(
                store,
                int(reservation["customer_id"]),
                rental_id,
                "deposit",
                deposit_held_cents,
                deposit_method,
                "deposit held at checkout",
                event_at=checked_out_at,
            )
        store.connection.execute(
            "UPDATE reservations SET status = 'fulfilled' WHERE id = ?", (reservation_id,)
        )
        store.audit(
            actor,
            "rental.checkout",
            "rental",
            rental_id,
            f"reservation {reservation_id} quoted {reservation['quoted_cents']} "
            f"deposit {held_total} instalments_paid {instalments_paid} "
            f"counter {deposit_held_cents} pickup {pickup['pickup_name']} "
            f"({pickup['reason']})",
        )
        result = {**rental_row(store, rental_id), "pickup": pickup}
        if plan_position is not None:
            result["deposit_instalments_paid_cents"] = instalments_paid
            result["deposit_counter_cents"] = deposit_held_cents
        return result


def return_rental(
    store: Store,
    actor: str,
    rental_id: int,
    returned_at: datetime,
    damage_cents: int = 0,
    cleaning_cents: int = 0,
    meter_hours: int | None = None,
    note: str = "",
) -> dict[str, Any]:
    """Return a rental that is out, adding late/damage/cleaning charges.

    Late days are counted past the due instant with a two-hour grace, and
    each late day costs the sum of the reservation lines' daily rates.
    A meter reading is accepted only for a single-asset rental, where it
    unambiguously belongs to that asset, and it must not go backwards.
    """
    actor = require_actor(actor)
    rental_id = _checked_id(rental_id, field="rental_id")
    returned_at = _require_aware(returned_at, field="returned_at")
    damage_cents = _checked_nonnegative_cents(damage_cents, field="damage_cents")
    cleaning_cents = _checked_nonnegative_cents(cleaning_cents, field="cleaning_cents")
    if meter_hours is not None and (
        isinstance(meter_hours, bool)
        or not isinstance(meter_hours, int)
        or not 0 <= meter_hours <= _MAX_STORED_INT
    ):
        raise ValidationError(
            "meter_hours must be a whole number in the stored range", code="bad_int"
        )
    # optional_text alone would silently default None to ""; the note is
    # a typed argument here, so non-text is refused, never defaulted.
    if not isinstance(note, str):
        raise ValidationError("note must be text", code="bad_text")
    note = optional_text(note, field="note")
    refuse_future_money_event(store, returned_at, event="return")
    with store.transaction():
        rental = rental_row(store, rental_id)
        if rental["status"] != "out":
            raise StateError(
                f"rental {rental_id} is {rental['status']}, not out; it cannot be returned",
                code="not_out",
            )
        checked_out_at = parse_instant(str(rental["checked_out_at"]), field="checked_out_at")
        if returned_at < checked_out_at:
            raise ValidationError(
                f"returned_at {format_instant(returned_at)} is before checkout "
                f"{rental['checked_out_at']}",
                code="return_before_checkout",
            )
        lines = reservation_lines(store, int(rental["reservation_id"]))
        # Lines already brought back one by one were priced then; this
        # final return covers only what is still out, so no line is
        # charged late twice.
        already_returned = {
            int(row["asset_id"])
            for row in store.fetch_all(
                "SELECT asset_id FROM rental_line_returns WHERE rental_id = ?", (rental_id,)
            )
        }
        lines = [line for line in lines if int(line["asset_id"]) not in already_returned]
        if not lines:
            raise StateError(
                f"rental {rental_id} has no assets still out; it cannot be returned", code="not_out"
            )
        if meter_hours is not None:
            if len(lines) != 1:
                raise ValidationError(
                    "meter_hours is only accepted for a rental with exactly one asset, "
                    f"this rental has {len(lines)}",
                    code="meter_needs_single_asset",
                )
            asset = store.fetch_one(
                "SELECT meter_hours FROM assets WHERE id = ?", (lines[0]["asset_id"],)
            )
            assert asset is not None
            if meter_hours < int(asset["meter_hours"]):
                raise ValidationError(
                    f"meter_hours {meter_hours} is below the asset's recorded "
                    f"{asset['meter_hours']}; meters do not go backwards",
                    code="meter_backwards",
                )
            store.connection.execute(
                "UPDATE assets SET meter_hours = ? WHERE id = ?",
                (meter_hours, lines[0]["asset_id"]),
            )
        due_at = parse_instant(str(rental["due_at"]), field="due_at")
        days_late = late_days(due_at, returned_at, grace=LATE_GRACE)
        charges_added: list[dict[str, Any]] = []
        if days_late > 0:
            daily_total = sum(int(line["daily_rate_cents"]) for line in lines)
            charges_added.append(
                insert_charge(
                    store,
                    rental_id,
                    "late",
                    days_late * daily_total,
                    f"{days_late} late day(s) at {format_money(daily_total)} per day",
                    event_at=returned_at,
                )
            )
        # Same waiver assessment as a partial return: the cap is once
        # per rental, and damage charged earlier spends it.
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
        store.connection.execute(
            "UPDATE rentals SET status = 'returned', returned_at = ? WHERE id = ?",
            (format_instant(returned_at), rental_id),
        )
        # Returned equipment goes through turnaround (cleaning and
        # inspection) before it can be booked or checked out again.
        turnaround_codes = queue_returned_assets(
            store, actor, rental_id, [int(line["asset_id"]) for line in lines], at=returned_at
        )
        store.audit(
            actor,
            "rental.return",
            "rental",
            rental_id,
            f"late_days {days_late} damage {damage_cents} "
            f"damage_charged {damage_charged} damage_waived {damage_waived} "
            f"cleaning {cleaning_cents}",
        )
        result = rental_row(store, rental_id)
        result["late_days"] = days_late
        result["damage_assessed_cents"] = damage_cents
        result["damage_charged_cents"] = damage_charged
        result["damage_waived_cents"] = damage_waived
        result["charges_added"] = charges_added
        result["turnaround_asset_codes"] = turnaround_codes
        return result


def list_rentals(
    store: Store, status: str | None = None, overdue_as_of: datetime | None = None
) -> list[dict[str, Any]]:
    """Rentals in due order, optionally filtered by status or overdue-ness.

    ``overdue_as_of`` keeps only rentals still out whose due instant is
    strictly before that moment.
    """
    # Hand-checked so an absurd value is refused typed instead of
    # crashing while the shared validator renders it into its message.
    if status is not None and status not in RENTAL_STATUSES:
        raise ValidationError(
            f"status must be one of {', '.join(RENTAL_STATUSES)}", code="bad_choice"
        )
    status_filter = status
    overdue_filter = (
        format_instant(_require_aware(overdue_as_of, field="overdue_as_of"))
        if overdue_as_of is not None
        else None
    )
    return store.fetch_all(
        "SELECT rt.*, r.customer_id AS customer_id, c.code AS customer_code "
        "FROM rentals rt "
        "JOIN reservations r ON r.id = rt.reservation_id "
        "JOIN customers c ON c.id = r.customer_id "
        "WHERE (? IS NULL OR rt.status = ?) "
        "AND (? IS NULL OR (rt.status = 'out' AND rt.due_at < ?)) "
        "ORDER BY rt.due_at, rt.id",
        (status_filter, status_filter, overdue_filter, overdue_filter),
    )
