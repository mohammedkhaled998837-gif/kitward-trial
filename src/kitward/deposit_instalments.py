"""Deposit instalments paid before checkout.

A customer may agree to build up a reservation's deposit in instalments
before pickup. The plan and every payment against it are stored
(migration 11), because the money is real cash in the till days before
any rental exists.

Custody is deliberately not blurred: money paid against a plan is
*on account towards the deposit*, not deposit held. It does not touch
the ledger balance (it settles no charge) and it is not refundable
through ``refund_deposit`` (there is no rental yet). At checkout the
paid instalments convert into deposit held, together with any further
deposit taken at the counter; the rental's ``deposit_held_cents`` is
that total, and only the counter part is written as a fresh ``deposit``
payment row, so cash received earlier is never counted twice.

The checkout rule is stated plainly: a reservation with a deposit plan
cannot check out until instalments paid plus deposit taken at the
counter reach the plan total. The refusal names the shortfall, so the
counter can collect exactly that instead of guessing.

Limits: one plan per reservation; overpaying a plan is refused (pay the
remainder at the counter as ordinary deposit if it must move early);
cancelling a reservation does not refund plan payments automatically —
the status keeps showing the on-account total so the shop can hand it
back deliberately, through :func:`settle_cancelled_plan`, capped at
what was actually paid. A cancelled plan has no arrears: nothing is
due on a booking that will never go out.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from kitward.errors import (
    ConflictError,
    EnvironmentError_,
    NotFoundError,
    StateError,
    ValidationError,
)
from kitward.money import format_money
from kitward.payment_plans_schedule import plan_schedule, require_instant
from kitward.store import Store, utc_now
from kitward.timeparse import format_instant, parse_instant
from kitward.validation import optional_text, require_actor

__all__ = [
    "checkout_position",
    "create_plan",
    "plan_status",
    "record_payment",
    "settle_cancelled_plan",
]

_READ_FAILED = "deposit instalment records could not be read; this is not an empty plan"


def _checked_id(value: int, *, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValidationError(f"{field} must be a positive whole number", code="bad_int")
    return value


def _checked_amount(value: int, *, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValidationError(f"{field} must be positive integer cents", code="bad_money")
    return value


def _reservation(store: Store, reservation_id: int) -> dict[str, Any]:
    row = store.fetch_one(
        "SELECT r.*, c.code AS customer_code FROM reservations r "
        "JOIN customers c ON c.id = r.customer_id WHERE r.id = ?",
        (reservation_id,),
    )
    if row is None:
        raise NotFoundError(f"reservation {reservation_id} does not exist", code="not_found")
    return row


def _plan_row(store: Store, reservation_id: int) -> dict[str, Any] | None:
    try:
        return store.fetch_one(
            "SELECT * FROM deposit_instalment_plans WHERE reservation_id = ?",
            (reservation_id,),
        )
    except sqlite3.Error as exc:
        raise EnvironmentError_(_READ_FAILED, code="deposit_plan_read_failed") from exc


def _schedule_rows(store: Store, plan_id: int) -> list[dict[str, Any]]:
    try:
        return store.fetch_all(
            "SELECT * FROM deposit_instalments WHERE plan_id = ? ORDER BY number",
            (plan_id,),
        )
    except sqlite3.Error as exc:
        raise EnvironmentError_(_READ_FAILED, code="deposit_plan_read_failed") from exc


def _payment_rows(store: Store, plan_id: int) -> list[dict[str, Any]]:
    try:
        return store.fetch_all(
            "SELECT * FROM deposit_instalment_payments WHERE plan_id = ? ORDER BY id",
            (plan_id,),
        )
    except sqlite3.Error as exc:
        raise EnvironmentError_(_READ_FAILED, code="deposit_plan_read_failed") from exc


def _validated(
    plan: dict[str, Any], schedule: list[dict[str, Any]], payments: list[dict[str, Any]]
) -> tuple[int, list[tuple[datetime, int]], int]:
    """(total, [(due, amount)], paid) with corrupt rows refused as read errors."""
    try:
        total = int(plan["total_cents"])
        entries = [
            (parse_instant(str(row["due_at"]), field="due_at"), int(row["amount_cents"]))
            for row in schedule
        ]
        paid = sum(int(row["amount_cents"]) for row in payments)
        for row in payments:
            parse_instant(str(row["paid_at"]), field="paid_at")
    except (KeyError, TypeError, ValueError, ValidationError) as exc:
        raise EnvironmentError_(_READ_FAILED, code="deposit_plan_read_failed") from exc
    if (
        total < 1
        or not entries
        or any(amount < 1 for _due, amount in entries)
        or sum(amount for _due, amount in entries) != total
        or paid < 0
        or paid > total
        or any(int(row["amount_cents"]) < 1 for row in payments)
    ):
        raise EnvironmentError_(_READ_FAILED, code="deposit_plan_read_failed")
    return total, entries, paid


def checkout_position(store: Store, reservation_id: int) -> tuple[int, int] | None:
    """(plan total, paid on account) for a reservation, or None without a plan."""
    plan = _plan_row(store, reservation_id)
    if plan is None:
        return None
    total, _entries, paid = _validated(
        plan, _schedule_rows(store, int(plan["id"])), _payment_rows(store, int(plan["id"]))
    )
    return total, paid


def create_plan(
    store: Store,
    actor: str,
    reservation_id: int,
    instalments: int,
    first_due: datetime,
    interval_days: int = 30,
    total_cents: int | None = None,
    note: str = "",
) -> dict[str, Any]:
    """Agree a deposit instalment plan for a draft/confirmed reservation.

    The total defaults to the reservation's snapshotted deposit; an
    explicit total is allowed for a negotiated deposit, and checkout
    then enforces that total (see the module docstring).
    """
    actor = require_actor(actor)
    reservation_id = _checked_id(reservation_id, field="reservation_id")
    first_due = require_instant(first_due, field="first_due")
    note = optional_text(note, field="note")
    with store.transaction():
        reservation = _reservation(store, reservation_id)
        if reservation["status"] not in ("draft", "confirmed"):
            raise StateError(
                f"reservation {reservation_id} is {reservation['status']}; "
                "a deposit plan needs a draft or confirmed reservation",
                code="not_bookable",
            )
        if _plan_row(store, reservation_id) is not None:
            raise ConflictError(
                f"reservation {reservation_id} already has a deposit instalment plan",
                code="deposit_plan_exists",
            )
        total = (
            int(reservation["deposit_cents"])
            if total_cents is None
            else _checked_amount(total_cents, field="total_cents")
        )
        if total < 1:
            raise StateError(
                f"reservation {reservation_id} has no deposit to plan",
                code="nothing_owed",
            )
        schedule = plan_schedule(total, instalments, first_due, interval_days)
        cursor = store.connection.execute(
            "INSERT INTO deposit_instalment_plans"
            "(reservation_id, total_cents, note, created_at) VALUES (?, ?, ?, ?)",
            (reservation_id, total, note, format_instant(utc_now())),
        )
        plan_id = int(cursor.lastrowid or 0)
        for entry in schedule:
            store.connection.execute(
                "INSERT INTO deposit_instalments(plan_id, number, due_at, amount_cents) "
                "VALUES (?, ?, ?, ?)",
                (plan_id, entry["number"], entry["due_at"], entry["amount_cents"]),
            )
        store.audit(
            actor,
            "deposit_plan.create",
            "reservation",
            reservation_id,
            f"total {total} instalments {instalments} interval_days {interval_days}",
        )
    return plan_status(store, reservation_id)


def record_payment(
    store: Store,
    actor: str,
    reservation_id: int,
    amount_cents: int,
    method: str = "",
    note: str = "",
    paid_at: datetime | None = None,
) -> dict[str, Any]:
    """Record cash paid on account towards the deposit, before checkout.

    Part payments and early payments are accepted; paying past the plan
    total is refused, because the excess would be neither deposit held
    nor a ledger payment and would strand money between the two.
    """
    actor = require_actor(actor)
    reservation_id = _checked_id(reservation_id, field="reservation_id")
    amount_cents = _checked_amount(amount_cents, field="amount_cents")
    method = optional_text(method, field="method", max_length=60)
    note = optional_text(note, field="note")
    moment = utc_now() if paid_at is None else require_instant(paid_at, field="paid_at")
    with store.transaction():
        reservation = _reservation(store, reservation_id)
        if reservation["status"] not in ("draft", "confirmed"):
            raise StateError(
                f"reservation {reservation_id} is {reservation['status']}; "
                "deposit instalments are paid before checkout",
                code="not_bookable",
            )
        plan = _plan_row(store, reservation_id)
        if plan is None:
            raise NotFoundError(
                f"reservation {reservation_id} has no deposit instalment plan",
                code="not_found",
            )
        total, _entries, paid = _validated(
            plan, _schedule_rows(store, int(plan["id"])), _payment_rows(store, int(plan["id"]))
        )
        remaining = total - paid
        if amount_cents > remaining:
            raise ConflictError(
                f"instalment {format_money(amount_cents)} exceeds the "
                f"{format_money(remaining)} still to pay on the deposit plan",
                code="exceeds_deposit_plan",
            )
        store.connection.execute(
            "INSERT INTO deposit_instalment_payments"
            "(plan_id, amount_cents, method, note, paid_at, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                int(plan["id"]),
                amount_cents,
                method,
                note,
                format_instant(moment),
                format_instant(utc_now()),
            ),
        )
        store.audit(
            actor,
            "deposit_plan.pay",
            "reservation",
            reservation_id,
            f"amount {amount_cents} paid {paid + amount_cents} of {total}",
        )
    return plan_status(store, reservation_id, as_of=moment)


def _zone(store: Store, timezone_name: str | None) -> tuple[ZoneInfo, str]:
    name = timezone_name
    if name is None:
        try:
            row = store.fetch_one("SELECT timezone FROM shop_settings WHERE id = 1")
        except sqlite3.Error as exc:
            raise EnvironmentError_(_READ_FAILED, code="deposit_plan_read_failed") from exc
        name = str(row["timezone"]) if row is not None else "UTC"
    try:
        return ZoneInfo(name), name
    except (ZoneInfoNotFoundError, ValueError, KeyError) as exc:
        raise ValidationError(f"unknown timezone {name!r}", code="bad_timezone") from exc


_SETTLE_NOTE = "deposit plan settlement"


def _settled_cents(store: Store, reservation_id: int) -> int:
    """On-account money already handed back by a recorded settle command."""
    rows = store.fetch_all(
        "SELECT note, amount_cents FROM payments WHERE kind = 'refund' "
        "AND rental_id IS NULL AND note LIKE ?",
        (f"{_SETTLE_NOTE} reservation {reservation_id}%",),
    )
    return sum(int(row["amount_cents"]) for row in rows)


def settle_cancelled_plan(
    store: Store,
    actor: str,
    reservation_id: int,
    amount_cents: int,
    method: str = "",
    note: str = "",
) -> dict[str, Any]:
    """Hand back on-account instalment money after cancellation.

    An employee decision, never automatic: the amount is stated, the
    movement is a recorded refund payment plus an audit row, and the
    cap is what was actually paid on account less what earlier settle
    commands already returned (plan 100.00, paid 40.00: at most
    40.00 can ever come back).
    """
    actor = require_actor(actor)
    reservation_id = _checked_id(reservation_id, field="reservation_id")
    amount_cents = _checked_amount(amount_cents, field="amount_cents")
    method = optional_text(method, field="method", max_length=60)
    note = optional_text(note, field="note")
    with store.transaction():
        reservation = _reservation(store, reservation_id)
        if reservation["status"] not in ("cancelled", "expired"):
            raise StateError(
                f"reservation {reservation_id} is {reservation['status']}; "
                "on-account deposit money is settled only after cancellation",
                code="not_cancelled",
            )
        plan = _plan_row(store, reservation_id)
        if plan is None:
            raise NotFoundError(
                f"reservation {reservation_id} has no deposit instalment plan",
                code="not_found",
            )
        _total, _entries, paid = _validated(
            plan,
            _schedule_rows(store, int(plan["id"])),
            _payment_rows(store, int(plan["id"])),
        )
        refundable = paid - _settled_cents(store, reservation_id)
        if amount_cents > refundable:
            raise ConflictError(
                f"settling {format_money(amount_cents)} exceeds the "
                f"{format_money(refundable)} paid on account and not yet "
                f"returned on cancelled reservation {reservation_id}",
                code="deposit_exceeded",
            )
        from kitward.ledger_rows import insert_payment_row

        insert_payment_row(
            store,
            int(reservation["customer_id"]),
            None,
            "refund",
            amount_cents,
            method,
            f"{_SETTLE_NOTE} reservation {reservation_id}" + (f": {note}" if note else ""),
        )
        store.audit(
            actor,
            "deposit_plan.settle",
            "reservation",
            reservation_id,
            f"amount {amount_cents} of {paid} paid on account",
        )
    return plan_status(store, reservation_id)


def plan_status(
    store: Store,
    reservation_id: int,
    as_of: datetime | None = None,
    timezone_name: str | None = None,
) -> dict[str, Any]:
    """Plan progress: schedule in the user's timezone, paid on account, remaining.

    ``paid_on_account_cents`` is money towards the deposit, explicitly
    not deposit held; ``remaining_before_checkout_cents`` is what the
    counter must still collect (in instalments or at checkout) before
    the equipment can go out.
    """
    reservation_id = _checked_id(reservation_id, field="reservation_id")
    moment = utc_now() if as_of is None else require_instant(as_of, field="as_of")
    zone, zone_name = _zone(store, timezone_name)
    reservation = _reservation(store, reservation_id)
    plan = _plan_row(store, reservation_id)
    if plan is None:
        raise NotFoundError(
            f"reservation {reservation_id} has no deposit instalment plan",
            code="not_found",
        )
    payments = _payment_rows(store, int(plan["id"]))
    total, entries, paid = _validated(plan, _schedule_rows(store, int(plan["id"])), payments)
    held = 0
    if reservation["status"] == "fulfilled":
        rental = store.fetch_one(
            "SELECT deposit_held_cents FROM rentals WHERE reservation_id = ?",
            (reservation_id,),
        )
        held = int(rental["deposit_held_cents"]) if rental is not None else 0
    # Counter completion at checkout settles the plan just as surely as
    # paying every instalment: the held total already includes both the
    # on-account money and the counter part, so only the excess of held
    # over paid-on-account is counter money, capped at what was left.
    # Without this the last instalment still showed as outstanding
    # after the customer had completed it at the counter.
    counter = min(max(held - paid, 0), total - paid)
    covered = paid + counter
    cancelled = reservation["status"] in ("cancelled", "expired")
    settled_back = _settled_cents(store, reservation_id)
    due_cents = sum(amount for due, amount in entries if due <= moment)
    # A cancelled booking will never go out: nothing is due on it, so
    # no arrears and nothing remaining before a checkout that cannot
    # happen. The paid-on-account money waits for a settle command.
    arrears = 0 if cancelled else max(due_cents - covered, 0)
    remaining = 0 if cancelled else total - covered
    if cancelled:
        status = "cancelled"
    else:
        status = "complete" if remaining == 0 else ("in_arrears" if arrears > 0 else "on_track")

    instalments: list[dict[str, Any]] = []
    allocated = paid
    counter_left = counter
    next_due: dict[str, Any] | None = None
    for index, (due, amount) in enumerate(entries):
        settled = min(allocated, amount)
        allocated -= settled
        counter_part = min(counter_left, amount - settled)
        counter_left -= counter_part
        settled += counter_part
        outstanding = amount - settled
        if outstanding == 0:
            state = "paid"
        elif cancelled:
            state = "cancelled"
        elif due <= moment:
            state = "overdue"
        elif settled > 0:
            state = "partial"
        else:
            state = "upcoming"
        entry = {
            "number": index + 1,
            "due_at": due.astimezone(zone).isoformat(),
            "amount_cents": amount,
            "paid_cents": settled,
            "counter_cents": counter_part,
            "outstanding_cents": outstanding,
            "state": state,
        }
        instalments.append(entry)
        if next_due is None and outstanding > 0:
            next_due = {
                "number": index + 1,
                "due_at": entry["due_at"],
                "outstanding_cents": outstanding,
            }
    return {
        "reservation_id": reservation_id,
        "customer_code": reservation["customer_code"],
        "reservation_status": reservation["status"],
        "timezone": zone_name,
        "as_of": moment.astimezone(zone).isoformat(),
        "status": status,
        "total_cents": total,
        "paid_on_account_cents": paid,
        "settled_cents": settled_back,
        "refundable_on_account_cents": max(paid - settled_back, 0) if cancelled else 0,
        "counter_paid_cents": counter,
        "deposit_held_cents": held,
        "due_cents": due_cents,
        "arrears_cents": arrears,
        "remaining_before_checkout_cents": remaining,
        "next_due": next_due,
        "instalments": instalments,
        "payments": [
            {
                "amount_cents": int(row["amount_cents"]),
                "method": row["method"],
                "note": row["note"],
                "paid_at": parse_instant(str(row["paid_at"]), field="paid_at")
                .astimezone(zone)
                .isoformat(),
            }
            for row in payments
        ],
    }
