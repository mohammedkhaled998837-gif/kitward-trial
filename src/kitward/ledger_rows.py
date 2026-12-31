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
from zoneinfo import ZoneInfo

from kitward.errors import ConflictError, EnvironmentError_, NotFoundError, ValidationError
from kitward.money import format_money, percent_of, require_cents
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


def taxable_cents(charges: list[dict[str, Any]]) -> int:
    """Taxable part of charge rows: taxed lines and legacy NULL rows."""
    return sum(
        int(charge["amount_cents"])
        for charge in charges
        if charge.get("taxable") is None or int(charge["taxable"]) == 1
    )


def shop_tax_percent(store: Store) -> int | None:
    """The shop tax rate in force now, or None before setup."""
    row = store.fetch_one("SELECT tax_percent FROM shop_settings WHERE id = 1")
    return int(row["tax_percent"]) if row is not None else None


def _freeze(store: Store, sql: str, params: tuple[Any, ...]) -> None:
    """Pin a frozen figure with a rental; the first pin wins."""
    store.connection.execute(sql, (*params, format_instant(utc_now())))


def freeze_rental_tax(store: Store, rental_id: int, tax_percent: int) -> None:
    """Pin a rental to a tax rate; the first pin wins."""
    _freeze(
        store,
        "INSERT OR IGNORE INTO rental_tax(rental_id, tax_percent, frozen_at) VALUES (?, ?, ?)",
        (rental_id, tax_percent),
    )


def rental_tax(
    store: Store,
    rental_id: int,
    charges: list[dict[str, Any]] | None = None,
    *,
    as_of: str | None = None,
) -> dict[str, Any]:
    """Tax one rental carries at its stored rate, and that rate.

    The rate frozen in ``rental_tax`` at checkout is the only rate a
    balance ever reads: today's shop rate never rewrites a rental
    already out, and a rental with no stored rate is before tax
    (``tax_cents`` zero, named so) rather than taxed by guess. Tax
    falls on the taxable lines only, floored at zero when credits
    outweigh them, exactly as the invoice computes it.
    """
    rental_id = checked_id(rental_id, field="rental_id")
    percent = frozen_rental_tax_percent(store, rental_id)
    if percent is None:
        return {"tax_percent": None, "tax_cents": 0, "tax_status": "before tax"}
    if charges is None:
        charges = store.fetch_all(
            "SELECT amount_cents, taxable FROM charges WHERE rental_id = ? "
            "AND (? IS NULL OR created_at <= ?)",
            (rental_id, as_of, as_of),
        )
    taxable = taxable_cents(charges)
    return {
        "tax_percent": percent,
        "tax_cents": percent_of(taxable, percent) if taxable > 0 else 0,
        "tax_status": "incl. tax",
    }


def frozen_rental_tax_percent(store: Store, rental_id: int) -> int | None:
    """The tax rate frozen with a rental, or None if none was pinned."""
    row = store.fetch_one("SELECT tax_percent FROM rental_tax WHERE rental_id = ?", (rental_id,))
    return int(row["tax_percent"]) if row is not None else None


def freeze_rental_terms(store: Store, rental_id: int, terms_days: int) -> None:
    """Pin a rental's invoice to payment terms; the first pin wins."""
    _freeze(
        store,
        "INSERT OR IGNORE INTO rental_terms(rental_id, terms_days, frozen_at) VALUES (?, ?, ?)",
        (rental_id, terms_days),
    )


def frozen_rental_terms_days(
    store: Store, rental_id: int, fallback: int | None = None
) -> int | None:
    """The terms frozen with a rental, else ``fallback``.

    A frozen row that is not whole days is a read error by name:
    int() would truncate a restored 14.5 to terms nobody froze.
    """
    row = store.fetch_one("SELECT terms_days FROM rental_terms WHERE rental_id = ?", (rental_id,))
    if row is None:
        return fallback
    value = row["terms_days"]
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 365:
        raise EnvironmentError_(
            "stored terms_days is not a whole number the shop can read; "
            "this is a read error, not an empty shop",
            code="terms_read_failed",
        )
    return value


def freeze_rental_identity(store: Store, rental_id: int, shop_name: str, tz_name: str) -> None:
    """Pin a rental's invoice to a shop identity; the first pin wins."""
    _freeze(
        store,
        "INSERT OR IGNORE INTO rental_identity(rental_id, shop_name, timezone, "
        "frozen_at) VALUES (?, ?, ?, ?)",
        (rental_id, shop_name, tz_name),
    )


def frozen_rental_identity(
    store: Store,
    rental_id: int,
    fallback_name: str | None = None,
    fallback_tz: str | None = None,
) -> tuple[str | None, str | None]:
    """The shop name/timezone frozen with a rental, else the fallbacks."""
    row = store.fetch_one(
        "SELECT shop_name, timezone FROM rental_identity WHERE rental_id = ?",
        (rental_id,),
    )
    if row is None:
        return fallback_name, fallback_tz
    shop_name, tz_name = str(row["shop_name"]), str(row["timezone"])
    try:
        ZoneInfo(tz_name)
        readable = bool(shop_name.strip())
    except (KeyError, ValueError):
        readable = False
    if not readable:
        raise EnvironmentError_(
            "stored rental identity is not a shop name and timezone "
            "the shop can read; this is a read error, not an empty shop",
            code="identity_read_failed",
        )
    return shop_name, tz_name


def _scoped(
    sql: str,
    customer_column: str,
    rental_column: str,
    at_column: str,
    customer_id: int | None,
    rental_id: int | None,
    as_of: str | None,
    before: bool,
) -> tuple[str, tuple[Any, ...]]:
    """Append the owed scope filters shared by charges and payments."""
    params: list[Any] = []
    for column, value in ((customer_column, customer_id), (rental_column, rental_id)):
        if value is not None:
            sql += f" AND {column} = ?"
            params.append(value)
    if as_of is not None:
        sql += f" AND {at_column} {'<' if before else '<='} ?"
        params.append(as_of)
    return sql, tuple(params)


def _owed_charge_rows(
    store: Store,
    customer_id: int | None,
    rental_id: int | None,
    as_of: str | None,
    before: bool,
) -> list[dict[str, Any]]:
    sql, params = _scoped(
        "SELECT ch.rental_id AS rental_id, r.customer_id AS customer_id, "
        "ch.amount_cents AS amount_cents, ch.taxable AS taxable FROM charges ch "
        "JOIN rentals rt ON rt.id = ch.rental_id "
        "JOIN reservations r ON r.id = rt.reservation_id WHERE 1 = 1",
        "r.customer_id",
        "ch.rental_id",
        "ch.created_at",
        customer_id,
        rental_id,
        as_of,
        before,
    )
    return store.fetch_all(sql, params)


def tax_from_charge_rows(
    store: Store, charge_rows: list[dict[str, Any]]
) -> tuple[int, bool, dict[int, int]]:
    """Tax per rental from charge rows, at each rental's frozen rate."""
    by_rental: dict[int, list[dict[str, Any]]] = {}
    for row in charge_rows:
        by_rental.setdefault(int(row["rental_id"]), []).append(row)
    tax_cents = 0
    before_tax = not by_rental
    per_rental: dict[int, int] = {}
    for rid, rows in by_rental.items():
        tax = rental_tax(store, rid, rows)
        per_rental[rid] = int(tax["tax_cents"])
        tax_cents += per_rental[rid]
        before_tax = before_tax or tax["tax_status"] != "incl. tax"
    return tax_cents, before_tax, per_rental


def owed_detail(
    store: Store,
    *,
    customer_id: int | None = None,
    rental_id: int | None = None,
    as_of: str | None = None,
    before: bool = False,
) -> dict[str, Any]:
    """The one owed figure, tax included, for a customer or a rental.

    ``balance_cents`` is charges plus the tax each rental carries at
    its frozen rate, less payments and writeoffs, plus ordinary
    refunds. ``as_of`` is a stored-instant text bound (``before``
    makes it exclusive, for window reports ending at that instant):
    charges, account sales and payments after it do not count, so a
    report at a past instant keeps its figures. Revenue and profit
    stay before tax and never read this; owed, overdue, remaining
    and customer credit always do. Deposits held and deposit
    refunds are excluded: custody money neither settles charges
    when taken nor un-settles them when handed back.
    """
    if (customer_id is None) == (rental_id is None):
        raise ValidationError("owed needs exactly one of customer_id, rental_id", code="bad_owed")
    if customer_id is not None:
        customer_id = checked_id(customer_id, field="customer_id")
        if store.fetch_one("SELECT id FROM customers WHERE id = ?", (customer_id,)) is None:
            raise NotFoundError(f"customer {customer_id} does not exist", code="not_found")
    if rental_id is not None:
        rental_id = checked_id(rental_id, field="rental_id")
    charge_rows = _owed_charge_rows(store, customer_id, rental_id, as_of, before)
    charges_cents = sum(int(row["amount_cents"]) for row in charge_rows)
    tax_cents, before_tax, _ = tax_from_charge_rows(store, charge_rows)
    if customer_id is not None:
        bound = "<" if before else "<="
        account_sql = (
            "SELECT total_cents FROM consumable_sales WHERE customer_id = ? "
            "AND settlement = 'account' AND charge_id IS NULL"
        )
        params: tuple[Any, ...] = (customer_id,)
        if as_of is not None:
            account_sql += f" AND created_at {bound} ?"
            params = (customer_id, as_of)
        account_rows = store.fetch_all(account_sql, params)
        charges_cents += sum(int(row["total_cents"]) for row in account_rows)
        before_tax = before_tax or bool(account_rows)
    pay_sql, pay_params = _scoped(
        "SELECT kind, note, amount_cents FROM payments "
        "WHERE kind IN ('payment', 'writeoff', 'refund')",
        "customer_id",
        "rental_id",
        "created_at",
        customer_id,
        rental_id,
        as_of,
        before,
    )
    payments = store.fetch_all(pay_sql, pay_params)
    payments_cents = -sum(
        payment_balance_effect(p["kind"], p["note"], int(p["amount_cents"])) for p in payments
    )
    return {
        "charges_cents": charges_cents,
        "tax_cents": tax_cents,
        "tax_status": "before tax" if before_tax else "incl. tax",
        "payments_cents": payments_cents,
        "balance_cents": charges_cents + tax_cents - payments_cents,
    }


def owed_cents(
    store: Store,
    *,
    customer_id: int | None = None,
    rental_id: int | None = None,
    as_of: str | None = None,
    before: bool = False,
) -> int:
    """What is owed, tax included: see :func:`owed_detail`."""
    return int(
        owed_detail(
            store, customer_id=customer_id, rental_id=rental_id, as_of=as_of, before=before
        )["balance_cents"]
    )


def owed_outstanding(billed_cents: int, extra_cents: int, settled_cents: int) -> int:
    """Outstanding on billed charges: billed plus tax/account, less settled."""
    return billed_cents + extra_cents - settled_cents


def owed_extra_cents(row: dict[str, Any]) -> int:
    """Tax plus account sales a report row carries beside its charges.

    The one addition every owed figure makes to its before-tax
    charges, so reports cannot drift on what owed includes.
    """
    return int(row.get("tax_cents", 0)) + int(row.get("account_sales_cents", 0))


def _sum_by(pairs: Any) -> dict[int, int]:
    out: dict[int, int] = {}
    for key, cents in pairs:
        out[key] = out.get(key, 0) + cents
    return out


def tax_cents_by_customer(
    store: Store, as_of: str | None = None, *, before: bool = False
) -> dict[int, int]:
    """Frozen-rate tax per customer id, from the same owed rows.

    Window and cohort reports that already sum charges and payments
    add this tax part to their owed/outstanding/credit figure only;
    their revenue and profit figures stay before tax.
    """
    rows = _owed_charge_rows(store, None, None, as_of, before)
    _, _, per_rental = tax_from_charge_rows(store, rows)
    owner = {int(r["rental_id"]): int(r["customer_id"]) for r in rows}
    return _sum_by((owner[rid], tax) for rid, tax in per_rental.items())


def tax_cents_by_rental(
    store: Store, as_of: str | None = None, *, before: bool = False
) -> dict[int, int]:
    """Frozen-rate tax per rental id, from the same owed rows."""
    rows = _owed_charge_rows(store, None, None, as_of, before)
    return tax_from_charge_rows(store, rows)[2]


def customer_balance_detail(store: Store, customer_id: int) -> dict[str, Any]:
    """The one customer balance every surface reads, tax included."""
    return owed_detail(store, customer_id=customer_id)


def balance_for_customer_id(store: Store, customer_id: int) -> int:
    """What the customer owes, tax included: see the detail above."""
    return owed_cents(store, customer_id=customer_id)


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


def account_sales_by_customer(
    store: Store, as_of: str | None = None, *, before: bool = False
) -> dict[int, int]:
    """Account-sale receivables per customer id, from the owed rows.

    Counter sales on account with no rental are receivables before
    tax; reports whose balance sums only rental charges add this
    beside the tax part so their balance is the owed balance.
    """
    sql = (
        "SELECT customer_id, total_cents FROM consumable_sales "
        "WHERE settlement = 'account' AND charge_id IS NULL AND customer_id IS NOT NULL"
    )
    params: tuple[Any, ...] = ()
    if as_of is not None:
        sql += f" AND created_at {'<' if before else '<='} ?"
        params = (as_of,)
    return _sum_by(
        (int(row["customer_id"]), int(row["total_cents"])) for row in store.fetch_all(sql, params)
    )


def owed_extra_by_customer(
    store: Store, as_of: str | None = None, *, before: bool = False
) -> dict[int, int]:
    """Tax plus account sales per customer id, from the owed rows."""
    return _sum_by(
        [
            *tax_cents_by_customer(store, as_of, before=before).items(),
            *account_sales_by_customer(store, as_of, before=before).items(),
        ]
    )


def merge_owed_extra(
    store: Store, rows: list[dict[str, Any]], as_of: str | None = None, *, before: bool = False
) -> list[dict[str, Any]]:
    """Stamp tax/account-sales fields on customer rows for owed sums."""
    tax = tax_cents_by_customer(store, as_of, before=before)
    account = account_sales_by_customer(store, as_of, before=before)
    for row in rows:
        cid = int(row["customer_id"])
        row["tax_cents"] = tax.get(cid, 0)
        row["account_sales_cents"] = account.get(cid, 0)
    return rows


def tax_deltas(store: Store, charge_rows: list[dict[str, Any]]) -> list[tuple[dict[str, Any], int]]:
    """Each charge with the frozen-rate tax movement it causes.

    Cumulative tax per rental in row order, so a snapshot between
    charges carries exactly the tax of the charges it has seen and
    the deltas sum to the rental's tax.
    """
    taxable_by_rental: dict[int, list[dict[str, Any]]] = {}
    tax_seen: dict[int, int] = {}
    out: list[tuple[dict[str, Any], int]] = []
    for row in charge_rows:
        rental_id = int(row["rental_id"])
        rows = taxable_by_rental.setdefault(rental_id, [])
        rows.append({"amount_cents": row["amount_cents"], "taxable": row["taxable"]})
        tax_now = int(rental_tax(store, rental_id, rows)["tax_cents"])
        out.append((row, tax_now - tax_seen.get(rental_id, 0)))
        tax_seen[rental_id] = tax_now
    return out


def stamp_tax_by_reservation(
    store: Store, money_by: dict[int, dict[str, Any]], reservation_ids: list[int]
) -> None:
    """Stamp frozen-rate tax on reservation money rows, from owed rows.

    Billed stays before tax; the stamped ``tax_cents`` is what each
    reservation's outstanding figure adds.
    """
    if not reservation_ids:
        return
    marks = ", ".join("?" for _ in reservation_ids)
    rentals = store.fetch_all(
        "SELECT id AS rental_id, reservation_id FROM rentals "  # noqa: S608
        f"WHERE reservation_id IN ({marks})",
        tuple(reservation_ids),
    )
    per_reservation = _sum_by(
        (int(r["reservation_id"]), int(r["tax_cents"])) for r in stamp_tax_by_rental(store, rentals)
    )
    for reservation_id, tax in per_reservation.items():
        row = money_by.get(reservation_id)
        if row is not None:
            row["tax_cents"] = int(row.get("tax_cents", 0)) + tax


def stamp_tax_by_rental(
    store: Store, rows: list[dict[str, Any]], as_of: str | None = None
) -> list[dict[str, Any]]:
    """Stamp frozen-rate tax on rental rows for owed sums."""
    tax = tax_cents_by_rental(store, as_of)
    for row in rows:
        row["tax_cents"] = tax.get(int(row["rental_id"]), 0)
    return rows
