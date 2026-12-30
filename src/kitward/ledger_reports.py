"""Customer ledger reports: receivables aging and statements.

Split out of :mod:`kitward.reports` at the customer-ledger seam. Like the
reports there, these are read-only queries over the rental ledger, money
stays in integer cents, windows are half-open ``[starts_at, ends_at)``,
and instants may be aware datetimes or ISO-8601 text with an explicit
offset. Deposit custody money is never counted as settlement.
"""

from __future__ import annotations

from typing import Any

from kitward.errors import NotFoundError
from kitward.reports import Instant, _instant_text, _window, customer_balances
from kitward.store import Store
from kitward.validation import require_code

_AGING_BUCKETS = ("current", "days_1_30", "days_31_60", "days_61_90", "days_over_90")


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
    """Positive customer balances aged by the due date of each rental.

    Bucket rule: age is whole 24-hour days from a rental's ``due_at`` to
    ``as_of``. Not yet a full day past due (including rentals not due yet)
    is ``current``; then 1-30, 31-60, 61-90 and over 90 days. Exactly 30
    days past due is still ``days_1_30``; 31 days moves to ``days_31_60``.

    Payments are not always tied to a rental, so a customer's positive
    balance (as in :func:`customer_balances`, deposits excluded) is aged
    by allocating it to rentals oldest-due-first: each rental can carry
    at most its charges less settlements recorded against that rental,
    and unallocated settlements therefore clear the oldest debt first.
    Balance beyond every rental's net (for example an unallocated refund)
    has no due date and is aged ``current``. Customers who owe nothing
    are omitted. Bucket amounts always sum to the customer's balance.
    """
    as_of_moment, as_of_text = _instant_text(as_of, field="as_of")
    balances = {
        row["customer_code"]: row for row in customer_balances(store, only_outstanding=True)
    }
    rental_rows = store.fetch_all(
        """
        SELECT cu.code AS customer_code, rt.due_at AS due_at,
               COALESCE(SUM(c.amount_cents), 0) AS charges_cents,
               COALESCE((
                   SELECT SUM(CASE
                                  WHEN p.kind = 'refund'
                                       AND lower(p.note) LIKE 'deposit refund%'
                                  THEN 0
                                  WHEN p.kind = 'refund' THEN -p.amount_cents
                                  WHEN p.kind IN ('payment', 'writeoff')
                                  THEN p.amount_cents
                                  ELSE 0 END)
                   FROM payments p WHERE p.rental_id = rt.id
               ), 0) AS settled_cents
        FROM rentals rt
        JOIN reservations r ON r.id = rt.reservation_id
        JOIN customers cu ON cu.id = r.customer_id
        LEFT JOIN charges c ON c.rental_id = rt.id
        GROUP BY cu.code, rt.id, rt.due_at
        ORDER BY cu.code, rt.due_at, rt.id
        """
    )
    customers: list[dict[str, Any]] = []
    totals = {bucket: 0 for bucket in _AGING_BUCKETS}
    for code in sorted(balances):
        balance = int(balances[code]["balance_cents"])
        buckets = {bucket: 0 for bucket in _AGING_BUCKETS}
        remaining = balance
        oldest_due: str | None = None
        for row in rental_rows:
            if row["customer_code"] != code or remaining <= 0:
                continue
            capacity = int(row["charges_cents"]) - int(row["settled_cents"])
            if capacity <= 0:
                continue
            allocated = min(capacity, remaining)
            due_moment, _ = _instant_text(row["due_at"], field="due_at")
            age = int((as_of_moment - due_moment).total_seconds())
            buckets[_aging_bucket(age)] += allocated
            remaining -= allocated
            if oldest_due is None:
                oldest_due = row["due_at"]
        if remaining > 0:
            buckets["current"] += remaining
        for bucket in _AGING_BUCKETS:
            totals[bucket] += buckets[bucket]
        customers.append(
            {
                "customer_code": code,
                "name": balances[code]["name"],
                "balance_cents": balance,
                "oldest_due_at": oldest_due,
                **{f"{bucket}_cents": buckets[bucket] for bucket in _AGING_BUCKETS},
            }
        )
    return {
        "as_of": as_of_text,
        "customers": customers,
        "totals": {
            "balance_cents": sum(int(row["balance_cents"]) for row in customers),
            **{f"{bucket}_cents": totals[bucket] for bucket in _AGING_BUCKETS},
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
               custody_effect_cents, note, sort_group, source_id FROM (
            SELECT rt.checked_out_at AS at, 'deposit_held' AS kind,
                   rt.id AS rental_id, rt.deposit_held_cents AS amount_cents,
                   0 AS balance_effect_cents,
                   rt.deposit_held_cents AS custody_effect_cents,
                   '' AS note, 0 AS sort_group, rt.id AS source_id
            FROM rentals rt
            JOIN reservations r ON r.id = rt.reservation_id
            WHERE r.customer_id = ? AND rt.deposit_held_cents > 0
            UNION ALL
            SELECT c.created_at, c.kind, c.rental_id, c.amount_cents,
                   c.amount_cents, 0, c.note, 1, c.id
            FROM charges c
            JOIN rentals rt ON rt.id = c.rental_id
            JOIN reservations r ON r.id = rt.reservation_id
            WHERE r.customer_id = ?
            UNION ALL
            SELECT s.created_at, 'consumable', s.rental_id, s.total_cents,
                   s.total_cents, 0,
                   'consumable ' || i.code || ' x' || s.quantity, 1, s.id
            FROM consumable_sales s
            JOIN consumables i ON i.id = s.consumable_id
            WHERE s.customer_id = ? AND s.settlement = 'account'
              AND s.charge_id IS NULL
            UNION ALL
            SELECT p.created_at,
                   CASE WHEN p.kind = 'refund'
                             AND lower(p.note) LIKE 'deposit refund%'
                        THEN 'deposit_refund' ELSE p.kind END,
                   p.rental_id,
                   -p.amount_cents,
                   CASE WHEN p.kind = 'refund'
                             AND lower(p.note) LIKE 'deposit refund%' THEN 0
                        WHEN p.kind = 'refund' THEN p.amount_cents
                        ELSE -p.amount_cents END,
                   CASE WHEN p.kind = 'refund'
                             AND lower(p.note) LIKE 'deposit refund%'
                        THEN -p.amount_cents
                        WHEN p.kind = 'payment'
                             AND lower(trim(p.method)) = 'deposit'
                             AND lower(p.note) NOT LIKE
                                 'deposit applied to balance%'
                        THEN -p.amount_cents ELSE 0 END,
                   p.note,
                   CASE WHEN p.kind = 'refund'
                             AND lower(p.note) LIKE 'deposit refund%'
                        THEN 3 ELSE 2 END,
                   p.id
            FROM payments p
            WHERE p.customer_id = ? AND p.kind IN ('payment', 'writeoff', 'refund')
        )
        ORDER BY at, sort_group, source_id
        """,
        (int(customer["id"]),) * 4,
    )
    opening_balance = 0
    opening_custody = 0
    lines: list[dict[str, Any]] = []
    balance = 0
    custody = 0
    for row in rows:
        at = str(row["at"])
        if end_text is not None and at >= end_text:
            continue
        if start_text is not None and at < start_text:
            opening_balance += int(row["balance_effect_cents"])
            opening_custody += int(row["custody_effect_cents"])
            balance = opening_balance
            custody = opening_custody
            continue
        balance += int(row["balance_effect_cents"])
        custody += int(row["custody_effect_cents"])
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
