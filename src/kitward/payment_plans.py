"""Payment plans for outstanding customer balances.

A plan is a computed agreement, not a stored record: there is no plan
table. :func:`create_plan` reads the customer's current balance, splits
it into exact-cent instalments, writes one audit row recording the
agreement, and returns the schedule for the caller to keep (print it,
send it, file it). Instalments are then paid through
:func:`record_instalment`, which posts an ordinary ledger payment whose
note starts with :data:`PAYMENT_PLAN_MARKER`. :func:`plan_status`
re-derives progress from those marker payments against a schedule the
caller supplies.

Limits of the no-table design, stated plainly:

- The schedule is a snapshot of the balance at creation. New charges,
  refunds or writeoffs afterwards change the real balance but not the
  schedule, so status reports both and the caller must re-agree a plan
  when they drift apart.
- The marker is a convention, not a proof. A payment recorded through
  the general ledger path with the same note prefix would be counted as
  a plan instalment, and one plan per customer is assumed: marker
  payments are summed together, so two concurrent plans for one
  customer cannot be told apart.
- Nothing enforces the schedule. Arrears are reported, never chased,
  and paying early, late or in different amounts is accepted as long as
  the customer's outstanding balance covers the payment.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward import ledger
from kitward.errors import ConflictError, NotFoundError, StateError, ValidationError
from kitward.money import format_money
from kitward.payment_plans_schedule import checked_schedule as _checked_schedule
from kitward.payment_plans_schedule import plan_schedule
from kitward.payment_plans_schedule import require_instant as _require_instant
from kitward.store import Store, utc_now
from kitward.timeparse import format_instant
from kitward.validation import optional_text, require_actor, require_code

__all__ = [
    "PAYMENT_PLAN_MARKER",
    "create_plan",
    "plan_schedule",
    "plan_status",
    "record_instalment",
]

# Instalment payments carry this note prefix; see the module docstring.
PAYMENT_PLAN_MARKER = "payment plan instalment"


def _customer_id(store: Store, customer_code: str) -> tuple[int, str]:
    code = require_code(customer_code, field="customer_code")
    row = store.fetch_one("SELECT id, code FROM customers WHERE code = ?", (code,))
    if row is None:
        raise NotFoundError(f"customer {code!r} does not exist", code="not_found")
    return int(row["id"]), str(row["code"])


def create_plan(
    store: Store,
    actor: str,
    customer_code: str,
    instalments: int,
    first_due: datetime,
    interval_days: int = 30,
    note: str = "",
) -> dict[str, Any]:
    """Agree a payment plan over the customer's current balance.

    Only the audit row is stored; the returned schedule is the
    agreement itself and the caller keeps it. A customer who owes
    nothing (or is in credit) has nothing to plan, and that is refused
    rather than producing an empty schedule.
    """
    actor = require_actor(actor)
    note = optional_text(note, field="note")
    with store.transaction():
        customer_id, customer_code = _customer_id(store, customer_code)
        balance = ledger.balance_for_customer_id(store, customer_id)
        if balance <= 0:
            raise StateError(
                f"customer {customer_code!r} owes {format_money(balance)}; "
                "there is no outstanding balance to plan",
                code="nothing_owed",
            )
        schedule = plan_schedule(balance, instalments, first_due, interval_days)
        detail = (
            f"balance {balance} instalments {instalments} "
            f"interval_days {interval_days} first_due {schedule[0]['due_at']}"
        )
        if note:
            detail = f"{detail} note {note}"
        store.audit(actor, "payment_plan.create", "customer", customer_id, detail)
    return {
        "customer_code": customer_code,
        "balance_cents": balance,
        "total_cents": balance,
        "instalment_count": instalments,
        "interval_days": interval_days,
        "first_due_at": schedule[0]["due_at"],
        "schedule": schedule,
    }


def _plan_paid_cents(store: Store, customer_id: int, as_of: datetime | None = None) -> int:
    """Marker payments for one customer, optionally only those by ``as_of``."""
    if as_of is None:
        row = store.fetch_one(
            "SELECT COALESCE(SUM(amount_cents), 0) AS total FROM payments "
            "WHERE customer_id = ? AND kind = 'payment' AND lower(note) LIKE ?",
            (customer_id, PAYMENT_PLAN_MARKER + "%"),
        )
    else:
        row = store.fetch_one(
            "SELECT COALESCE(SUM(amount_cents), 0) AS total FROM payments "
            "WHERE customer_id = ? AND kind = 'payment' AND lower(note) LIKE ? "
            "AND created_at <= ?",
            (customer_id, PAYMENT_PLAN_MARKER + "%", format_instant(as_of)),
        )
    assert row is not None  # aggregate always returns a row
    return int(row["total"])


def record_instalment(
    store: Store,
    actor: str,
    customer_code: str,
    amount_cents: int,
    method: str = "",
    note: str = "",
) -> dict[str, Any]:
    """Record one plan instalment as a marker ledger payment.

    The amount is the caller's choice — early, late and part payments
    are all accepted — but it may not exceed what the customer
    currently owes, so a plan payment can never push the balance into
    credit. The check and the payment share one transaction.
    """
    actor = require_actor(actor)
    if (
        isinstance(amount_cents, bool)
        or not isinstance(amount_cents, int)
        or not 1 <= amount_cents <= ledger.MAX_AMOUNT_CENTS
    ):
        raise ValidationError("amount_cents must be positive integer cents", code="bad_money")
    note = optional_text(note, field="note", max_length=400)
    marker_note = PAYMENT_PLAN_MARKER + (f": {note}" if note else "")
    with store.transaction():
        customer_id, customer_code = _customer_id(store, customer_code)
        balance = ledger.balance_for_customer_id(store, customer_id)
        if balance <= 0:
            raise StateError(
                f"customer {customer_code!r} owes {format_money(balance)}; "
                "there is no outstanding balance to pay against",
                code="nothing_owed",
            )
        if amount_cents > balance:
            raise ConflictError(
                f"instalment {format_money(amount_cents)} exceeds the outstanding "
                f"balance {format_money(balance)}",
                code="exceeds_balance",
            )
        payment = ledger.record_payment(
            store, actor, customer_code, amount_cents, method=method, note=marker_note
        )
        payment["balance_after_cents"] = balance - amount_cents
        payment["plan_paid_cents"] = _plan_paid_cents(store, customer_id)
        return payment


def plan_status(
    store: Store,
    customer_code: str,
    schedule: list[dict[str, Any]],
    as_of: datetime | None = None,
) -> dict[str, Any]:
    """Progress against a schedule: paid, due, arrears and what is next.

    Paid is the sum of marker instalment payments recorded by
    ``as_of``; due is the sum of instalments whose date has arrived.
    Arrears are due-but-unpaid, never negative. The customer's live
    ledger balance is reported alongside, because the schedule is a
    snapshot and the two can drift (see the module docstring).
    """
    checked = _checked_schedule(schedule)
    moment = utc_now() if as_of is None else _require_instant(as_of, field="as_of")
    customer_id, customer_code = _customer_id(store, customer_code)
    paid = _plan_paid_cents(store, customer_id, as_of=moment)
    total = sum(amount for _due, amount in checked)
    due_cents = sum(amount for due, amount in checked if due <= moment)
    arrears = max(due_cents - paid, 0)
    remaining = max(total - paid, 0)
    if paid >= total:
        status = "complete"
    elif arrears > 0:
        status = "in_arrears"
    else:
        status = "on_track"

    instalments: list[dict[str, Any]] = []
    allocated = paid
    cumulative = 0
    next_due: dict[str, Any] | None = None
    for index, (due, amount) in enumerate(checked):
        cumulative += amount
        settled = min(allocated, amount)
        allocated -= settled
        outstanding = amount - settled
        if outstanding == 0:
            state = "paid"
        elif due <= moment:
            state = "overdue"
        elif settled > 0:
            state = "partial"
        else:
            state = "upcoming"
        entry = {
            "number": index + 1,
            "due_at": format_instant(due),
            "amount_cents": amount,
            "cumulative_cents": cumulative,
            "paid_cents": settled,
            "outstanding_cents": outstanding,
            "state": state,
        }
        instalments.append(entry)
        if next_due is None and outstanding > 0:
            next_due = {
                "number": index + 1,
                "due_at": entry["due_at"],
                "amount_cents": amount,
                "outstanding_cents": outstanding,
            }
    return {
        "customer_code": customer_code,
        "as_of": format_instant(moment),
        "status": status,
        "total_cents": total,
        "paid_cents": paid,
        "due_cents": due_cents,
        "arrears_cents": arrears,
        "remaining_cents": remaining,
        "overpaid_cents": max(paid - total, 0),
        "balance_cents": ledger.balance_for_customer_id(store, customer_id),
        "next_due": next_due,
        "instalments": instalments,
    }
