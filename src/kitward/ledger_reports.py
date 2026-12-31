"""Customer ledger reports: receivables aging and statements.

Split out of :mod:`kitward.reports` at the customer-ledger seam. Like the
reports there, these are read-only queries over the rental ledger, money
stays in integer cents, windows are half-open ``[starts_at, ends_at)``,
and instants may be aware datetimes or ISO-8601 text with an explicit
offset. Deposit custody money is never counted as settlement.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from kitward.deposit_balance import correction_releases_custody
from kitward.errors import NotFoundError
from kitward.ledger_rows import is_deposit_method, is_deposit_refund, rental_tax, taxable_cents
from kitward.money import percent_of
from kitward.reports import Instant, _instant_text, _window
from kitward.store import Store
from kitward.validation import require_code

_AGING_BUCKETS = ("current", "days_1_30", "days_31_60", "days_61_90", "days_over_90")


def _bucket_cents(buckets: dict[str, int]) -> dict[str, int]:
    """Bucket amounts under their ``<bucket>_cents`` report keys."""
    return {f"{bucket}_cents": buckets[bucket] for bucket in _AGING_BUCKETS}


def _aging_bucket(age_seconds: int) -> str:
    """Bucket by whole 24-hour days past due; under one day is current."""
    days = age_seconds // 86400
    if days <= 0:
        return "current"
    if days <= 30:
        return "days_1_30"
    if days <= 60:
        return "days_31_60"
    if days <= 90:
        return "days_61_90"
    return "days_over_90"


def receivables_aging(store: Store, as_of: Instant) -> dict[str, Any]:
    """Positive customer balances aged by the due date of each charge.

    Only movements recorded at or before ``as_of`` count, so the report
    agrees with a statement closing at ``as_of``: a correction recorded
    in April never rewrites the March reading. Each positive charge
    ages from the later of its rental's ``due_at`` and its own date, so
    correcting an old debt upward does not age the increase with the
    unchanged part, and the unchanged part keeps its first date.
    A negative charge reduces its rental's newest buckets first, so a
    correction never makes the unchanged part of an old debt younger:
    correcting 300.00 due in December down to 290.00 in March leaves
    290.00 aged from December, and correcting it up to 320.00 ages
    only the 20.00 increase from March. Settlements recorded against
    a rental reduce that rental's oldest buckets first; a correction
    larger than its rental, like an unallocated settlement, leaves
    the oldest debt standing and clears the newest first, so the
    buckets still sum to the statement balance. Allocation order is
    each layer's aging date, never the order layers were appended
    while reading charges and payments, so a refund layer reopening
    an older rental is not cleared before a genuinely newer debt. A
    refund tied to a rental reopens that debt at its due date, so it
    never makes the debt younger either. An ordinary refund with no
    charge behind it has no due date and is aged ``current``. Bucket
    rule: whole 24-hour days past the aging date; under one day is
    ``current``, then 1-30, 31-60, 61-90 and over 90 days. Customers
    who owe nothing at ``as_of`` are omitted, and bucket amounts always
    sum to the customer's balance at ``as_of``.
    """
    as_of_moment, as_of_text = _instant_text(as_of, field="as_of")
    charge_rows = store.fetch_all(
        """
        SELECT cu.code AS customer_code, cu.name AS name, rt.id AS rental_id,
               rt.due_at AS due_at, c.amount_cents AS amount_cents,
               c.taxable AS taxable, c.created_at AS at
        FROM charges c
        JOIN rentals rt ON rt.id = c.rental_id
        JOIN reservations r ON r.id = rt.reservation_id
        JOIN customers cu ON cu.id = r.customer_id
        WHERE c.created_at <= ?
        ORDER BY cu.code, c.created_at, c.id
        """,
        (as_of_text,),
    )
    sale_rows = store.fetch_all(
        """
        SELECT cu.code AS customer_code, cu.name AS name,
               s.total_cents AS amount_cents, s.created_at AS at
        FROM consumable_sales s
        JOIN customers cu ON cu.id = s.customer_id
        WHERE s.settlement = 'account' AND s.charge_id IS NULL
          AND s.created_at <= ?
        ORDER BY cu.code, s.created_at, s.id
        """,
        (as_of_text,),
    )
    payment_rows = store.fetch_all(
        """
        SELECT cu.code AS customer_code, cu.name AS name, p.rental_id AS rental_id,
               p.kind AS kind, p.note AS note, p.amount_cents AS amount_cents,
               p.created_at AS at, rt.due_at AS due_at
        FROM payments p
        JOIN customers cu ON cu.id = p.customer_id
        LEFT JOIN rentals rt ON rt.id = p.rental_id
        WHERE p.created_at <= ?
        ORDER BY cu.code, p.created_at, p.id
        """,
        (as_of_text,),
    )
    # Per customer: list of [bucket, rental_id or None, due_at or None, cents]
    # kept oldest-aging-date first so reductions clear the oldest debt.
    entries: dict[str, list[list[Any]]] = {}
    names: dict[str, str] = {}

    def bucket_for(aging_moment: Any) -> str:
        age = int((as_of_moment - aging_moment).total_seconds())
        return _aging_bucket(age)

    def add_layer(
        row: dict[str, Any],
        bucket: str,
        rental_id: int | None,
        due_at: str | None,
        amount: int,
        aging_moment: Any,
    ) -> None:
        code = str(row["customer_code"])
        names.setdefault(code, str(row["name"]))
        entries.setdefault(code, []).append([bucket, rental_id, due_at, amount, aging_moment])

    def reduce(code: str, rental_id: Any, amount: int, newest_first: bool = False) -> int:
        """Take ``amount`` off entries; return what is left.

        A settlement tied to a rental clears that rental's oldest
        debt. A negative charge clears its rental's newest debt
        first, so correcting an old debt never makes the unchanged
        part younger. An unallocated settlement leaves the oldest
        debt standing and clears the newest first, as the allocation
        always has.
        """
        # Order by aging date, not append order: refund layers are
        # appended while payments are read, after the charge layers
        # were sorted, so list position is not debt age.
        ordered = sorted(entries.get(code, []), key=lambda entry: entry[4], reverse=newest_first)
        for entry in ordered:
            if amount <= 0:
                break
            if rental_id is not None and entry[1] != rental_id:
                continue
            taken = min(int(entry[3]), amount)
            entry[3] = int(entry[3]) - taken
            amount -= taken
        return amount

    def reduce_rental_then_newest(
        code: str, rental_id: int, amount: int, newest_first: bool
    ) -> None:
        """Reduce one rental, then clear any leftover newest-first.

        A correction or settlement larger than its rental is customer
        credit against the newest debt, never dropped excess and
        never taken off the oldest debt standing.
        """
        leftover = reduce(code, rental_id, amount, newest_first=newest_first)
        if leftover:
            reduce(code, None, leftover, newest_first=True)

    # Positive charges first, corrections after: a correction dated
    # before the charge it corrects still counts against it, exactly
    # as the statement counts both.
    for row in charge_rows:
        amount = int(row["amount_cents"])
        if amount < 0:
            continue
        due_moment, _ = _instant_text(row["due_at"], field="due_at")
        charge_moment, _ = _instant_text(row["at"], field="created_at")
        aging_moment = max(due_moment, charge_moment)
        add_layer(
            row,
            bucket_for(aging_moment),
            int(row["rental_id"]),
            str(row["due_at"]),
            amount,
            aging_moment,
        )
    # Tax is debt of its rental at the stored rate, aged with the
    # newest taxable charge that carries it, so buckets sum to the
    # one balance (charges plus tax less settlements) at as_of.
    tax_by_rental: dict[int, list[dict[str, Any]]] = {}
    for row in charge_rows:
        tax_by_rental.setdefault(int(row["rental_id"]), []).append(row)
    for taxed_rental_id, rows in tax_by_rental.items():
        tax = rental_tax(store, taxed_rental_id, rows)
        if int(tax["tax_cents"]) <= 0:
            continue
        taxable_rows = [row for row in rows if row["taxable"] is None or int(row["taxable"]) == 1]
        latest = max(taxable_rows, key=lambda row: str(row["at"]))
        due_moment, _ = _instant_text(latest["due_at"], field="due_at")
        charge_moment, _ = _instant_text(latest["at"], field="created_at")
        aging_moment = max(due_moment, charge_moment)
        add_layer(
            latest,
            bucket_for(aging_moment),
            taxed_rental_id,
            str(latest["due_at"]),
            int(tax["tax_cents"]),
            aging_moment,
        )
    for row in sale_rows:
        sale_moment, _ = _instant_text(row["at"], field="created_at")
        add_layer(row, bucket_for(sale_moment), None, None, int(row["amount_cents"]), sale_moment)
    # Every positive layer first -- charges, sales and refunds -- then
    # every reduction, negative charges and settlements alike.
    # Allocation is on the net balance: a reduction recorded before a
    # later refund is customer credit against that refund layer, never
    # dropped excess, and never taken off an older debt while the
    # newer refund layer it should clear does not exist yet.
    for row in payment_rows:
        if str(row["kind"]) != "refund":
            continue
        if is_deposit_refund(row["note"]):
            continue  # custody money, never settlement
        amount = int(row["amount_cents"])
        rental_id = int(row["rental_id"]) if row["rental_id"] is not None else None
        # A refund tied to a rental reopens that same debt, so it
        # ages from the rental's due date, never from the refund
        # date: giving money back must not make an old debt younger.
        # Only an unallocated refund has no due date.
        _instant_text(row["at"], field="created_at")
        if rental_id is not None and row["due_at"] is not None:
            due_moment, _ = _instant_text(row["due_at"], field="due_at")
            add_layer(
                row, bucket_for(due_moment), rental_id, str(row["due_at"]), amount, due_moment
            )
        else:
            # No due date: this layer is newer than every rental
            # layer, even one due in the future, so an unallocated
            # settlement clears it before any rental debt.
            newest = datetime.max.replace(tzinfo=timezone.utc)
            add_layer(row, "current", None, None, amount, newest)
    for row in charge_rows:
        amount = int(row["amount_cents"])
        if amount >= 0:
            continue
        reduce_rental_then_newest(str(row["customer_code"]), int(row["rental_id"]), -amount, True)
    for row in payment_rows:
        kind = str(row["kind"])
        if kind not in ("payment", "writeoff"):
            continue
        code = str(row["customer_code"])
        names.setdefault(code, str(row["name"]))
        amount = int(row["amount_cents"])
        rental_id = int(row["rental_id"]) if row["rental_id"] is not None else None
        if rental_id is None:
            reduce(code, None, amount, newest_first=True)
        else:
            reduce_rental_then_newest(code, rental_id, amount, False)
    customers: list[dict[str, Any]] = []
    totals = {bucket: 0 for bucket in _AGING_BUCKETS}
    for code in sorted(entries):
        buckets = {bucket: 0 for bucket in _AGING_BUCKETS}
        oldest_due: str | None = None
        for bucket, _rental_id, due_at, cents, _moment in entries[code]:
            if int(cents) <= 0:
                continue
            buckets[str(bucket)] += int(cents)
            if due_at is not None and (oldest_due is None or str(due_at) < oldest_due):
                oldest_due = str(due_at)
        balance = sum(buckets.values())
        if balance <= 0:
            continue
        for bucket in _AGING_BUCKETS:
            totals[bucket] += buckets[bucket]
        customers.append(
            {
                "customer_code": code,
                "name": names[code],
                "balance_cents": balance,
                "oldest_due_at": oldest_due,
                **_bucket_cents(buckets),
            }
        )
    return {
        "as_of": as_of_text,
        "customers": customers,
        "totals": {
            "balance_cents": sum(int(row["balance_cents"]) for row in customers),
            **_bucket_cents(totals),
        },
    }


def customer_statement(
    store: Store,
    customer_code: str,
    starts_at: Instant | None = None,
    ends_at: Instant | None = None,
) -> dict[str, Any]:
    """Chronological ledger for one customer, custody money kept separate.

    Lines merge charges, settlement payments (payments and write-offs
    reduce the balance, ordinary refunds increase it) and custody lines:
    ``deposit_held`` at each checkout for the deposit recorded on the
    rental, and ``deposit_refund`` for refunds carrying the deposit
    marker. Custody lines move ``custody_held_cents`` only; their
    ``balance_effect_cents`` is zero, so the running balance is exactly
    what the customer owes. ``amount_cents`` is signed as presented
    (charges and deposits held positive; settlements, ordinary refunds
    and deposit refunds negative, as money leaving the till), while
    ``balance_effect_cents`` carries the effect on what is owed.

    The optional window is half-open ``[starts_at, ends_at)``; either
    bound may be given alone. Movements before ``starts_at`` fold into
    ``opening_balance_cents`` and ``opening_custody_held_cents`` so the
    running figures stay absolute, and the closing balance matches
    :func:`customer_balances` when no end bound cuts movements off.
    Same-instant lines order deposit held, then charges, then
    settlements, then deposit refunds.
    """
    code = require_code(customer_code, field="customer_code")
    customer = store.fetch_one("SELECT id, name FROM customers WHERE code = ?", (code,))
    if customer is None:
        raise NotFoundError(f"no customer with code {code!r}", code="customer_not_found")
    start_text: str | None = None
    end_text: str | None = None
    if starts_at is not None and ends_at is not None:
        start_text, end_text, _ = _window(starts_at, ends_at)
    elif starts_at is not None:
        _, start_text = _instant_text(starts_at, field="starts_at")
    elif ends_at is not None:
        _, end_text = _instant_text(ends_at, field="ends_at")
    rows = store.fetch_all(
        """
        SELECT at, kind, rental_id, amount_cents, balance_effect_cents,
               custody_effect_cents, note, method, sort_group, source_id FROM (
            SELECT rt.checked_out_at AS at, 'deposit_held' AS kind,
                   rt.id AS rental_id, rt.deposit_held_cents AS amount_cents,
                   0 AS balance_effect_cents,
                   rt.deposit_held_cents AS custody_effect_cents,
                   '' AS note, '' AS method, 0 AS sort_group, rt.id AS source_id
            FROM rentals rt
            JOIN reservations r ON r.id = rt.reservation_id
            WHERE r.customer_id = ? AND rt.deposit_held_cents > 0
            UNION ALL
            SELECT c.created_at, c.kind, c.rental_id, c.amount_cents,
                   c.amount_cents, 0, c.note, '', 1, c.id
            FROM charges c
            JOIN rentals rt ON rt.id = c.rental_id
            JOIN reservations r ON r.id = rt.reservation_id
            WHERE r.customer_id = ?
            UNION ALL
            SELECT s.created_at, 'consumable', s.rental_id, s.total_cents,
                   s.total_cents, 0,
                   'consumable ' || i.code || ' x' || s.quantity, '', 1, s.id
            FROM consumable_sales s
            JOIN consumables i ON i.id = s.consumable_id
            WHERE s.customer_id = ? AND s.settlement = 'account'
              AND s.charge_id IS NULL
            UNION ALL
            SELECT created_at,
                   CASE WHEN deposit_refund THEN 'deposit_refund' ELSE kind END,
                   rental_id,
                   -amount_cents,
                   CASE WHEN deposit_refund THEN 0
                        WHEN kind = 'refund' THEN amount_cents
                        ELSE -amount_cents END,
                   CASE WHEN deposit_refund THEN -amount_cents
                        WHEN kind = 'payment'
                             AND lower(trim(method)) = 'deposit'
                             AND lower(note) NOT LIKE
                                 'deposit applied to balance%'
                        THEN -amount_cents ELSE 0 END,
                   note, method,
                   CASE WHEN deposit_refund THEN 3 ELSE 2 END,
                   id
            FROM (
                SELECT p.*,
                       p.kind = 'refund'
                           AND lower(p.note) LIKE 'deposit refund%'
                           AS deposit_refund
                FROM payments p
                WHERE p.customer_id = ? AND p.kind IN ('payment', 'writeoff', 'refund')
            )
        )
        ORDER BY at, sort_group, source_id
        """,
        (int(customer["id"]),) * 4,
    )
    # Tax lines: the tax each rental carries at its stored rate is
    # part of the same balance, dated with the newest taxable
    # charge it falls on. A window opening carries the tax on
    # charges before it; the window line is only the change, so
    # opening and closing both match the one balance.
    tax_rows = store.fetch_all(
        "SELECT c.rental_id AS rental_id, c.amount_cents AS amount_cents, "
        "c.taxable AS taxable, c.created_at AS at, t.tax_percent AS tax_percent "
        "FROM charges c JOIN rentals rt ON rt.id = c.rental_id "
        "JOIN reservations r ON r.id = rt.reservation_id "
        "LEFT JOIN rental_tax t ON t.rental_id = c.rental_id "
        "WHERE r.customer_id = ? ORDER BY c.created_at, c.id",
        (int(customer["id"]),),
    )
    by_rental: dict[int, list[dict[str, Any]]] = {}
    for tax_row in tax_rows:
        by_rental.setdefault(int(tax_row["rental_id"]), []).append(tax_row)
    for rental_id, rental_rows in by_rental.items():
        percent = rental_rows[0]["tax_percent"]
        if percent is None:
            continue

        def tax_before(
            bound: str | None,
            rows: list[dict[str, Any]] = rental_rows,
            rate: int = int(percent),
        ) -> int:
            taxable = taxable_cents(
                [row for row in rows if bound is None or str(row["at"]) < bound]
            )
            return percent_of(taxable, rate) if taxable > 0 else 0

        def latest_taxable(
            bound: str | None,
            floor: str | None = None,
            rows: list[dict[str, Any]] = rental_rows,
        ) -> str | None:
            moments = [
                str(row["at"])
                for row in rows
                if (row["taxable"] is None or int(row["taxable"]) == 1)
                and (bound is None or str(row["at"]) < bound)
                and (floor is None or str(row["at"]) >= floor)
            ]
            return max(moments) if moments else None

        opening_tax = tax_before(start_text) if start_text is not None else 0
        closing_tax = tax_before(end_text)
        pieces = []
        if start_text is not None and opening_tax:
            at = latest_taxable(start_text)
            if at is not None:
                pieces.append((at, opening_tax))
        delta = closing_tax - opening_tax
        if delta:
            at = latest_taxable(end_text, start_text) or latest_taxable(end_text)
            if at is not None:
                pieces.append((at, delta))
        for at, amount in pieces:
            rows.append(
                {
                    "at": at,
                    "kind": "tax",
                    "rental_id": rental_id,
                    "amount_cents": amount,
                    "balance_effect_cents": amount,
                    "custody_effect_cents": 0,
                    "note": f"tax {int(percent)}%",
                    "method": "",
                    "sort_group": 1,
                    "source_id": 10**12 + rental_id,
                }
            )
    rows.sort(key=lambda row: (str(row["at"]), int(row["sort_group"]), int(row["source_id"])))
    opening_balance = 0
    opening_custody = 0
    lines: list[dict[str, Any]] = []
    balance = 0
    custody = 0
    # Deposit kept against a balance leaves custody when it is
    # applied; a payment correction by deposit (or no method)
    # releases it back, deposit-first per rental, exactly as the
    # deposit balance reads it, while a correction handed back by
    # a real method undoes a real payment and releases nothing.
    # Without the release the statement custody stays spent after
    # the correction and a later full deposit refund closes it
    # negative.
    applied_by_rental: dict[int, int] = {}

    def adjust_applied(rental_id: int, delta: int) -> None:
        applied_by_rental[rental_id] = applied_by_rental.get(rental_id, 0) + delta

    for row in rows:
        at = str(row["at"])
        if end_text is not None and at >= end_text:
            continue
        custody_effect = int(row["custody_effect_cents"])
        rental_id = row["rental_id"]
        if rental_id is not None and row["kind"] == "payment":
            if is_deposit_method(row["method"]):
                # Statement amounts are signed negative for payments, so
                # the applied part grows by the amount handed over.
                adjust_applied(int(rental_id), -int(row["amount_cents"]))
        elif (
            rental_id is not None
            and row["kind"] == "refund"
            and str(row["note"]).strip().lower().startswith("payment correction")
            and correction_releases_custody(row["method"])
        ):
            released = min(applied_by_rental.get(int(rental_id), 0), -int(row["amount_cents"]))
            adjust_applied(int(rental_id), -released)
            custody_effect += released
        balance += int(row["balance_effect_cents"])
        custody += custody_effect
        if start_text is not None and at < start_text:
            opening_balance = balance
            opening_custody = custody
            continue
        lines.append(
            {
                "at": at,
                "kind": row["kind"],
                "rental_id": int(row["rental_id"]) if row["rental_id"] is not None else None,
                "amount_cents": int(row["amount_cents"]),
                "balance_effect_cents": int(row["balance_effect_cents"]),
                "running_balance_cents": balance,
                "custody_held_cents": custody,
                "note": row["note"],
            }
        )
    if not lines:
        balance = opening_balance
        custody = opening_custody
    return {
        "customer_code": code,
        "name": customer["name"],
        "starts_at": start_text,
        "ends_at": end_text,
        "opening_balance_cents": opening_balance,
        "opening_custody_held_cents": opening_custody,
        "lines": lines,
        "closing_balance_cents": balance,
        "closing_custody_held_cents": custody,
    }
