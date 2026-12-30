"""Row layer behind the ledger: checked values and single-row writes.

Every charge and payment is inserted exactly one way, through
:func:`insert_charge` and :func:`insert_payment`, so the deposit-refund
marker cannot be forged through the general payment path; only the
deposit-refund operation in :mod:`kitward.ledger` writes it, through
:func:`insert_payment_row`, after its returned/cap checks. Amounts and
ids are checked by hand so absurd values refuse typed instead of
crashing a SQLite binding or an error message that renders them.
"""

from __future__ import annotations

from typing import Any

from kitward.errors import ConflictError, NotFoundError, ValidationError
from kitward.money import format_money, require_cents
from kitward.store import Store, utc_now
from kitward.timeparse import format_instant
from kitward.validation import checked_choice as checked_choice
from kitward.validation import checked_optional_text as checked_optional_text
from kitward.validation import require_code

CHARGE_KINDS = ("rental", "late", "damage", "cleaning", "delivery", "other")
PAYMENT_KINDS = ("payment", "refund", "writeoff")

# Deposit refunds carry this note prefix; see the ledger module docstring.
DEPOSIT_REFUND_MARKER = "deposit refund"

# Largest single amount the ledger will store, in cents ($1 trillion).
# SQLite integers are signed 64-bit and balance queries SUM amounts, so an
# unbounded amount would either crash the insert with a raw OverflowError
# or overflow a later sum; refuse it as bad money instead.
MAX_AMOUNT_CENTS = 10**14

# SQLite integers are signed 64-bit; an id past that crashes the binding
# with a raw OverflowError instead of a typed refusal.
MAX_ID = 2**63 - 1


def checked_id(value: int, *, field: str) -> int:
    # Checked by hand, not require_int: its message embeds the value, and
    # formatting an integer with thousands of digits raises ValueError.
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MAX_ID:
        raise ValidationError(f"{field} must be a whole number id", code="bad_int")
    return value


def checked_amount(amount_cents: int, *, field: str, minimum: int | None = None) -> int:
    """Integer cents within the storable bound, checked before formatting.

    ``require_cents`` formats the offending value into its message, which
    itself raises ``ValueError`` for an integer with thousands of digits;
    refuse those here, without ever rendering the value.
    """
    if isinstance(amount_cents, bool) or not isinstance(amount_cents, int):
        raise ValidationError(f"{field} must be integer cents", code="bad_money")
    if abs(amount_cents) > MAX_AMOUNT_CENTS:
        raise ValidationError(
            f"{field} must be at most {format_money(MAX_AMOUNT_CENTS)}", code="bad_money"
        )
    return require_cents(amount_cents, field=field, minimum=minimum)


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
    row = store.fetch_one(
        "SELECT rt.*, r.customer_id AS customer_id, c.code AS customer_code "
        "FROM rentals rt "
        "JOIN reservations r ON r.id = rt.reservation_id "
        "JOIN customers c ON c.id = r.customer_id WHERE rt.id = ?",
        (rental_id,),
    )
    if row is None:
        raise NotFoundError(f"rental {rental_id} does not exist", code="not_found")
    return row


def reservation_lines(store: Store, reservation_id: int) -> list[dict[str, Any]]:
    """The reservation's asset lines in asset-code order."""
    reservation_id = checked_id(reservation_id, field="reservation_id")
    # An unknown reservation must not read as a reservation with no lines.
    if store.fetch_one("SELECT id FROM reservations WHERE id = ?", (reservation_id,)) is None:
        raise NotFoundError(f"reservation {reservation_id} does not exist", code="not_found")
    return store.fetch_all(
        "SELECT l.asset_id, a.code AS asset_code, l.daily_rate_cents, l.deposit_cents "
        "FROM reservation_lines l JOIN assets a ON a.id = l.asset_id "
        "WHERE l.reservation_id = ? ORDER BY a.code",
        (reservation_id,),
    )


def is_deposit_refund(note: object) -> bool:
    return str(note).lower().startswith(DEPOSIT_REFUND_MARKER)


def customer_row(store: Store, customer_code: str) -> dict[str, Any]:
    code = require_code(customer_code, field="customer_code")
    row = store.fetch_one("SELECT * FROM customers WHERE code = ?", (code,))
    if row is None:
        raise NotFoundError(f"customer {code!r} does not exist", code="not_found")
    return row


def insert_charge(
    store: Store, rental_id: int, kind: str, amount_cents: int, note: str
) -> dict[str, Any]:
    """Insert one charge row and return it as stored."""
    kind = checked_choice(kind, CHARGE_KINDS, field="kind")
    rental_id = checked_id(rental_id, field="rental_id")
    amount_cents = checked_amount(amount_cents, field="amount_cents")
    note = checked_optional_text(note, field="note")
    # Typed here rather than a raw foreign-key failure at the insert.
    rental_row(store, rental_id)
    cursor = store.connection.execute(
        "INSERT INTO charges(rental_id, kind, amount_cents, note, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (rental_id, kind, amount_cents, note, format_instant(utc_now())),
    )
    row = store.fetch_one("SELECT * FROM charges WHERE id = ?", (cursor.lastrowid,))
    assert row is not None  # just inserted in this transaction
    return row


def insert_payment(
    store: Store,
    customer_id: int,
    rental_id: int | None,
    kind: str,
    amount_cents: int,
    method: str,
    note: str,
) -> dict[str, Any]:
    """Insert one payment row and return it joined with its customer code.

    The deposit-refund marker is refused here exactly as in the ledger's
    payment operation; only the deposit-refund operation may write it,
    through the private row helper, after its returned/cap checks.
    """
    kind = checked_choice(kind, (*PAYMENT_KINDS, "deposit"), field="kind")
    cleaned_note = checked_optional_text(note, field="note", max_length=600)
    if kind == "refund" and is_deposit_refund(cleaned_note):
        raise ValidationError(
            "deposit refunds go through refund_deposit, not insert_payment",
            code="bad_choice",
        )
    return insert_payment_row(store, customer_id, rental_id, kind, amount_cents, method, note)


def insert_payment_row(
    store: Store,
    customer_id: int,
    rental_id: int | None,
    kind: str,
    amount_cents: int,
    method: str,
    note: str,
) -> dict[str, Any]:
    kind = checked_choice(kind, (*PAYMENT_KINDS, "deposit"), field="kind")
    customer_id = checked_id(customer_id, field="customer_id")
    if rental_id is not None:
        rental_id = checked_id(rental_id, field="rental_id")
    amount_cents = checked_amount(amount_cents, field="amount_cents", minimum=1)
    method = checked_optional_text(method, field="method", max_length=60)
    # 600, not the usual 500: a deposit-refund note carries the marker
    # prefix in front of a note that may itself be 500 characters.
    note = checked_optional_text(note, field="note", max_length=600)
    # Typed here rather than raw foreign-key failures at the insert, and
    # a payment attributed to one customer on another's rental would
    # make the balance and the rental statement disagree.
    customer = store.fetch_one("SELECT code FROM customers WHERE id = ?", (customer_id,))
    if customer is None:
        raise NotFoundError(f"customer {customer_id} does not exist", code="not_found")
    if rental_id is not None:
        rental = rental_row(store, rental_id)
        if int(rental["customer_id"]) != customer_id:
            raise ConflictError(
                f"rental {rental_id} belongs to customer "
                f"{rental['customer_code']!r}, not {customer['code']!r}",
                code="rental_customer_mismatch",
            )
    cursor = store.connection.execute(
        "INSERT INTO payments(customer_id, rental_id, kind, amount_cents, method, note, "
        "created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            customer_id,
            rental_id,
            kind,
            amount_cents,
            method,
            note,
            format_instant(utc_now()),
        ),
    )
    row = store.fetch_one(
        "SELECT p.*, c.code AS customer_code FROM payments p "
        "JOIN customers c ON c.id = p.customer_id WHERE p.id = ?",
        (cursor.lastrowid,),
    )
    assert row is not None  # just inserted in this transaction
    return row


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
    # Summed in Python, not SQL SUM: each amount is within the storable
    # bound, but a long ledger's total can pass SQLite's signed 64-bit
    # sum and raise a raw integer-overflow error instead of answering.
    charges = store.fetch_all(
        "SELECT ch.amount_cents AS amount_cents FROM charges ch "
        "JOIN rentals rt ON rt.id = ch.rental_id "
        "JOIN reservations r ON r.id = rt.reservation_id WHERE r.customer_id = ?",
        (customer_id,),
    )
    payments = store.fetch_all(
        "SELECT kind, note, amount_cents FROM payments "
        "WHERE customer_id = ? AND kind IN ('payment', 'writeoff', 'refund')",
        (customer_id,),
    )
    # Counter sales on account with no rental are receivables of their
    # own; ones tied to a rental already sit in the charge total.
    account_sales = store.fetch_all(
        "SELECT total_cents FROM consumable_sales "
        "WHERE customer_id = ? AND settlement = 'account' AND charge_id IS NULL",
        (customer_id,),
    )
    total = sum(int(charge["amount_cents"]) for charge in charges)
    total += sum(int(sale["total_cents"]) for sale in account_sales)
    for payment in payments:
        if payment["kind"] == "refund" and is_deposit_refund(payment["note"]):
            continue
        if payment["kind"] == "refund":
            total += int(payment["amount_cents"])
        else:
            total -= int(payment["amount_cents"])
    return total


def deposit_refunded_cents(store: Store, rental_id: int) -> int:
    rental_id = checked_id(rental_id, field="rental_id")
    # Python sum for the same int64-overflow reason as the balance.
    rows = store.fetch_all(
        "SELECT note, amount_cents FROM payments WHERE rental_id = ? AND kind = 'refund'",
        (rental_id,),
    )
    return sum(int(row["amount_cents"]) for row in rows if is_deposit_refund(row["note"]))
