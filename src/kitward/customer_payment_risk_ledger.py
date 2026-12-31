"""FIFO ledger replay behind customer payment-risk scoring.

Charges and settlements replay first-in-first-out, so arrears
age measures real open lots, not the net balance. A credit
charge settles oldest lots but is not cash; an ordinary refund
reverses newest cash first and reopens those lots; a refund
beyond all cash received opens a synthetic lot, so
``open - unallocated == balance`` always holds. Deposits and
deposit refunds are custody beside settlement, never netted.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from kitward.asset_report_support import DAY_SECONDS as SECONDS_PER_DAY
from kitward.ledger_rows import tax_cents_by_rental
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant


@dataclass
class Lot:
    """One positive charge (or excess refund) and what remains open."""

    created_at: datetime
    open_cents: int
    cash_portions: list[tuple[datetime, int]] = field(default_factory=list)


@dataclass
class Ledger:
    """FIFO replay of one customer's charges and settlements."""

    lots: list[Lot] = field(default_factory=list)
    pool: list[tuple[str, datetime, int]] = field(default_factory=list)
    gross_cents: int = 0
    credit_cents: int = 0
    cash_paid_cents: int = 0
    refund_cents: int = 0
    writeoff_cents: int = 0
    custody_cents: int = 0
    tax_cents: int = 0
    account_cents: int = 0

    def _apply(self, kind: str, at: datetime, cents: int) -> None:
        """Settle oldest open lots; park any excess in the pool."""
        remaining = cents
        for lot in self.lots:
            if remaining == 0:
                break
            if lot.open_cents == 0:
                continue
            taken = min(lot.open_cents, remaining)
            lot.open_cents -= taken
            remaining -= taken
            if kind == "cash":
                lot.cash_portions.append((at, taken))
        if remaining:
            self.pool.append((kind, at, remaining))

    def _open_lot(self, at: datetime, amount_cents: int) -> None:
        """Open a lot; waiting settlement keeps its original instant."""
        lot = Lot(created_at=at, open_cents=amount_cents)
        self.lots.append(lot)
        while self.pool and lot.open_cents:
            kind, paid_at, cents = self.pool[0]
            taken = min(lot.open_cents, cents)
            lot.open_cents -= taken
            if kind == "cash":
                lot.cash_portions.append((paid_at, taken))
            if taken == cents:
                self.pool.pop(0)
            else:
                self.pool[0] = (kind, paid_at, cents - taken)

    def charge(self, at: datetime, amount_cents: int) -> None:
        if amount_cents < 0:
            self.credit_cents += -amount_cents
            self._apply("credit", at, -amount_cents)
            return
        if amount_cents == 0:
            return
        self.gross_cents += amount_cents
        self._open_lot(at, amount_cents)

    def charge_owed(self, at: datetime, amount_cents: int, *, tax: bool) -> None:
        """An owed lot that is not billed revenue: tax or account sale.

        Gross/net billed stay before tax; the lot still ages and
        settles FIFO so open, overdue and balance include it.
        """
        if amount_cents <= 0:
            return
        if tax:
            self.tax_cents += amount_cents
        else:
            self.account_cents += amount_cents
        self._open_lot(at, amount_cents)

    def settle(self, kind: str, at: datetime, cents: int) -> None:
        if kind == "cash":
            self.cash_paid_cents += cents
        else:
            self.writeoff_cents += cents
        self._apply(kind, at, cents)

    def refund(self, at: datetime, cents: int) -> None:
        """Reverse newest cash first; excess opens a synthetic lot."""
        self.refund_cents += cents
        remaining = cents
        # Unallocated cash goes back before allocated cash.
        for index in range(len(self.pool) - 1, -1, -1):
            if remaining == 0:
                break
            kind, paid_at, pooled = self.pool[index]
            if kind != "cash":
                continue
            taken = min(pooled, remaining)
            remaining -= taken
            if taken == pooled:
                self.pool.pop(index)
            else:
                self.pool[index] = (kind, paid_at, pooled - taken)
        for lot in reversed(self.lots):
            while remaining and lot.cash_portions:
                paid_at, portion = lot.cash_portions[-1]
                taken = min(portion, remaining)
                remaining -= taken
                lot.open_cents += taken
                if taken == portion:
                    lot.cash_portions.pop()
                else:
                    lot.cash_portions[-1] = (paid_at, portion - taken)
        if remaining:
            self.lots.append(Lot(created_at=at, open_cents=remaining))

    @property
    def open_cents(self) -> int:
        return sum(lot.open_cents for lot in self.lots)

    @property
    def unallocated_cents(self) -> int:
        return sum(cents for _kind, _at, cents in self.pool)

    @property
    def balance_cents(self) -> int:
        net_billed = self.gross_cents - self.credit_cents
        settled = self.cash_paid_cents - self.refund_cents + self.writeoff_cents
        return net_billed + self.tax_cents + self.account_cents - settled

    def paid_within_30_cents(self) -> int:
        return sum(
            cents
            for lot in self.lots
            for paid_at, cents in lot.cash_portions
            if (paid_at - lot.created_at).total_seconds() <= 30 * SECONDS_PER_DAY
        )


def load(store: Store, moment: datetime) -> tuple[list[dict[str, Any]], dict[str, Ledger], int]:
    """Customers at the instant plus their replayed ledgers."""
    as_of = format_instant(moment)
    customers = store.fetch_all(
        "SELECT code, name, contact, credit_limit_cents, blocked, created_at"
        " FROM customers WHERE created_at <= ? ORDER BY code",
        (as_of,),
    )
    excluded_row = store.fetch_one(
        "SELECT COUNT(*) AS n FROM customers WHERE created_at > ?", (as_of,)
    )
    excluded = int(excluded_row["n"]) if excluded_row else 0
    ledgers: dict[str, Ledger] = {str(row["code"]): Ledger() for row in customers}

    # One event stream; charges before settlements at an instant.
    events = store.fetch_all(
        "SELECT ch.created_at AS at, 0 AS ord, ch.id AS id, c.code AS code,"
        " 'charge' AS kind, ch.amount_cents AS amount, '' AS note FROM charges ch"
        " JOIN rentals r ON r.id = ch.rental_id"
        " JOIN reservations res ON res.id = r.reservation_id"
        " JOIN customers c ON c.id = res.customer_id"
        " WHERE ch.created_at <= ? AND r.checked_out_at <= ? AND c.created_at <= ?"
        " UNION ALL"
        " SELECT p.created_at, 1, p.id, c.code, p.kind, p.amount_cents, p.note"
        " FROM payments p JOIN customers c ON c.id = p.customer_id"
        " WHERE p.created_at <= ? AND c.created_at <= ?"
        " ORDER BY at, ord, id",
        (as_of, as_of, as_of, as_of, as_of),
    )
    for event in events:
        ledger = ledgers.get(str(event["code"]))
        if ledger is None:
            continue
        at = parse_instant(str(event["at"]), field="created_at")
        kind, amount, note = str(event["kind"]), int(event["amount"]), str(event["note"])
        if kind == "charge":
            ledger.charge(at, amount)
        elif kind in ("payment", "writeoff"):
            ledger.settle("cash" if kind == "payment" else kind, at, amount)
        elif kind == "deposit":
            ledger.custody_cents += amount
        elif kind == "refund" and note.lower().startswith("deposit refund"):
            ledger.custody_cents -= amount
        elif kind == "refund":
            ledger.refund(at, amount)

    def owed_lot(code: Any, at: Any, cents: int, tax: bool) -> None:
        ledger = ledgers.get(str(code))
        if cents and ledger is not None:
            ledger.charge_owed(parse_instant(str(at), field="created_at"), cents, tax=tax)

    # Tax lots at each rental's last charge instant, account-sale
    # lots at their sale instant: owed, never billed revenue.
    tax_by_rental = tax_cents_by_rental(store, as_of)
    if tax_by_rental:
        for row in store.fetch_all(
            "SELECT ch.rental_id AS rental_id, c.code AS code, "
            "MAX(ch.created_at) AS last_at FROM charges ch "
            "JOIN rentals r ON r.id = ch.rental_id "
            "JOIN reservations res ON res.id = r.reservation_id "
            "JOIN customers c ON c.id = res.customer_id "
            "WHERE ch.created_at <= ? AND r.checked_out_at <= ? "
            "GROUP BY ch.rental_id, c.code",
            (as_of, as_of),
        ):
            owed_lot(row["code"], row["last_at"], tax_by_rental.get(int(row["rental_id"]), 0), True)
    for row in store.fetch_all(
        "SELECT c.code AS code, s.total_cents AS amount, s.created_at AS at "
        "FROM consumable_sales s JOIN customers c ON c.id = s.customer_id "
        "WHERE s.settlement = 'account' AND s.charge_id IS NULL AND s.created_at <= ?",
        (as_of,),
    ):
        owed_lot(row["code"], row["at"], int(row["amount"]), False)
    return customers, ledgers, excluded
