"""Customer wallet cohort loading.

Accumulates each customer's settlement position and deposit custody
from records created at or before the evaluation instant, with the
trailing-window movements counted beside. Custody is floored per
rental: a rental refunded beyond its deposit holds nothing, and the
excess is counted rather than netted against another rental.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.ledger_rows import DEPOSIT_REFUND_MARKER as DEPOSIT_REFUND_MARKER
from kitward.ledger_rows import owed_extra_by_customer, owed_outstanding
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant


def _is_deposit_refund(kind: str, note: str) -> bool:
    return kind == "refund" and note.lower().startswith(DEPOSIT_REFUND_MARKER)


class Wallet:
    """One customer's accumulated position at the evaluation instant."""

    def __init__(self) -> None:
        self.charges = 0
        self.owed_extra = 0
        self.payments = 0
        self.refunds = 0
        self.writeoffs = 0
        self.deposits_by_rental: dict[int | None, int] = {}
        self.deposit_refunds_by_rental: dict[int | None, int] = {}
        self.window = {
            "charges_cents": 0,
            "payments_cents": 0,
            "refunds_cents": 0,
            "writeoffs_cents": 0,
            "deposits_cents": 0,
            "deposit_refunds_cents": 0,
        }
        self.last_movement: datetime | None = None

    def note_movement(self, created: datetime) -> None:
        if self.last_movement is None or created > self.last_movement:
            self.last_movement = created

    @property
    def balance(self) -> int:
        return owed_outstanding(
            self.charges, self.owed_extra, self.payments + self.writeoffs - self.refunds
        )

    @property
    def deposits_taken(self) -> int:
        return sum(self.deposits_by_rental.values())

    @property
    def deposit_refunds(self) -> int:
        return sum(self.deposit_refunds_by_rental.values())

    def custody(self) -> tuple[int, int, int]:
        """Held custody, over-refunded excess, over-refunded rentals."""
        held = 0
        excess = 0
        rentals = 0
        keys = set(self.deposits_by_rental) | set(self.deposit_refunds_by_rental)
        for key in keys:
            net = self.deposits_by_rental.get(key, 0) - self.deposit_refunds_by_rental.get(key, 0)
            if net >= 0:
                held += net
            else:
                excess += -net
                rentals += 1
        return held, excess, rentals


def load(
    store: Store, moment: datetime, window_start: datetime
) -> tuple[list[dict[str, Any]], dict[str, Wallet], int]:
    customers: list[dict[str, Any]] = []
    wallets: dict[str, Wallet] = {}
    excluded = 0
    for row in store.fetch_all(
        "SELECT id, code, name, contact, credit_limit_cents, blocked, created_at "
        "FROM customers ORDER BY code"
    ):
        if parse_instant(row["created_at"]) > moment:
            excluded += 1
            continue
        customers.append(row)
        wallets[row["code"]] = Wallet()
    by_id = {int(row["id"]): wallets[row["code"]] for row in customers}

    for row in store.fetch_all(
        "SELECT res.customer_id AS customer_id, ch.amount_cents AS amount, "
        "ch.created_at AS created FROM charges ch "
        "JOIN rentals rt ON rt.id = ch.rental_id "
        "JOIN reservations res ON res.id = rt.reservation_id"
    ):
        wallet = by_id.get(int(row["customer_id"]))
        if wallet is None:
            continue
        created = parse_instant(row["created"])
        if created > moment:
            continue
        wallet.charges += int(row["amount"])
        wallet.note_movement(created)
        if created > window_start:
            wallet.window["charges_cents"] += int(row["amount"])

    for row in store.fetch_all(
        "SELECT customer_id, rental_id, kind, amount_cents, note, created_at FROM payments"
    ):
        wallet = by_id.get(int(row["customer_id"]))
        if wallet is None:
            continue
        created = parse_instant(row["created_at"])
        if created > moment:
            continue
        amount = int(row["amount_cents"])
        kind = str(row["kind"])
        rental_id = None if row["rental_id"] is None else int(row["rental_id"])
        wallet.note_movement(created)
        in_window = created > window_start
        if kind == "deposit":
            wallet.deposits_by_rental[rental_id] = (
                wallet.deposits_by_rental.get(rental_id, 0) + amount
            )
            if in_window:
                wallet.window["deposits_cents"] += amount
        elif _is_deposit_refund(kind, str(row["note"])):
            wallet.deposit_refunds_by_rental[rental_id] = (
                wallet.deposit_refunds_by_rental.get(rental_id, 0) + amount
            )
            if in_window:
                wallet.window["deposit_refunds_cents"] += amount
        elif kind == "payment":
            wallet.payments += amount
            if in_window:
                wallet.window["payments_cents"] += amount
        elif kind == "refund":
            wallet.refunds += amount
            if in_window:
                wallet.window["refunds_cents"] += amount
        elif kind == "writeoff":
            wallet.writeoffs += amount
            if in_window:
                wallet.window["writeoffs_cents"] += amount
    moment_text = format_instant(moment)
    for cid, extra in owed_extra_by_customer(store, moment_text).items():
        if cid in by_id:
            by_id[cid].owed_extra = extra
    return customers, wallets, excluded
