"""Property tests for money and ledger invariants under random operations.

The money laws run thousands of seeded cases; the ledger test drives a
fixed-seed random sequence of charges, payments, refunds, write-offs and
deposit refunds against a small in-test model, asserting after every
single operation that the stored balance, the rental statement and the
customer-balances report all agree with the model to the cent. Refusals
(over-refund, over-writeoff, over-deposit-refund) are part of the random
sequence and must leave every figure unchanged.
"""

# ruff: noqa: S311 -- seeded generators produce test cases, not secrets

from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone

import pytest

from conftest import seed_registry_fleet
from kitward import bookings, ledger, rentals, reports
from kitward.errors import ConflictError, ValidationError
from kitward.ledger import MAX_AMOUNT_CENTS, require_storable_cents
from kitward.money import format_money, parse_money, percent_of, split_evenly
from kitward.store import Store

UTC = timezone.utc
START = datetime(2026, 2, 2, 9, 0, tzinfo=UTC)


# ---------------------------------------------------------------------------
# Money laws
# ---------------------------------------------------------------------------


def test_percent_of_is_additive_within_one_cent() -> None:
    rng = random.Random(20260202)
    for _ in range(4000):
        first = rng.randint(-(10**9), 10**9)
        second = rng.randint(-(10**9), 10**9)
        percent = rng.randint(0, 200)
        combined = percent_of(first + second, percent)
        separate = percent_of(first, percent) + percent_of(second, percent)
        # Each rounding moves at most half a cent, so splitting the
        # amount before taking a percent can drift by at most one cent.
        assert abs(combined - separate) <= 1, (first, second, percent)


def test_percent_of_composition_stays_within_rounding() -> None:
    rng = random.Random(1357)
    for _ in range(3000):
        cents = rng.randint(0, 10**9)
        first = rng.randint(0, 100)
        second = rng.randint(0, 100)
        nested = percent_of(percent_of(cents, first), second)
        direct = percent_of(cents, first * second // 100) if first * second % 100 == 0 else None
        if direct is not None:
            assert abs(nested - direct) <= 1, (cents, first, second)
        # Two discounts in either order land within a cent of each other.
        swapped = percent_of(percent_of(cents, second), first)
        assert abs(nested - swapped) <= 1, (cents, first, second)


def test_split_evenly_prefixes_are_proportional() -> None:
    rng = random.Random(2468)
    for _ in range(3000):
        cents = rng.randint(0, 10**9)
        parts = rng.randint(1, 48)
        shares = split_evenly(cents, parts)
        running = 0
        for taken, share in enumerate(shares, start=1):
            running += share
            # After k of n shares, the running total is the exact
            # proportion rounded up by less than one cent per share.
            exact = cents * taken / parts
            assert exact - 1 < running < exact + parts, (cents, parts, taken)
        assert running == cents


def test_parse_money_accepts_only_canonical_spellings() -> None:
    rng = random.Random(97531)
    for _ in range(2000):
        cents = rng.randint(-(10**12), 10**12)
        text = format_money(cents)
        assert parse_money(text) == cents
        assert parse_money(f"  {text}  ") == cents
        # One decimal place is the same amount, spelled shorter.
        if cents % 10 == 0:
            assert parse_money(text[:-1]) == cents
        # No decimal point at all is whole units.
        if cents % 100 == 0:
            assert parse_money(str(cents // 100)) == cents
    for bad in ("1,000.00", "1e3", "1.234", ".5", "5.", "+5.00", "", "  ", "1 0", "--5"):
        with pytest.raises(ValidationError) as caught:
            parse_money(bad)
        assert caught.value.code == "bad_money", bad


def test_require_storable_cents_boundary() -> None:
    rng = random.Random(8642)
    for _ in range(1000):
        cents = rng.randint(-MAX_AMOUNT_CENTS, MAX_AMOUNT_CENTS)
        assert require_storable_cents(cents) == cents
        over = MAX_AMOUNT_CENTS + rng.randint(1, 10**9)
        for candidate in (over, -over):
            with pytest.raises(ValidationError) as caught:
                require_storable_cents(candidate)
            assert caught.value.code == "bad_money"
    assert require_storable_cents(MAX_AMOUNT_CENTS) == MAX_AMOUNT_CENTS
    assert require_storable_cents(-MAX_AMOUNT_CENTS) == -MAX_AMOUNT_CENTS


# ---------------------------------------------------------------------------
# Ledger under random operations
# ---------------------------------------------------------------------------


class LedgerModel:
    """The figures the ledger must reproduce after every operation."""

    def __init__(self, deposit_held: int) -> None:
        self.charges = 0
        self.settlements = 0  # payments + writeoffs - ordinary refunds
        self.net_cash = 0  # payments - ordinary refunds (refund cap)
        self.deposit_held = deposit_held
        self.deposit_refunded = 0

    @property
    def balance(self) -> int:
        return self.charges - self.settlements

    @property
    def deposit_remaining(self) -> int:
        return self.deposit_held - self.deposit_refunded


def _assert_ledger_agrees(store: Store, rental_id: int, model: LedgerModel) -> None:
    assert ledger.customer_balance_cents(store, "CUST-1") == model.balance
    statement = ledger.rental_statement(store, rental_id)
    assert statement["charges_cents"] == model.charges
    assert statement["payments_cents"] == model.settlements
    assert statement["balance_cents"] == model.balance
    assert statement["deposit_refunded_cents"] == model.deposit_refunded
    rows = {row["customer_code"]: row for row in reports.customer_balances(store)}
    row = rows["CUST-1"]
    assert row["charges_cents"] == model.charges
    assert row["payments_cents"] == model.settlements
    assert row["balance_cents"] == model.balance
    assert row["deposit_held_cents"] == model.deposit_remaining


def test_ledger_invariants_under_random_operations(store: Store, actor: str) -> None:
    seed_registry_fleet(store, actor, ["GEN-1"])
    draft = bookings.create_reservation(
        store, actor, "CUST-1", START, START + timedelta(days=2), asset_codes=["GEN-1"]
    )
    bookings.confirm_reservation(store, actor, int(draft["id"]))
    deposit = 50000
    rental = rentals.checkout(store, actor, int(draft["id"]), START, deposit_held_cents=deposit)
    rental_id = int(rental["id"])
    model = LedgerModel(deposit)
    # Checkout charges the quoted two days at 100.00 and holds the deposit.
    model.charges = 20000
    _assert_ledger_agrees(store, rental_id, model)

    rng = random.Random(20261226)
    returned = False
    refusals = 0
    for step in range(600):
        if step == 300 and not returned:
            rentals.return_rental(store, actor, rental_id, START + timedelta(days=2))
            returned = True
            _assert_ledger_agrees(store, rental_id, model)
            continue
        operation = rng.choice(
            ("charge", "charge", "payment", "payment", "refund", "writeoff", "deposit_refund")
        )
        amount = rng.randint(1, 30000)
        if operation == "charge":
            signed = amount if rng.random() < 0.8 else -amount
            ledger.add_charge(store, actor, rental_id, rng.choice(ledger.CHARGE_KINDS), signed)
            model.charges += signed
        elif operation == "payment":
            ledger.record_payment(store, actor, "CUST-1", amount, rental_id=rental_id)
            model.settlements += amount
            model.net_cash += amount
        elif operation == "refund":
            if amount > model.net_cash:
                with pytest.raises(ConflictError) as caught:
                    ledger.record_payment(
                        store, actor, "CUST-1", amount, kind="refund", rental_id=rental_id
                    )
                assert caught.value.code == "refund_exceeds_payments"
                refusals += 1
            else:
                ledger.record_payment(
                    store, actor, "CUST-1", amount, kind="refund", rental_id=rental_id
                )
                model.settlements -= amount
                model.net_cash -= amount
        elif operation == "writeoff":
            if amount > max(model.balance, 0):
                with pytest.raises(ConflictError) as caught:
                    ledger.record_payment(
                        store, actor, "CUST-1", amount, kind="writeoff", rental_id=rental_id
                    )
                assert caught.value.code == "writeoff_exceeds_balance"
                refusals += 1
            else:
                ledger.record_payment(
                    store, actor, "CUST-1", amount, kind="writeoff", rental_id=rental_id
                )
                model.settlements += amount
        else:  # deposit_refund
            if not returned:
                with pytest.raises(Exception) as caught:
                    ledger.refund_deposit(store, actor, rental_id, amount)
                assert getattr(caught.value, "code", None) == "not_returned"
                refusals += 1
            elif amount > model.deposit_remaining:
                with pytest.raises(ConflictError) as caught:
                    ledger.refund_deposit(store, actor, rental_id, amount)
                assert caught.value.code == "deposit_exceeded"
                refusals += 1
            else:
                before = model.balance
                ledger.refund_deposit(store, actor, rental_id, amount)
                model.deposit_refunded += amount
                # Custody money going home never moves the balance.
                assert model.balance == before
        _assert_ledger_agrees(store, rental_id, model)
    # The sequence really exercised the refusal paths, not only success.
    assert refusals >= 20
    assert returned
    # Settling whatever remains (or refunding credit) reaches exactly
    # zero: no cent is stranded by the random history.
    if model.balance > 0:
        ledger.record_payment(store, actor, "CUST-1", model.balance, rental_id=rental_id)
        model.settlements += model.balance
        model.net_cash += model.balance
    elif model.balance < 0:
        credit = -model.balance
        assert credit <= model.net_cash
        ledger.record_payment(store, actor, "CUST-1", credit, kind="refund", rental_id=rental_id)
        model.settlements -= credit
        model.net_cash -= credit
    assert model.balance == 0
    _assert_ledger_agrees(store, rental_id, model)
