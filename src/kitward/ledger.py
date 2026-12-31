"""Charges, payments, balances and statements for rentals.

Money is integer cents throughout. Deposits are held money, not revenue:
they are excluded from customer balances and from statement payment
totals, and they leave only through :func:`refund_deposit`. Deposit
refunds are stored as ``refund`` payments whose note starts with the
marker ``"deposit refund"``; that marker is how the refunded total is
recovered, and :func:`record_payment` refuses to write it so the marker
cannot be forged through the general payment path. A deposit refund is
custody money going back to its owner, not a settlement movement, so it
is excluded from balances and statement payment totals exactly like the
deposit itself; only ordinary refunds increase what a customer owes.

Keeping part of a deposit against the balance is
:func:`apply_deposit_to_balance`: one transaction writes the settlement
payment and the custody row together, so the held deposit and the
balance fall by the same amount and that part can never be refunded as
well. A payment recorded by hand with method ``"deposit"`` (the older
two-step way) is treated the same by :func:`refund_deposit`: it counts
as already applied, so refunding it again is refused by name instead of
handing the customer the same money twice, and :func:`record_payment`
caps it at the deposit still refundable so parts cannot apply more
custody than was ever held. Either way the applied part
no longer counts as still held. A payment correction (an ordinary
refund noted ``"payment correction"``, as the screen writes it) by
deposit, or with no method named, undoes recorded payments
deposit-first: the part that had been kept against the balance
returns to refundable custody, so correcting a deposit payment frees
it for refund instead of trapping it as held forever. A correction
paid by a real method (cash, card) hands that money back across the
counter instead, so the applied part stays spent; releasing it as
well would refund the same deposit twice.

Checkout and return live in :mod:`kitward.rentals`; they write their
charges and deposit payments through the row helpers here so every
charge and payment is inserted exactly one way.
"""

from __future__ import annotations

import shlex
from datetime import datetime
from typing import Any

from kitward.deposit_balance import APPLIED_CUSTODY_NOTE, applied_from_rows, deposit_balance
from kitward.errors import ConflictError, StateError, ValidationError
from kitward.ledger_rows import APPLIED_PAYMENT_NOTE as _APPLIED_PAYMENT_NOTE
from kitward.ledger_rows import (
    CHARGE_KINDS,
    MAX_AMOUNT_CENTS,
    PAYMENT_KINDS,
    balance_for_customer_id,
    customer_balance_detail,
    insert_charge,
    insert_payment,
    rental_row,
    rental_tax,
    require_storable_cents,
    reservation_lines,
)
from kitward.ledger_rows import DEPOSIT_REFUND_MARKER as _DEPOSIT_REFUND_MARKER
from kitward.ledger_rows import MAX_ID as _MAX_ID
from kitward.ledger_rows import checked_amount as _checked_amount
from kitward.ledger_rows import checked_choice as _checked_choice
from kitward.ledger_rows import checked_id as _checked_id
from kitward.ledger_rows import checked_optional_text as _checked_optional_text
from kitward.ledger_rows import customer_row as _customer_row
from kitward.ledger_rows import deposit_refunded_cents as _deposit_refunded_cents
from kitward.ledger_rows import insert_payment_row as _insert_payment_row
from kitward.ledger_rows import is_deposit_method as _is_deposit_method
from kitward.ledger_rows import is_deposit_refund as _is_deposit_refund
from kitward.ledger_rows import is_payment_correction as _is_payment_correction
from kitward.ledger_rows import payment_balance_effect as _payment_balance_effect
from kitward.ledger_rows import refuse_forged_markers as _refuse_forged_markers
from kitward.ledger_rows import require_rental_customer as _require_rental_customer
from kitward.money import format_money
from kitward.store import Store, shop_date
from kitward.timeparse import format_instant, parse_instant
from kitward.validation import require_actor

__all__ = [
    "CHARGE_KINDS",
    "MAX_AMOUNT_CENTS",
    "PAYMENT_KINDS",
    "_DEPOSIT_REFUND_MARKER",
    "_MAX_ID",
    "_checked_amount",
    "_checked_choice",
    "_checked_id",
    "_checked_optional_text",
    "_customer_row",
    "_deposit_refunded_cents",
    "_insert_payment_row",
    "_is_deposit_refund",
    "add_charge",
    "apply_deposit_to_balance",
    "balance_for_customer_id",
    "customer_balance_cents",
    "customer_balance_detail",
    "customer_balance_detail_by_code",
    "deposit_applied_positions",
    "insert_charge",
    "insert_payment",
    "record_payment",
    "refund_deposit",
    "rental_row",
    "rental_statement",
    "require_storable_cents",
    "reservation_lines",
]


def _refuse_over_refundable(amount_cents: int, refundable: int, message: str) -> None:
    """The one deposit cap: custody spending never passes what is refundable."""
    if amount_cents > refundable:
        raise ConflictError(message, code="deposit_exceeded")


def _refuse_backdated_rewrite(
    store: Store,
    rental_id: int,
    kind: str,
    amount_cents: int,
    note: str,
    event_at: Any,
    taxable: bool | None,
) -> None:
    """Refuse rewriting a cancelled charge back before its cancellation.

    Cancelling a charge on a later day and writing the same amount
    again dated any shop day before the cancellation -- different
    wording, a different kind, taxed or not, the original day or a
    day after it -- makes the earlier month count both entries while
    the cancellation alone shows in the later month. The replacement
    belongs on the cancellation day, so the difference shows only
    from then; a genuinely separate purchase of the same amount is
    recorded with ``separate=True`` (``--separate``), which the audit
    names. Once a replacement stands on or after the cancellation
    day the cancellation is spent.
    """
    if amount_cents <= 0 or not isinstance(event_at, datetime) or event_at.tzinfo is None:
        return
    event_text = format_instant(event_at)
    event_day = shop_date(store, event_at)
    rows = store.fetch_all(
        "SELECT id, kind, amount_cents, created_at FROM charges WHERE rental_id = ? ORDER BY id",
        (rental_id,),
    )
    for cancellation in reversed(rows):
        if int(cancellation["amount_cents"]) != -amount_cents:
            continue
        cancelled_at = str(cancellation["created_at"])
        if event_day >= shop_date(store, parse_instant(cancelled_at)):
            continue
        originals = [
            row
            for row in rows
            if int(row["id"]) < int(cancellation["id"]) and int(row["amount_cents"]) == amount_cents
        ]
        if not originals:
            continue
        replaced = any(
            int(row["id"]) > int(cancellation["id"])
            and int(row["amount_cents"]) == amount_cents
            and str(row["created_at"]) >= cancelled_at
            for row in rows
        )
        if replaced:
            continue
        original = originals[-1]
        taxed = taxable if taxable is not None else kind != "other"
        command = (
            f"rental charge {rental_id} --kind {kind} "
            f"--amount {format_money(amount_cents)} "
            f"--taxed {'yes' if taxed else 'no'}"
        )
        raise ConflictError(
            f"a charge of {format_money(amount_cents)} dated {event_text} "
            f"would rewrite the {original['kind']} charge dated "
            f"{original['created_at']} that was cancelled on {cancelled_at}: "
            "that month's report would count both entries. Record the "
            "replacement on the cancellation day instead, so the "
            f"difference shows only from then: {command} "
            f"--at {cancelled_at} --note {shlex.quote(note)}; or, if this "
            "is a genuinely separate purchase, record it as one: "
            f"{command} --at {event_text} --note {shlex.quote(note)} "
            "--separate; nothing was recorded",
            code="backdated_rewrite",
        )


def _refuse_backdated_payment_rewrite(
    store: Store,
    customer_id: int,
    customer_code: str,
    rental_id: int | None,
    kind: str,
    amount_cents: int,
    method: str,
    note: str,
    event_at: Any,
) -> None:
    """Refuse rewriting a corrected payment or refund before its correction.

    The payment twin of :func:`_refuse_backdated_rewrite`, for both
    directions: a payment undone by an equal ordinary refund (a
    payment correction), or a refund undone by an equal payment (a
    refund correction), and written again dated any shop day before
    the correction makes the earlier month count both entries. The
    replacement belongs on the correction day; a genuinely separate
    entry of the same amount is recorded with ``separate=True``
    (``--separate``). The scope is the customer, and the rental when
    both sides name one: an entry recorded without a rental and
    rewritten with one (or the other way round) is the same money, so
    either side naming no rental stays in scope. Deposit custody rows
    are not corrections and never trigger this.
    """
    correction_kind = "refund" if kind == "payment" else "payment"
    if not isinstance(event_at, datetime) or event_at.tzinfo is None:
        return
    event_text = format_instant(event_at)
    event_day = shop_date(store, event_at)
    rows = store.fetch_all(
        "SELECT id, kind, method, note, amount_cents, rental_id, created_at "
        "FROM payments WHERE customer_id = ? ORDER BY id",
        (customer_id,),
    )

    def in_scope(row: dict[str, Any]) -> bool:
        return rental_id is None or row["rental_id"] is None or int(row["rental_id"]) == rental_id

    for correction in reversed(rows):
        if (
            correction["kind"] != correction_kind
            or int(correction["amount_cents"]) != amount_cents
            or _is_deposit_refund(correction["note"])
            or _is_deposit_method(correction["method"])
            or not in_scope(correction)
        ):
            continue
        corrected_at = str(correction["created_at"])
        if event_day >= shop_date(store, parse_instant(corrected_at)):
            continue
        originals = [
            row
            for row in rows
            if int(row["id"]) < int(correction["id"])
            and row["kind"] == kind
            and not _is_deposit_refund(row["note"])
            and int(row["amount_cents"]) == amount_cents
            and in_scope(row)
        ]
        if not originals:
            continue
        replaced = any(
            int(row["id"]) > int(correction["id"])
            and row["kind"] == kind
            and int(row["amount_cents"]) == amount_cents
            and in_scope(row)
            and str(row["created_at"]) >= corrected_at
            for row in rows
        )
        if replaced:
            continue
        original = originals[-1]
        command = (
            f"rental pay --customer {shlex.quote(customer_code)} "
            f"--amount {format_money(amount_cents)} --kind {kind}"
        )
        if rental_id is not None:
            command += f" --rental {rental_id}"
        if method:
            command += f" --method {shlex.quote(method)}"
        raise ConflictError(
            f"a {kind} of {format_money(amount_cents)} dated {event_text} "
            f"would rewrite the {kind} dated {original['created_at']} "
            f"that was corrected on {corrected_at}: that month's report "
            f"would count both {kind}s. Record the replacement on the "
            "correction day instead, so the difference shows only from "
            f"then: {command} --at {corrected_at} "
            f"--note {shlex.quote(note)}; or, if this is a genuinely "
            f"separate {kind}, record it as one: {command} "
            f"--at {event_text} --note {shlex.quote(note)} --separate; "
            "nothing was recorded",
            code="backdated_rewrite",
        )


def add_charge(
    store: Store,
    actor: str,
    rental_id: int,
    kind: str,
    amount_cents: int,
    note: str = "",
    event_at: Any = None,
    taxable: bool | None = None,
    separate: bool = False,
) -> dict[str, Any]:
    """Add a charge to a rental. A negative amount is an explicit adjustment.

    ``event_at`` is when the charge happened; a correction recorded after
    month end is dated in its own month, so the closed month keeps its
    total and the correction shows where it was made. ``taxable`` is
    whether the addition carries tax, recorded with the charge so the
    invoice and the tax report agree on it; the command line asks.
    ``separate`` records a genuinely separate purchase of an amount a
    cancelled charge also carried, dated before the cancellation;
    without it that rewrite is refused (see
    :func:`_refuse_backdated_rewrite`) and the audit names it.
    """
    actor = require_actor(actor)
    rental_id = _checked_id(rental_id, field="rental_id")
    kind = _checked_choice(kind, CHARGE_KINDS, field="kind")
    amount_cents = _checked_amount(amount_cents, field="amount_cents")
    if amount_cents == 0:
        raise ValidationError("amount_cents must not be zero", code="bad_money")
    note = _checked_optional_text(note, field="note")
    with store.transaction():
        rental_row(store, rental_id)
        if not separate:
            _refuse_backdated_rewrite(store, rental_id, kind, amount_cents, note, event_at, taxable)
        charge = insert_charge(
            store, rental_id, kind, amount_cents, note, event_at=event_at, taxable=taxable
        )
        store.audit(
            actor,
            "rental.charge",
            "rental",
            rental_id,
            f"{kind} {amount_cents} {note}{' separate' if separate else ''}".strip(),
        )
        return charge


def record_payment(
    store: Store,
    actor: str,
    customer_code: str,
    amount_cents: int,
    kind: str = "payment",
    rental_id: int | None = None,
    method: str = "",
    note: str = "",
    event_at: Any = None,
    separate: bool = False,
) -> dict[str, Any]:
    """Record money received, refunded or written off for a customer.

    Deposits are not recorded here; they are taken at checkout and handed
    back through :func:`refund_deposit`. ``separate`` records a
    genuinely separate payment or refund of an amount a corrected one
    also carried, dated before the correction; without it that rewrite
    is refused (see :func:`_refuse_backdated_payment_rewrite`) and the
    audit names it.
    """
    actor = require_actor(actor)
    kind = _checked_choice(kind, PAYMENT_KINDS, field="kind")
    amount_cents = _checked_amount(amount_cents, field="amount_cents", minimum=1)
    if rental_id is not None:
        rental_id = _checked_id(rental_id, field="rental_id")
    method = _checked_optional_text(method, field="method", max_length=60)
    note = _checked_optional_text(note, field="note")
    _refuse_forged_markers(kind, note, via="record_payment")
    with store.transaction():
        customer = _customer_row(store, customer_code)
        customer_id = int(customer["id"])
        if rental_id is not None:
            _require_rental_customer(store, rental_id, customer_id, customer["code"])
        if kind in ("payment", "refund") and not separate:
            _refuse_backdated_payment_rewrite(
                store,
                customer_id,
                str(customer["code"]),
                rental_id,
                kind,
                amount_cents,
                method,
                note,
                event_at,
            )
        if kind == "payment" and _is_deposit_method(method):
            # A hand-recorded deposit payment spends custody money, so
            # it is capped at the deposit still refundable on this
            # rental -- the same figure refund_deposit and
            # apply_deposit_to_balance read. Without the cap, settling
            # in parts could apply more deposit than was ever held and
            # invent the difference.
            if rental_id is None:
                raise ConflictError(
                    "a payment by method 'deposit' spends a rental's held "
                    "deposit; name the rental whose deposit it spends",
                    code="deposit_exceeded",
                )
            refundable = int(deposit_balance(store, rental_id)["refundable_now_cents"])
            _refuse_over_refundable(
                amount_cents,
                refundable,
                f"paying {format_money(amount_cents)} from the deposit "
                f"exceeds the {format_money(refundable)} of deposit "
                f"still held and refundable on rental {rental_id}",
            )
        if kind == "writeoff":
            # A writeoff forgives debt that exists; writing off more than
            # is owed would manufacture credit from nothing.
            owed = balance_for_customer_id(store, customer_id)
            if amount_cents > max(owed, 0):
                raise ConflictError(
                    f"writeoff of {format_money(amount_cents)} exceeds the "
                    f"{format_money(max(owed, 0))} customer {customer['code']!r} owes",
                    code="writeoff_exceeds_balance",
                )
        if kind == "refund":
            # An ordinary refund hands back only money the customer has
            # overpaid: it is capped at the credit balance (and at the
            # net cash received, so a negative charge alone cannot be
            # refunded as cash never taken). Refunding money that
            # settled a charge would hand the same money back twice --
            # once as settlement, once as cash -- and resurrect the
            # debt; reversing a settled charge is a charge adjustment
            # first, which creates the credit this refund then returns.
            # Deposits are custody and leave only through refund_deposit.
            # Python sum for the same int64-overflow reason as the balance.
            rows = store.fetch_all(
                "SELECT kind, method, note, amount_cents, rental_id FROM payments "
                "WHERE customer_id = ? AND kind IN ('payment', 'refund') ORDER BY id",
                (customer_id,),
            )
            if _is_deposit_method(method):
                # A refund by method "deposit" crosses no counter: it
                # can only release deposit actually kept against the
                # balance. Beyond that applied part it would hand the
                # customer custody money while the whole deposit
                # stayed refundable -- the same money twice. The
                # remainder of a correction is paid by a real method.
                # Applied deposit belongs to one rental, and only a
                # payment correction releases it back to custody; a
                # rental-less or ordinary refund by this method would
                # move the balance while leaving the applied part
                # trapped on its rental.
                if rental_id is None:
                    raise ValidationError(
                        "a refund by deposit must name the rental whose applied "
                        "deposit it releases; nothing was recorded",
                        code="rental_required",
                    )
                if not _is_payment_correction(note):
                    raise ValidationError(
                        "a refund by deposit only releases applied deposit as a "
                        "payment correction; hand other refunds back by the "
                        "method the money is returned; nothing was recorded",
                        code="bad_choice",
                    )
                scoped = [row for row in rows if int(row["rental_id"] or 0) == rental_id]
                applied, _adjustment = applied_from_rows(scoped)
                if amount_cents > applied:
                    raise ConflictError(
                        f"refund of {format_money(amount_cents)} by deposit exceeds the "
                        f"{format_money(applied)} of deposit kept against the balance "
                        f"for customer {customer['code']!r}; nothing was recorded -- "
                        "correct the rest by the method the money is handed back",
                        code="refund_exceeds_applied_deposit",
                    )
            received = sum(
                int(row["amount_cents"]) if row["kind"] == "payment" else -int(row["amount_cents"])
                for row in rows
                if row["kind"] == "payment" or not _is_deposit_refund(row["note"])
            )
            credit = max(-balance_for_customer_id(store, customer_id), 0)
            # A payment correction undoes a payment recorded by mistake,
            # so it may reach back into settled money, capped at the net
            # cash received; an ordinary refund may not.
            # A correction by a real method hands that money back
            # and releases no kept deposit (see deposit_balance), so
            # it is capped at the net received like any correction;
            # no separate real-method cap is needed.
            refundable = received if _is_payment_correction(note) else min(received, credit)
            if amount_cents > refundable:
                # Name every blocker at once and the command that
                # resolves it: a quantity correction after a paid
                # invoice is recorded as a dated charge adjustment
                # first, which creates the credit this refund returns.
                raise ConflictError(
                    f"refund of {format_money(amount_cents)} exceeds the "
                    f"{format_money(refundable)} overpaid by "
                    f"customer {customer['code']!r} "
                    f"(credit {format_money(credit)}, net received "
                    f"{format_money(received)}); nothing was recorded -- "
                    "record the correction first with rental charge "
                    "(a negative adjustment dated today), then refund, "
                    "or note it 'payment correction' to undo a payment "
                    "recorded by mistake",
                    code="refund_exceeds_payments",
                )
        payment = insert_payment(
            store,
            customer_id,
            rental_id,
            kind,
            amount_cents,
            method,
            note,
            event_at=event_at,
        )
        store.audit(
            actor,
            "payment.record",
            "customer",
            customer_id,
            f"{kind} {amount_cents} rental {rental_id}{' separate' if separate else ''}",
        )
        return payment


def customer_balance_detail_by_code(store: Store, customer_code: str) -> dict[str, Any]:
    """The one balance for a customer code, with its tax part named."""
    customer = _customer_row(store, customer_code)
    detail = customer_balance_detail(store, int(customer["id"]))
    return {"customer_code": customer["code"], **detail}


def customer_balance_cents(store: Store, customer_code: str) -> int:
    """What the customer owes, tax included at each rental's stored rate.

    Deposits held and deposit refunds are excluded; they are the
    customer's money in custody, not a payment against charges, and
    handing a deposit back does not change the balance. Ordinary
    refunds still increase it.
    """
    customer = _customer_row(store, customer_code)
    return balance_for_customer_id(store, int(customer["id"]))


def rental_statement(store: Store, rental_id: int, as_of: datetime | None = None) -> dict[str, Any]:
    """Full statement for one rental: lines, charges, payments and totals.

    ``payments_cents`` is net of ordinary refunds and excludes deposits
    and deposit refunds alike, so ``balance_cents`` is exactly
    ``charges_cents + tax_cents - payments_cents`` -- the tax the
    rental carries at its stored rate, named by ``tax_status`` --
    and refunding a deposit leaves every figure unchanged. The
    invoice reads this same balance; it never adds tax a second
    time.

    With ``as_of`` only charges, payments and deposit movements
    recorded at or before that moment count, so a document issued
    then (an invoice rebuilt with its original ``issued_at``) keeps
    its figures after later movements land. Without it the statement
    is the full ledger, exactly as before.
    """
    rental_id = _checked_id(rental_id, field="rental_id")
    rental = rental_row(store, rental_id)
    as_of_text = format_instant(as_of) if as_of is not None else None
    charges = store.fetch_all(
        "SELECT * FROM charges WHERE rental_id = ? AND (? IS NULL OR created_at <= ?) ORDER BY id",
        (rental_id, as_of_text, as_of_text),
    )
    payments = store.fetch_all(
        "SELECT * FROM payments WHERE rental_id = ? AND (? IS NULL OR created_at <= ?) ORDER BY id",
        (rental_id, as_of_text, as_of_text),
    )
    charges_cents = sum(int(charge["amount_cents"]) for charge in charges)
    # Net settlement is the negative of the balance effect: custody
    # money returned is never a settlement movement.
    payments_cents = -sum(
        _payment_balance_effect(payment["kind"], payment["note"], int(payment["amount_cents"]))
        for payment in payments
    )
    statement = dict(rental)
    if as_of_text is not None and str(rental["checked_out_at"]) > as_of_text:
        statement["deposit_held_cents"] = 0
    statement["lines"] = reservation_lines(store, int(rental["reservation_id"]))
    statement["charges"] = charges
    statement["payments"] = payments
    tax = rental_tax(store, rental_id, charges)
    statement["charges_cents"] = charges_cents
    statement["tax_cents"] = tax["tax_cents"]
    statement["tax_percent"] = tax["tax_percent"]
    statement["tax_status"] = tax["tax_status"]
    statement["payments_cents"] = payments_cents
    statement["balance_cents"] = charges_cents + int(tax["tax_cents"]) - payments_cents
    refunded, applied, refundable, _cash, over_refunded = _deposit_position(
        store, rental_id, as_of=as_of_text
    )
    statement["deposit_refunded_cents"] = refunded
    statement["deposit_applied_cents"] = applied
    statement["deposit_remaining_cents"] = refundable
    statement["deposit_over_refunded_cents"] = over_refunded
    return statement


_APPLIED_CUSTODY_NOTE = APPLIED_CUSTODY_NOTE
_applied_from_rows = applied_from_rows


def deposit_applied_positions(store: Store) -> dict[int, tuple[int, int]]:
    """Per rental: (deposit applied to balance, held adjustment).

    For surfaces that total held deposit as held less deposit-refund
    marker rows; subtracting the adjustment makes them agree with
    :func:`rental_statement` when deposit was applied by hand or a
    correction released it again.
    """
    by_rental: dict[int, list[dict[str, Any]]] = {}
    for row in store.fetch_all(
        "SELECT rental_id, kind, method, note, amount_cents FROM payments "
        "WHERE rental_id IS NOT NULL ORDER BY id"
    ):
        by_rental.setdefault(int(row["rental_id"]), []).append(row)
    return {rental_id: _applied_from_rows(rows) for rental_id, rows in by_rental.items()}


def _deposit_position(
    store: Store, rental_id: int, as_of: str | None = None
) -> tuple[int, int, int, int, int]:
    """(custody marker out, applied, refundable, cash back, over-refunded).

    Delegates to :func:`kitward.deposit_balance.deposit_balance`, the
    one computation every surface reads.
    """
    balance = deposit_balance(store, rental_id, as_of=as_of)
    return (
        balance["custody_out_cents"] - balance["adjustment_cents"],
        balance["applied_cents"],
        balance["remaining_cents"],
        balance["cash_refunded_cents"],
        balance["over_refunded_cents"],
    )


def _checked_deposit_operation(
    actor: str, rental_id: int, amount_cents: int, method: str, note: str
) -> tuple[str, int, int, str, str]:
    """The checked inputs both deposit operations share, in check order."""
    return (
        require_actor(actor),
        _checked_id(rental_id, field="rental_id"),
        _checked_amount(amount_cents, field="amount_cents", minimum=1),
        _checked_optional_text(method, field="method", max_length=60),
        _checked_optional_text(note, field="note"),
    )


def _deposit_result(
    payment: dict[str, Any], refunded: int, applied: int, remaining: int
) -> dict[str, Any]:
    """The payment row carrying the deposit position after the operation."""
    payment["deposit_refunded_cents"] = refunded
    payment["deposit_applied_cents"] = applied
    payment["deposit_remaining_cents"] = remaining
    return payment


def _deposit_operation_start(
    store: Store, rental_id: int
) -> tuple[dict[str, Any], int, int, int, int, int]:
    """The rental and deposit position both deposit operations read first.

    Returns the rental row, the deposit held, the custody already out,
    the part applied to the balance, the part still refundable and the
    cash already handed back, all from the one deposit computation.
    """
    rental = rental_row(store, rental_id)
    held = int(rental["deposit_held_cents"])
    already, applied, refundable, cash_refunded, _over = _deposit_position(store, rental_id)
    return rental, held, already, applied, refundable, cash_refunded


def _record_deposit_row(
    store: Store,
    rental: dict[str, Any],
    rental_id: int,
    kind: str,
    amount_cents: int,
    method: str,
    note: str,
) -> dict[str, Any]:
    """One custody row for a deposit operation, on the rental's customer."""
    return _insert_payment_row(
        store, int(rental["customer_id"]), rental_id, kind, amount_cents, method, note
    )


def refund_deposit(
    store: Store, actor: str, rental_id: int, amount_cents: int, method: str = "", note: str = ""
) -> dict[str, Any]:
    """Hand back some or all of a returned rental's deposit.

    Refunds are capped at the deposit actually held; see the module
    docstring for how refunded totals are tracked. While a rental is
    still out, only the share belonging to lines already brought back
    (``rental_line_returns.deposit_releasable_cents``) may be handed
    back; the rest stays in custody against the equipment still out.
    """
    actor, rental_id, amount_cents, method, note = _checked_deposit_operation(
        actor, rental_id, amount_cents, method, note
    )
    if _is_deposit_method(method):
        # A deposit refund hands custody back across the counter;
        # method "deposit" keeps custody against the balance and
        # crosses no counter, so recording it here would make the
        # held money vanish while the balance stayed due. Keeping
        # deposit against the balance is a payment by that method.
        raise ValidationError(
            "a deposit refund cannot be paid by method 'deposit'; "
            "hand it back by the method the money leaves, or keep it "
            "against the balance with a payment by deposit; "
            "nothing was recorded",
            code="bad_choice",
        )
    with store.transaction():
        rental, held, already, applied, refundable, cash_refunded = _deposit_operation_start(
            store, rental_id
        )
        custody_remaining = refundable
        if rental["status"] != "returned":
            balance = deposit_balance(store, rental_id)
            # Applied money counts against the returned lines' share
            # first; the share itself is recomputed from current lines.
            refundable = balance["refundable_now_cents"]
            if balance["releasable_cents"] <= 0:
                raise StateError(
                    f"rental {rental_id} is {rental['status']}; the deposit is refunded "
                    "only after return, or for lines already brought back",
                    code="not_returned",
                )
        kept = (
            f"; {format_money(applied)} of the deposit was already applied "
            "to the balance and cannot be refunded as well"
            if applied
            else ""
        )
        _refuse_over_refundable(
            amount_cents,
            refundable,
            f"refunding {format_money(amount_cents)} would exceed the deposit "
            f"still refundable ({format_money(refundable)} of "
            f"{format_money(held)} held, already refunded "
            f"{format_money(cash_refunded)}{kept})",
        )
        marker_note = _DEPOSIT_REFUND_MARKER + (f": {note}" if note else "")
        payment = _record_deposit_row(
            store, rental, rental_id, "refund", amount_cents, method, marker_note
        )
        store.audit(actor, "rental.deposit_refund", "rental", rental_id, f"{amount_cents}")
        return _deposit_result(
            payment, already + amount_cents, applied, custody_remaining - amount_cents
        )


def apply_deposit_to_balance(
    store: Store, actor: str, rental_id: int, amount_cents: int, note: str = ""
) -> dict[str, Any]:
    """Keep part of a returned rental's deposit against its balance.

    One transaction, two rows: a settlement payment (method
    ``"deposit"``) that reduces what the customer owes, and the custody
    row that reduces the deposit still held by the same amount. The two
    can therefore never drift apart, and the applied part is refused by
    name if a deposit refund is attempted afterwards. Capped at the
    deposit still refundable; how much of the balance (tax included) it
    may settle is the caller's figure, exactly as with a payment.
    """
    actor, rental_id, amount_cents, _method, note = _checked_deposit_operation(
        actor, rental_id, amount_cents, "", note
    )
    with store.transaction():
        rental, held, already, applied, refundable, _cash = _deposit_operation_start(
            store, rental_id
        )
        if rental["status"] != "returned":
            raise StateError(
                f"rental {rental_id} is {rental['status']}; the deposit is applied "
                "to the balance only after return",
                code="not_returned",
            )
        _refuse_over_refundable(
            amount_cents,
            refundable,
            f"applying {format_money(amount_cents)} of the deposit exceeds the "
            f"{format_money(refundable)} still held and refundable "
            f"({format_money(held)} held, {format_money(applied)} already "
            "applied to the balance)",
        )
        applied_note = _APPLIED_PAYMENT_NOTE + (f": {note}" if note else "")
        payment = _record_deposit_row(
            store, rental, rental_id, "payment", amount_cents, "deposit", applied_note
        )
        _record_deposit_row(
            store, rental, rental_id, "refund", amount_cents, "deposit", _APPLIED_CUSTODY_NOTE
        )
        store.audit(actor, "rental.deposit_applied", "rental", rental_id, f"{amount_cents}")
        return _deposit_result(
            payment, already + amount_cents, applied + amount_cents, refundable - amount_cents
        )
