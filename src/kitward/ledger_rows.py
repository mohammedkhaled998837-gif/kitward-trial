"""Row layer behind the ledger: checked values and single-row writes.

Every charge and payment is inserted exactly one way, through
:func:`insert_charge` and :func:`insert_payment`, so the deposit-refund
and applied-deposit markers cannot be forged through the general
payment path; only the deposit-refund and apply operations in
:mod:`kitward.ledger` write them, through :func:`insert_payment_row`,
after their returned/cap checks. Amounts and
ids are checked by hand so absurd values refuse typed instead of
crashing a SQLite binding or an error message that renders them.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.errors import ConflictError, NotFoundError, ValidationError
from kitward.money import format_money, require_cents
from kitward.store import Store, coded_row, refuse_future_money_event, row_or_refuse, utc_now
from kitward.timeparse import format_instant
from kitward.validation import MAX_ID as MAX_ID
from kitward.validation import checked_choice as checked_choice
from kitward.validation import checked_id as _checked_id
from kitward.validation import checked_optional_text as checked_optional_text
from kitward.validation import cleaned_identifier

CHARGE_KINDS = ("rental", "late", "damage", "cleaning", "delivery", "other")
PAYMENT_KINDS = ("payment", "refund", "writeoff")

# Deposit refunds carry this note prefix; see the ledger module docstring.
DEPOSIT_REFUND_MARKER = "deposit refund"

# Deposit kept against the balance carries this note prefix, written
# only by apply_deposit_to_balance together with its custody twin row.
APPLIED_PAYMENT_NOTE = "deposit applied to balance"

# Largest single amount the ledger will store, in cents ($1 trillion).
# SQLite integers are signed 64-bit and balance queries SUM amounts, so an
# unbounded amount would either crash the insert with a raw OverflowError
# or overflow a later sum; refuse it as bad money instead.
MAX_AMOUNT_CENTS = 10**14

# SQLite integers are signed 64-bit; an id past that crashes the binding
# with a raw OverflowError instead of a typed refusal.

# The two method labels that carry money meaning beyond their name:
# "deposit" keeps custody against the balance and crosses no counter,
# and "cash" is drawer money. Every other method is a free label.
_MEANINGFUL_METHODS = ("deposit", "cash")


def method_identity(method: object) -> str:
    """The method a spelling reads as, in ordinary characters.

    Case, surrounding space, invisible characters inside the word,
    fullwidth or look-alike letters and combining marks do not make
    a second method: ``"depo\\u200bsit"`` pasted from a spreadsheet
    is the deposit method a clerk sees, so it must meet the same cap
    and the same refusal as ``"deposit"`` instead of slipping past
    both and handing custody back across no counter.
    """
    if not isinstance(method, str):
        return ""
    return cleaned_identifier(method.casefold())


def is_deposit_method(method: object) -> bool:
    """Whether a method spelling is the deposit method."""
    return method_identity(method) == "deposit"


def checked_id(value: int, *, field: str) -> int:
    return _checked_id(value, field=field, wording="must be a whole number id")


def checked_amount(amount_cents: int, *, field: str, minimum: int | None = None) -> int:
    """Integer cents within the storable bound, checked before formatting."""
    return require_cents(
        require_storable_cents(amount_cents, field=field), field=field, minimum=minimum
    )


def require_storable_cents(amount_cents: int, *, field: str = "amount_cents") -> int:
    """Refuse amounts too large to store and sum safely in SQLite."""
    if isinstance(amount_cents, bool) or not isinstance(amount_cents, int):
        raise ValidationError(f"{field} must be integer cents", code="bad_money")
    if abs(amount_cents) > MAX_AMOUNT_CENTS:
        raise ValidationError(
            f"{field} must be at most {format_money(MAX_AMOUNT_CENTS)}",
            code="bad_money",
        )
    return amount_cents


def rental_row(store: Store, rental_id: int) -> dict[str, Any]:
    """One rental joined with its customer, or ``not_found``."""
    rental_id = checked_id(rental_id, field="rental_id")
    return row_or_refuse(
        store,
        (
            "SELECT rt.*, r.customer_id AS customer_id, c.code AS customer_code "
            "FROM rentals rt "
            "JOIN reservations r ON r.id = rt.reservation_id "
            "JOIN customers c ON c.id = r.customer_id WHERE rt.id = ?"
        ),
        (rental_id,),
        f"rental {rental_id} does not exist",
    )


def reservation_lines(store: Store, reservation_id: int) -> list[dict[str, Any]]:
    """The reservation's asset lines in asset-code order."""
    reservation_id = checked_id(reservation_id, field="reservation_id")
    # An unknown reservation must not read as a reservation with no lines.
    row_or_refuse(
        store,
        "SELECT id FROM reservations WHERE id = ?",
        (reservation_id,),
        f"reservation {reservation_id} does not exist",
    )
    return store.fetch_all(
        "SELECT l.asset_id, a.code AS asset_code, l.daily_rate_cents, l.deposit_cents "
        "FROM reservation_lines l JOIN assets a ON a.id = l.asset_id "
        "WHERE l.reservation_id = ? ORDER BY a.code",
        (reservation_id,),
    )


def is_deposit_refund(note: object) -> bool:
    return str(note).lower().startswith(DEPOSIT_REFUND_MARKER)


def is_payment_correction(note: object) -> bool:
    return str(note).strip().lower() == "payment correction"


def refuse_forged_markers(kind: str, note: str, *, via: str) -> None:
    """Refuse the deposit markers outside their own operations.

    Case-insensitive: balances and refunded totals match the markers
    case-insensitively, so a capitalised note must not forge one
    either. The applied marker is written only by
    apply_deposit_to_balance, together with its custody twin row; the
    customer statement reads a payment carrying it as already out of
    custody through that twin, so a hand payment forging the note
    alone would leave phantom custody on the statement after the
    money is gone.
    """
    if kind == "refund" and is_deposit_refund(note):
        raise ValidationError(
            f"deposit refunds go through refund_deposit, not {via}",
            code="bad_choice",
        )
    if kind == "payment" and note.lower().startswith(APPLIED_PAYMENT_NOTE):
        raise ValidationError(
            "deposit kept against the balance goes through "
            "apply_deposit_to_balance, not a payment noted "
            "'deposit applied to balance'",
            code="bad_choice",
        )


def require_rental_customer(
    store: Store, rental_id: int, customer_id: int, customer_code: object
) -> dict[str, Any]:
    """The rental row, refusing a rental that belongs to another customer.

    A payment attributed to one customer on another's rental would
    make the balance and the rental statement disagree.
    """
    rental = rental_row(store, rental_id)
    if int(rental["customer_id"]) != customer_id:
        raise ConflictError(
            f"rental {rental_id} belongs to customer "
            f"{rental['customer_code']!r}, not {customer_code!r}",
            code="rental_customer_mismatch",
        )
    return rental


def payment_balance_effect(kind: object, note: object, amount_cents: int) -> int:
    """Effect of one payment row on what the customer owes, in cents.

    Payments and write-offs settle charges, ordinary refunds reopen
    them, and custody money (deposits held and deposit refunds)
    neither settles nor un-settles, so its effect is zero.
    """
    if kind == "refund":
        return 0 if is_deposit_refund(note) else amount_cents
    if kind in ("payment", "writeoff"):
        return -amount_cents
    return 0


def customer_row(store: Store, customer_code: str) -> dict[str, Any]:
    return coded_row(
        store,
        "customers",
        customer_code,
        field="customer_code",
        noun="customer",
        exists_message=True,
    )


def _event_text(store: Store, event_at: datetime | None, *, event: str) -> str:
    """The movement's own instant; write time only when it is the event.

    A date handed in from outside is a money event that already
    happened, so it refuses after today in the shop timezone here,
    in the one row write every charge and payment passes through:
    a payment, refund or charge dated tomorrow changes zero rows,
    whichever command or screen recorded it.
    """
    if event_at is None:
        return format_instant(utc_now())
    refuse_future_money_event(store, event_at, event=event)
    return format_instant(event_at)


def _insert_row(store: Store, sql: str, values: tuple[Any, ...], read_sql: str) -> dict[str, Any]:
    """The one charge/payment row write: insert, then read back as stored."""
    cursor = store.connection.execute(sql, values)
    row = store.fetch_one(read_sql, (cursor.lastrowid,))
    assert row is not None  # just inserted in this transaction
    return row


def insert_charge(
    store: Store,
    rental_id: int,
    kind: str,
    amount_cents: int,
    note: str,
    *,
    event_at: datetime | None = None,
    taxable: bool | None = None,
) -> dict[str, Any]:
    """Insert one charge row and return it as stored.

    ``event_at`` is when the charge happened (checkout, return,
    settlement, scheduled job, swap); it defaults to now only for
    movements whose event is the recording itself. ``taxable`` is the
    answer recorded with the charge: an addition carries its tax or
    it does not, and the invoice and the tax report read that answer
    instead of guessing from the kind. Callers that do not ask (the
    rental's own movements) keep the historical kind rule: every
    kind taxed except ``other``. Rows written before the answer was
    recorded carry NULL and keep their historical reading.
    """
    kind = checked_choice(kind, CHARGE_KINDS, field="kind")
    if taxable is None:
        taxable = kind != "other"
    elif not isinstance(taxable, bool):
        raise ValidationError("taxable must be yes or no", code="bad_taxable")
    rental_id = checked_id(rental_id, field="rental_id")
    amount_cents = checked_amount(amount_cents, field="amount_cents")
    note = checked_optional_text(note, field="note")
    # Typed here rather than a raw foreign-key failure at the insert.
    rental_row(store, rental_id)
    return _insert_row(
        store,
        "INSERT INTO charges(rental_id, kind, amount_cents, note, created_at, taxable) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (
            rental_id,
            kind,
            amount_cents,
            note,
            _event_text(store, event_at, event="charge"),
            int(taxable),
        ),
        "SELECT * FROM charges WHERE id = ?",
    )


def insert_payment(
    store: Store,
    customer_id: int,
    rental_id: int | None,
    kind: str,
    amount_cents: int,
    method: str,
    note: str,
    *,
    event_at: datetime | None = None,
) -> dict[str, Any]:
    """Insert one payment row and return it joined with its customer code.

    The deposit-refund and applied-deposit markers are refused here
    exactly as in the ledger's payment operation; only the
    deposit-refund and apply operations may write them, through the
    private row helper, after their returned/cap checks.
    """
    kind = checked_choice(kind, (*PAYMENT_KINDS, "deposit"), field="kind")
    cleaned_note = checked_optional_text(note, field="note", max_length=600)
    refuse_forged_markers(kind, cleaned_note, via="insert_payment")
    return insert_payment_row(
        store, customer_id, rental_id, kind, amount_cents, method, note, event_at=event_at
    )


def insert_payment_row(
    store: Store,
    customer_id: int,
    rental_id: int | None,
    kind: str,
    amount_cents: int,
    method: str,
    note: str,
    *,
    event_at: datetime | None = None,
) -> dict[str, Any]:
    kind = checked_choice(kind, (*PAYMENT_KINDS, "deposit"), field="kind")
    customer_id = checked_id(customer_id, field="customer_id")
    if rental_id is not None:
        rental_id = checked_id(rental_id, field="rental_id")
    amount_cents = checked_amount(amount_cents, field="amount_cents", minimum=1)
    method = checked_optional_text(method, field="method", max_length=60)
    if method_identity(method) in _MEANINGFUL_METHODS:
        # Stored in its ordinary spelling, so every reader that totals
        # deposit-method or cash rows sees the row the clerk meant;
        # a pasted zero-width spelling stored raw would vanish from
        # those totals while the custody or drawer money still moved.
        method = method_identity(method)
    # 600, not the usual 500: a deposit-refund note carries the marker
    # prefix in front of a note that may itself be 500 characters.
    note = checked_optional_text(note, field="note", max_length=600)
    # Typed here rather than raw foreign-key failures at the insert.
    customer = store.fetch_one("SELECT code FROM customers WHERE id = ?", (customer_id,))
    if customer is None:
        raise NotFoundError(f"customer {customer_id} does not exist", code="not_found")
    if rental_id is not None:
        require_rental_customer(store, rental_id, customer_id, customer["code"])
    return _insert_row(
        store,
        "INSERT INTO payments(customer_id, rental_id, kind, amount_cents, method, note, "
        "created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            customer_id,
            rental_id,
            kind,
            amount_cents,
            method,
            note,
            _event_text(store, event_at, event=kind),
        ),
        "SELECT p.*, c.code AS customer_code FROM payments p "
        "JOIN customers c ON c.id = p.customer_id WHERE p.id = ?",
    )


def _sum_cents(store: Store, query: str, customer_id: int, column: str) -> int:
    """One customer's rows summed in Python, never SQL SUM.

    Each amount is within the storable bound, but a long ledger's
    total can pass SQLite's signed 64-bit sum and raise a raw
    integer-overflow error instead of answering.
    """
    rows = store.fetch_all(query, (customer_id,))
    return sum(int(row[column]) for row in rows)


def balance_for_customer_id(store: Store, customer_id: int) -> int:
    """Charges minus payments and writeoffs, plus ordinary refunds.

    Deposits held and deposit refunds are both excluded: custody money
    neither settles charges when taken nor un-settles them when handed
    back, so refunding a deposit never changes what the customer owes.
    """
    customer_id = checked_id(customer_id, field="customer_id")
    # An unknown customer must not read as a customer who owes nothing.
    if store.fetch_one("SELECT id FROM customers WHERE id = ?", (customer_id,)) is None:
        raise NotFoundError(f"customer {customer_id} does not exist", code="not_found")
    total = _sum_cents(
        store,
        "SELECT ch.amount_cents AS amount_cents FROM charges ch "
        "JOIN rentals rt ON rt.id = ch.rental_id "
        "JOIN reservations r ON r.id = rt.reservation_id WHERE r.customer_id = ?",
        customer_id,
        "amount_cents",
    )
    # Counter sales on account with no rental are receivables of their
    # own; ones tied to a rental already sit in the charge total.
    total += _sum_cents(
        store,
        "SELECT total_cents FROM consumable_sales "
        "WHERE customer_id = ? AND settlement = 'account' AND charge_id IS NULL",
        customer_id,
        "total_cents",
    )
    payments = store.fetch_all(
        "SELECT kind, note, amount_cents FROM payments "
        "WHERE customer_id = ? AND kind IN ('payment', 'writeoff', 'refund')",
        (customer_id,),
    )
    total += sum(
        payment_balance_effect(payment["kind"], payment["note"], int(payment["amount_cents"]))
        for payment in payments
    )
    return total


def deposit_refunded_cents(store: Store, rental_id: int, as_of: str | None = None) -> int:
    rental_id = checked_id(rental_id, field="rental_id")
    # Python sum for the same int64-overflow reason as the balance.
    # ``as_of`` is a stored-instant text bound: refunds recorded after
    # it do not count, so a document issued then keeps its figures.
    rows = store.fetch_all(
        "SELECT note, amount_cents FROM payments WHERE rental_id = ? AND kind = 'refund' "
        "AND (? IS NULL OR created_at <= ?)",
        (rental_id, as_of, as_of),
    )
    return sum(int(row["amount_cents"]) for row in rows if is_deposit_refund(row["note"]))
