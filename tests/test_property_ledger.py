"""Deep property tests for ledger invariants across customers and rentals.

Where the money property suite drives one customer on one rental, this
suite drives three customers (one with no rentals at all), three
rentals, allocated and unallocated settlements, and every refusal the
ledger can raise, against an exact in-test model. After every single
operation the customer balance, each rental statement, the row-level
recomputation of those statements, the balance decomposition into
statement balances less unallocated settlements, the custody bounds,
and the charge/payment/audit row counts must all agree to the cent.
Refusals are part of the sequence and must leave a full snapshot of
every figure and row count unchanged.

Separate laws pin what a random walk cannot: splitting an amount into
parts and reordering independent operations changes nothing but row
counts; each cap (refund, writeoff, deposit) admits its exact boundary
and refuses one cent past it; the deposit-refund marker classifies
custody money by exact prefix rules; and amounts at and past the
storable bound stay exact or refuse typed, never raw.
"""

# ruff: noqa: S311 -- seeded generators produce test cases, not secrets

from __future__ import annotations

import random
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from conftest import (
    assert_validation_refusals,
    at,
    audit_actions,
    audit_count,
    insert_asset,
    insert_category,
    insert_customer,
    insert_depot,
    insert_returned_rental,
    raises_code,
    stamp,
    unchanged,
)
from kitward import ledger
from kitward.errors import ConflictError, ValidationError
from kitward.store import Store

ACTOR = "tester"
CUSTOMERS = ("CUST-1", "CUST-2", "CUST-3")
# Rental 1 and 2 belong to CUST-1, rental 3 to CUST-2; CUST-3 has none,
# so every settlement of theirs is unallocated by construction.
RENTAL_CUSTOMER = {1: "CUST-1", 2: "CUST-1", 3: "CUST-2"}
DEPOSIT_HELD = {1: 50_000, 2: 30_000, 3: 40_000}
CUSTOMER_RENTALS: dict[str, tuple[int, ...]] = {"CUST-1": (1, 2), "CUST-2": (3,), "CUST-3": ()}
MARKER = "deposit refund"


def seed_world(store: Store) -> dict[str, int]:
    """Three customers and three returned rentals with known deposits."""
    depot_id = insert_depot(store, "NORTH")
    category_id = insert_category(store, "POWER")
    customer_ids = {code: insert_customer(store, code) for code in CUSTOMERS}
    for rental_id, code in RENTAL_CUSTOMER.items():
        asset_id = insert_asset(store, f"GEN-{rental_id}", depot_id, category_id)
        insert_returned_rental(
            store,
            rental_id,
            customer_ids[code],
            [asset_id],
            checked_out_at=stamp(at()),
            due_at=stamp(at(days=2)),
            deposit_held_cents=DEPOSIT_HELD[rental_id],
        )
    return customer_ids


def snapshot(store: Store) -> tuple[Any, ...]:
    """Every figure a refusal must leave exactly as it found it."""
    balances = tuple(ledger.customer_balance_cents(store, code) for code in CUSTOMERS)
    statements = tuple(
        (
            statement["charges_cents"],
            statement["payments_cents"],
            statement["balance_cents"],
            statement["deposit_refunded_cents"],
        )
        for statement in (ledger.rental_statement(store, rental_id) for rental_id in (1, 2, 3))
    )
    charge_count = store.fetch_one("SELECT COUNT(*) AS n FROM charges")
    payment_count = store.fetch_one("SELECT COUNT(*) AS n FROM payments")
    assert charge_count is not None and payment_count is not None
    counts = (int(charge_count["n"]), int(payment_count["n"]))
    return balances, statements, counts, audit_count(store)


# ---------------------------------------------------------------------------
# The exact model
# ---------------------------------------------------------------------------


@dataclass
class CustomerModel:
    charges: int = 0
    allocated: dict[int, int] = field(default_factory=dict)  # rental -> settlements
    unallocated: int = 0  # settlements with no rental named
    net_cash: int = 0  # payments less ordinary refunds

    @property
    def refundable(self) -> int:
        # An ordinary refund returns only overpaid money, capped at the
        # credit balance and at net cash actually received.
        return min(self.net_cash, max(-self.balance, 0))

    @property
    def settlements(self) -> int:
        return sum(self.allocated.values()) + self.unallocated

    @property
    def balance(self) -> int:
        return self.charges - self.settlements


@dataclass
class Model:
    customers: dict[str, CustomerModel] = field(
        default_factory=lambda: {code: CustomerModel() for code in CUSTOMERS}
    )
    rental_charges: dict[int, int] = field(default_factory=lambda: {1: 0, 2: 0, 3: 0})
    deposit_refunded: dict[int, int] = field(default_factory=lambda: {1: 0, 2: 0, 3: 0})
    charge_rows: int = 0
    payment_rows: int = 0
    audits: int = 0

    def settle(self, code: str, rental_id: int | None, effect: int) -> None:
        customer = self.customers[code]
        if rental_id is None:
            customer.unallocated += effect
        else:
            customer.allocated[rental_id] = customer.allocated.get(rental_id, 0) + effect


def _row_settlements(payments: list[dict[str, Any]]) -> int:
    """Statement settlements recomputed from the raw payment rows."""
    total = 0
    for payment in payments:
        note = str(payment["note"]).lower()
        if payment["kind"] == "refund" and note.startswith(MARKER):
            continue  # custody money returned, never a settlement
        if payment["kind"] == "refund":
            total -= int(payment["amount_cents"])
        elif payment["kind"] in ledger.PAYMENT_KINDS:
            total += int(payment["amount_cents"])
    return total


def assert_agrees(store: Store, model: Model) -> None:
    statements = {}
    for rental_id in (1, 2, 3):
        statement = ledger.rental_statement(store, rental_id)
        statements[rental_id] = statement
        owner = model.customers[RENTAL_CUSTOMER[rental_id]]
        assert statement["charges_cents"] == model.rental_charges[rental_id]
        assert statement["payments_cents"] == owner.allocated.get(rental_id, 0)
        assert statement["balance_cents"] == (
            statement["charges_cents"] - statement["payments_cents"]
        )
        assert statement["deposit_refunded_cents"] == model.deposit_refunded[rental_id]
        # The headline figures are the rows, recomputed independently,
        # and the rows arrive oldest first with no id repeated.
        assert (
            sum(int(row["amount_cents"]) for row in statement["charges"])
            == (statement["charges_cents"])
        )
        assert _row_settlements(statement["payments"]) == statement["payments_cents"]
        for rows in (statement["charges"], statement["payments"]):
            ids = [int(row["id"]) for row in rows]
            assert ids == sorted(ids) and len(set(ids)) == len(ids)
        # Custody can never be over-returned, whatever the sequence did.
        assert 0 <= model.deposit_refunded[rental_id] <= DEPOSIT_HELD[rental_id]
    for code in CUSTOMERS:
        customer = model.customers[code]
        balance = ledger.customer_balance_cents(store, code)
        assert balance == customer.balance
        # The decomposition law: a balance is its statement balances
        # less whatever was settled without naming a rental. For
        # CUST-3, with no rentals, the balance is exactly the negative
        # of the unallocated settlements.
        statement_total = sum(
            int(statements[rental_id]["balance_cents"]) for rental_id in CUSTOMER_RENTALS[code]
        )
        assert balance == statement_total - customer.unallocated
        assert customer.net_cash >= 0
    # Nothing is created or lost between customers.
    assert sum(ledger.customer_balance_cents(store, code) for code in CUSTOMERS) == (
        sum(model.rental_charges.values())
        - sum(customer.settlements for customer in model.customers.values())
    )
    counts = snapshot(store)
    assert counts[2] == (model.charge_rows, model.payment_rows)
    assert counts[3] == model.audits


def _amount_near_cap(rng: random.Random, cap: int) -> int:
    """Amounts that probe a cap: inside it, on it, and one cent past."""
    roll = rng.random()
    if 1 <= cap <= 60_000 and roll < 0.15:
        return cap
    if 0 <= cap <= 60_000 and roll < 0.30:
        return cap + 1
    if roll < 0.40:
        return 1
    return rng.randint(1, 20_000)


def test_ledger_model_across_customers_rentals_and_refusals(store: Store) -> None:
    seed_world(store)
    model = Model()
    assert_agrees(store, model)
    rng = random.Random(20261226)
    done: dict[str, int] = {}
    refused: dict[str, int] = {}

    def tally(table: dict[str, int], name: str) -> None:
        table[name] = table.get(name, 0) + 1

    operations = (
        ("charge",) * 4
        + ("payment",) * 3
        + ("refund",) * 2
        + ("writeoff",) * 2
        + ("deposit_refund", "forged_marker", "mismatch")
    )
    for _step in range(900):
        operation = rng.choice(operations)
        before = snapshot(store)
        if operation == "charge":
            rental_id = rng.choice((1, 2, 3))
            amount = rng.randint(1, 40_000)
            signed = amount if rng.random() < 0.75 else -amount
            ledger.add_charge(store, ACTOR, rental_id, rng.choice(ledger.CHARGE_KINDS), signed)
            model.rental_charges[rental_id] += signed
            model.customers[RENTAL_CUSTOMER[rental_id]].charges += signed
            model.charge_rows += 1
            model.audits += 1
            tally(done, operation)
        elif operation in ("payment", "refund", "writeoff"):
            code = rng.choice(CUSTOMERS)
            customer = model.customers[code]
            rentals = CUSTOMER_RENTALS[code]
            rental_id = rng.choice((*rentals, None)) if rentals else None
            if operation == "payment":
                amount = rng.randint(1, 15_000)
                ledger.record_payment(store, ACTOR, code, amount, rental_id=rental_id)
                model.settle(code, rental_id, amount)
                customer.net_cash += amount
                tally(done, operation)
            elif operation == "refund":
                amount = _amount_near_cap(rng, customer.refundable)
                if amount > customer.refundable:
                    with raises_code(ConflictError, "refund_exceeds_payments"):
                        ledger.record_payment(
                            store, ACTOR, code, amount, kind="refund", rental_id=rental_id
                        )
                    assert snapshot(store) == before
                    tally(refused, operation)
                    assert_agrees(store, model)
                    continue
                ledger.record_payment(
                    store, ACTOR, code, amount, kind="refund", rental_id=rental_id
                )
                model.settle(code, rental_id, -amount)
                customer.net_cash -= amount
                tally(done, operation)
            else:  # writeoff
                amount = _amount_near_cap(rng, max(customer.balance, 0))
                if amount > max(customer.balance, 0):
                    with raises_code(ConflictError, "writeoff_exceeds_balance"):
                        ledger.record_payment(
                            store, ACTOR, code, amount, kind="writeoff", rental_id=rental_id
                        )
                    assert snapshot(store) == before
                    tally(refused, operation)
                    assert_agrees(store, model)
                    continue
                ledger.record_payment(
                    store, ACTOR, code, amount, kind="writeoff", rental_id=rental_id
                )
                model.settle(code, rental_id, amount)
                # A writeoff forgives debt that exists; it can zero a
                # balance but never push it into manufactured credit.
                assert customer.balance >= 0
                tally(done, operation)
            model.payment_rows += 1
            model.audits += 1
        elif operation == "deposit_refund":
            rental_id = rng.choice((1, 2, 3))
            remaining = DEPOSIT_HELD[rental_id] - model.deposit_refunded[rental_id]
            amount = _amount_near_cap(rng, remaining)
            if amount > remaining:
                with raises_code(ConflictError, "deposit_exceeded"):
                    ledger.refund_deposit(store, ACTOR, rental_id, amount)
                assert snapshot(store) == before
                tally(refused, operation)
                assert_agrees(store, model)
                continue
            balance_before = ledger.customer_balance_cents(store, RENTAL_CUSTOMER[rental_id])
            result = ledger.refund_deposit(store, ACTOR, rental_id, amount)
            model.deposit_refunded[rental_id] += amount
            assert result["deposit_refunded_cents"] == model.deposit_refunded[rental_id]
            assert result["deposit_remaining_cents"] == remaining - amount
            # Custody money going home never moves what is owed.
            assert (
                ledger.customer_balance_cents(store, RENTAL_CUSTOMER[rental_id]) == balance_before
            )
            model.payment_rows += 1
            model.audits += 1
            tally(done, operation)
        elif operation == "forged_marker":
            # The custody marker cannot be written through the general
            # refund path, in any capitalisation, however small.
            note = rng.choice(
                ("deposit refund", "Deposit Refund: forged", "DEPOSIT REFUND", "deposit refunds")
            )
            with raises_code(ValidationError, "bad_choice"):
                ledger.record_payment(
                    store, ACTOR, "CUST-1", 1, kind="refund", rental_id=1, note=note
                )
            assert snapshot(store) == before
            tally(refused, operation)
        else:  # mismatch: money named for one customer on another's rental
            with raises_code(ConflictError, "rental_customer_mismatch"):
                ledger.record_payment(store, ACTOR, "CUST-2", 100, rental_id=1)
            assert snapshot(store) == before
            tally(refused, operation)
        assert_agrees(store, model)

    # The walk really exercised every path, success and refusal alike.
    assert done["charge"] >= 120
    assert done["payment"] >= 90
    assert done["refund"] >= 25
    assert done["writeoff"] >= 15
    assert done["deposit_refund"] >= 5
    assert sum(refused.values()) >= 50
    assert refused["forged_marker"] >= 10
    assert refused["mismatch"] >= 10
    # Every deposit was eventually handed back to the cent or refused
    # past its cap; no custody cent is stranded in the model.
    for rental_id in (1, 2, 3):
        remaining = DEPOSIT_HELD[rental_id] - model.deposit_refunded[rental_id]
        if remaining:
            ledger.refund_deposit(store, ACTOR, rental_id, remaining)
            model.deposit_refunded[rental_id] += remaining
            model.payment_rows += 1
            model.audits += 1
    assert_agrees(store, model)


# ---------------------------------------------------------------------------
# Splitting and reordering change row counts, never figures
# ---------------------------------------------------------------------------


def _parts(amount: int, count: int) -> list[int]:
    base, extra = divmod(amount, count)
    return [base + 1] * extra + [base] * (count - extra)


def _figures(store: Store) -> tuple[Any, ...]:
    return snapshot(store)[:2]  # balances and statement totals, not counts


def test_splitting_and_reordering_preserve_every_figure(tmp_path: Path) -> None:
    lump = Store.open(tmp_path / "lump.db")
    split = Store.open(tmp_path / "split.db")
    try:
        seed_world(lump)
        seed_world(split)
        # One history, written whole and in order.
        ledger.add_charge(lump, ACTOR, 1, "rental", 30_001)
        ledger.add_charge(lump, ACTOR, 2, "other", 10_002)
        # Pay 43_004 against 40_003 of charges so the 3_001 refund is
        # genuine overpayment; a later 16_000 charge restores the debt
        # the final figures assert. (The refund used to be taken while
        # money was still owed, handing settled money back twice.)
        ledger.record_payment(lump, ACTOR, "CUST-1", 36_003, rental_id=1)
        ledger.record_payment(lump, ACTOR, "CUST-1", 7_001)
        ledger.record_payment(lump, ACTOR, "CUST-1", 3_001, kind="refund")
        ledger.add_charge(lump, ACTOR, 1, "other", 16_000)
        ledger.record_payment(lump, ACTOR, "CUST-1", 5_002, kind="writeoff", rental_id=2)
        ledger.refund_deposit(lump, ACTOR, 1, 12_345)
        ledger.add_charge(lump, ACTOR, 3, "rental", 9_001)
        ledger.record_payment(lump, ACTOR, "CUST-2", 9_001, rental_id=3)
        ledger.refund_deposit(lump, ACTOR, 3, DEPOSIT_HELD[3])
        # The same history split into parts, kinds permuted, and the
        # independent operations reordered (custody first, charges
        # reversed); caps are still respected at every step.
        for part in _parts(12_345, 4):
            ledger.refund_deposit(split, ACTOR, 1, part)
        for part in _parts(DEPOSIT_HELD[3], 3):
            ledger.refund_deposit(split, ACTOR, 3, part)
        for part in _parts(9_001, 2):
            ledger.add_charge(split, ACTOR, 3, "damage", part)
        for part in _parts(10_002, 3):
            ledger.add_charge(split, ACTOR, 2, "cleaning", part)
        for part in _parts(30_001, 5):
            ledger.add_charge(split, ACTOR, 1, "late", part)
        for part in _parts(7_001, 2):
            ledger.record_payment(split, ACTOR, "CUST-1", part)
        for part in _parts(36_003, 4):
            ledger.record_payment(split, ACTOR, "CUST-1", part, rental_id=1)
        for part in _parts(9_001, 3):
            ledger.record_payment(split, ACTOR, "CUST-2", part, rental_id=3)
        for part in _parts(3_001, 2):
            ledger.record_payment(split, ACTOR, "CUST-1", part, kind="refund")
        for part in _parts(16_000, 2):
            ledger.add_charge(split, ACTOR, 1, "other", part)
        for part in _parts(5_002, 2):
            ledger.record_payment(split, ACTOR, "CUST-1", part, kind="writeoff", rental_id=2)
        assert _figures(split) == _figures(lump)
        # Exact known figures, not only equality between the two.
        assert ledger.customer_balance_cents(lump, "CUST-1") == 10_998
        assert ledger.customer_balance_cents(lump, "CUST-2") == 0
        assert ledger.rental_statement(lump, 1)["balance_cents"] == 9_998
        assert ledger.rental_statement(lump, 2)["balance_cents"] == 5_000
        # Only the row counts differ, by exactly the splits made.
        lump_counts = snapshot(lump)[2]
        split_counts = snapshot(split)[2]
        assert lump_counts == (4, 7)
        assert split_counts == (12, 20)
    finally:
        lump.close()
        split.close()


# ---------------------------------------------------------------------------
# Caps admit their exact boundary and refuse one cent past it
# ---------------------------------------------------------------------------


def test_each_cap_admits_its_boundary_and_refuses_one_cent_past(store: Store) -> None:
    seed_world(store)
    ledger.add_charge(store, ACTOR, 1, "rental", 50_000)
    ledger.record_payment(store, ACTOR, "CUST-1", 80_000, rental_id=1)
    assert ledger.customer_balance_cents(store, "CUST-1") == -30_000

    # Refund cap is the overpayment: 30_000 exactly, not 30_001. (It
    # used to be net cash received, so settled money came back twice.)
    with unchanged(store, snapshot), raises_code(ConflictError, "refund_exceeds_payments"):
        ledger.record_payment(store, ACTOR, "CUST-1", 30_001, kind="refund")
    ledger.record_payment(store, ACTOR, "CUST-1", 30_000, kind="refund")
    assert ledger.customer_balance_cents(store, "CUST-1") == 0
    with raises_code(ConflictError, "refund_exceeds_payments"):
        ledger.record_payment(store, ACTOR, "CUST-1", 1, kind="refund")

    # A writeoff neither restores refundable cash nor is restored by a
    # refund: after a fresh 50_000 charge and 10_000 paid, the caps are
    # independent.
    ledger.add_charge(store, ACTOR, 1, "other", 50_000)
    ledger.record_payment(store, ACTOR, "CUST-1", 10_000)
    assert ledger.customer_balance_cents(store, "CUST-1") == 40_000
    with unchanged(store, snapshot), raises_code(ConflictError, "writeoff_exceeds_balance"):
        ledger.record_payment(store, ACTOR, "CUST-1", 40_001, kind="writeoff")
    ledger.record_payment(store, ACTOR, "CUST-1", 40_000, kind="writeoff")
    assert ledger.customer_balance_cents(store, "CUST-1") == 0
    with raises_code(ConflictError, "writeoff_exceeds_balance"):
        ledger.record_payment(store, ACTOR, "CUST-1", 1, kind="writeoff")
    # After the writeoff nothing is overpaid, so nothing is refundable
    # until a fresh overpayment exists; then exactly that comes back.
    with raises_code(ConflictError, "refund_exceeds_payments"):
        ledger.record_payment(store, ACTOR, "CUST-1", 1, kind="refund")
    ledger.record_payment(store, ACTOR, "CUST-1", 10_000)
    ledger.record_payment(store, ACTOR, "CUST-1", 10_000, kind="refund")
    assert ledger.customer_balance_cents(store, "CUST-1") == 0

    # Deposit cap is the amount held, reached in parts or at once.
    with unchanged(store, snapshot), raises_code(ConflictError, "deposit_exceeded"):
        ledger.refund_deposit(store, ACTOR, 1, DEPOSIT_HELD[1] + 1)
    ledger.refund_deposit(store, ACTOR, 1, 20_000)
    result = ledger.refund_deposit(store, ACTOR, 1, 30_000)
    assert result["deposit_remaining_cents"] == 0
    assert ledger.customer_balance_cents(store, "CUST-1") == 0
    with raises_code(ConflictError, "deposit_exceeded"):
        ledger.refund_deposit(store, ACTOR, 1, 1)


# ---------------------------------------------------------------------------
# The custody marker classifies by exact prefix, nothing looser
# ---------------------------------------------------------------------------


def test_marker_classification_is_exact_prefix_only(store: Store) -> None:
    customer_ids = seed_world(store)
    ledger.add_charge(store, ACTOR, 1, "rental", 100_000)
    ledger.record_payment(store, ACTOR, "CUST-1", 50_000, rental_id=1)
    assert ledger.customer_balance_cents(store, "CUST-1") == 50_000

    # Anything whose stripped, lowercased note starts with the marker
    # is a forged custody refund through the general path.
    for note in (
        "deposit refund",
        "Deposit Refund: forged",
        "  deposit refund  ",
        "deposit refunds",
        "DEPOSIT REFUNDXYZ",
    ):
        before = snapshot(store)
        with raises_code(ValidationError, "bad_choice"):
            ledger.record_payment(store, ACTOR, "CUST-1", 100, kind="refund", note=note)
        assert snapshot(store) == before, note
    # Near misses are ordinary refunds and move the balance exactly.
    # Overpay first: an ordinary refund returns only overpaid money.
    ledger.record_payment(store, ACTOR, "CUST-1", 100_000, rental_id=1)
    assert ledger.customer_balance_cents(store, "CUST-1") == -50_000
    for note in ("deposit-refund", "refund of deposit", "x deposit refund", "deposit  refund"):
        before_balance = ledger.customer_balance_cents(store, "CUST-1")
        ledger.record_payment(store, ACTOR, "CUST-1", 100, kind="refund", rental_id=1, note=note)
        assert ledger.customer_balance_cents(store, "CUST-1") == before_balance + 100, note
    assert ledger.customer_balance_cents(store, "CUST-1") == -49_600

    # The marker only classifies refunds: a payment or writeoff that
    # merely mentions it is a settlement like any other. A fresh charge
    # restores debt for the writeoff to forgive.
    ledger.record_payment(store, ACTOR, "CUST-1", 5_000, rental_id=1, note="deposit refund")
    assert ledger.customer_balance_cents(store, "CUST-1") == -54_600
    ledger.add_charge(store, ACTOR, 1, "other", 100_000)
    ledger.record_payment(
        store, ACTOR, "CUST-1", 400, kind="writeoff", rental_id=1, note="Deposit Refund"
    )
    assert ledger.customer_balance_cents(store, "CUST-1") == 45_000
    assert ledger.rental_statement(store, 1)["deposit_refunded_cents"] == 0

    # A deposit-kind row is custody taken, not settlement, whatever
    # its note says, and it does not consume the refundable deposit.
    statement_before = ledger.rental_statement(store, 1)
    ledger.insert_payment(store, customer_ids["CUST-1"], 1, "deposit", 7_777, "", "deposit refund")
    statement = ledger.rental_statement(store, 1)
    assert statement["payments_cents"] == statement_before["payments_cents"]
    assert statement["deposit_refunded_cents"] == 0
    assert ledger.customer_balance_cents(store, "CUST-1") == 45_000

    # Rows already in the tables (written before the guard, or by
    # hand) classify by the same prefix rule when read back: a marker
    # refund is custody out, an ordinary refund is settlement back.
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO payments(customer_id, rental_id, kind, amount_cents, method, "
            "note, created_at) VALUES (?, 1, 'refund', 6666, '', 'DePoSiT ReFuNd: old', ?)",
            (customer_ids["CUST-1"], stamp(at())),
        )
        conn.execute(
            "INSERT INTO payments(customer_id, rental_id, kind, amount_cents, method, "
            "note, created_at) VALUES (?, 1, 'refund', 1111, '', 'goodwill', ?)",
            (customer_ids["CUST-1"], stamp(at())),
        )
    statement = ledger.rental_statement(store, 1)
    assert statement["deposit_refunded_cents"] == 6_666
    assert statement["payments_cents"] == statement_before["payments_cents"] - 1_111
    assert ledger.customer_balance_cents(store, "CUST-1") == 46_111


# ---------------------------------------------------------------------------
# Amount bounds: exact at the limit, typed past it, never raw
# ---------------------------------------------------------------------------


def test_amount_bounds_are_exact_and_refusals_typed(store: Store) -> None:
    seed_world(store)
    limit = ledger.MAX_AMOUNT_CENTS
    # The bound is per row, not per balance: two maximal rows sum
    # exactly in Python integers, past any 64-bit total.
    ledger.add_charge(store, ACTOR, 1, "other", limit)
    ledger.add_charge(store, ACTOR, 1, "other", 1)
    assert ledger.customer_balance_cents(store, "CUST-1") == limit + 1
    ledger.record_payment(store, ACTOR, "CUST-1", limit, rental_id=1)
    assert ledger.customer_balance_cents(store, "CUST-1") == 1
    # A second maximal payment overpays by limit - 1: refunding one
    # cent past that is refused, the exact overpayment comes back.
    ledger.record_payment(store, ACTOR, "CUST-1", limit, rental_id=1)
    assert ledger.customer_balance_cents(store, "CUST-1") == 1 - limit
    with raises_code(ConflictError, "refund_exceeds_payments"):
        ledger.record_payment(store, ACTOR, "CUST-1", limit, kind="refund", rental_id=1)
    ledger.record_payment(store, ACTOR, "CUST-1", limit - 1, kind="refund", rental_id=1)
    assert ledger.customer_balance_cents(store, "CUST-1") == 0
    ledger.add_charge(store, ACTOR, 1, "other", limit)
    ledger.add_charge(store, ACTOR, 1, "other", 1)
    ledger.record_payment(store, ACTOR, "CUST-1", limit, kind="writeoff", rental_id=1)
    assert ledger.customer_balance_cents(store, "CUST-1") == 1

    absurd: Any = 10**5000
    refused_amounts: list[Any] = [limit + 1, -(limit + 1), absurd, -absurd, True, 1.5, "100", None]
    for amount in refused_amounts:
        before = snapshot(store)
        assert_validation_refusals(
            (
                "bad_money",
                lambda amount=amount: ledger.add_charge(store, ACTOR, 1, "other", amount),
            ),
            (
                "bad_money",
                lambda amount=amount: ledger.record_payment(store, ACTOR, "CUST-1", amount),
            ),
        )
        assert snapshot(store) == before, type(amount)
    # Zero and negative settlements, and a zero charge, are bad money
    # rather than silent no-ops.
    for amount in (0, -1, -limit):
        before = snapshot(store)
        with raises_code(ValidationError, "bad_money"):
            ledger.record_payment(store, ACTOR, "CUST-1", amount)
        with raises_code(ValidationError, "bad_money"):
            ledger.record_payment(store, ACTOR, "CUST-1", amount, kind="refund")
        with raises_code(ValidationError, "bad_money"):
            ledger.refund_deposit(store, ACTOR, 1, amount)
        assert snapshot(store) == before, amount
    with raises_code(ValidationError, "bad_money"):
        ledger.add_charge(store, ACTOR, 1, "other", 0)
    # Past the storable bound a deposit refund is bad money, not a cap
    # conflict: the amount itself is refused before custody is judged.
    with raises_code(ValidationError, "bad_money"):
        ledger.refund_deposit(store, ACTOR, 1, limit + 1)
    with raises_code(ValidationError, "bad_money") as caught:
        ledger.add_charge(store, ACTOR, 1, "other", absurd)
    # The refusal never renders the absurd value into its message.
    assert len(str(caught.value)) < 200


# ---------------------------------------------------------------------------
# Attribution, isolation and audit atomicity
# ---------------------------------------------------------------------------


def test_attribution_isolation_and_audit_atomicity(store: Store) -> None:
    customer_ids = seed_world(store)
    assert audit_count(store) == 0
    # Each successful public mutation is exactly one audit row, filed
    # against the entity it moved.
    ledger.add_charge(store, ACTOR, 1, "rental", 40_000)
    ledger.record_payment(store, ACTOR, "CUST-1", 15_000, rental_id=1)
    ledger.record_payment(store, ACTOR, "CUST-1", 5_000)  # unallocated
    ledger.record_payment(store, ACTOR, "CUST-1", 3_000, kind="writeoff", rental_id=1)
    ledger.record_payment(store, ACTOR, "CUST-1", 19_000)  # overpay by 2_000
    ledger.record_payment(store, ACTOR, "CUST-1", 2_000, kind="refund")
    ledger.refund_deposit(store, ACTOR, 1, 10_000)
    assert audit_count(store) == 7
    assert audit_actions(store, "rental", 1) == ["rental.charge", "rental.deposit_refund"]
    assert audit_actions(store, "customer", customer_ids["CUST-1"]) == ["payment.record"] * 5
    # Balance 40_000 - (15_000 + 5_000 + 3_000 + 19_000 - 2_000); the
    # statement sees only the allocated 18_000 of settlements.
    assert ledger.customer_balance_cents(store, "CUST-1") == 0
    statement = ledger.rental_statement(store, 1)
    assert statement["payments_cents"] == 18_000
    assert statement["balance_cents"] == 22_000
    # Other customers and rentals are untouched by all of it.
    assert ledger.customer_balance_cents(store, "CUST-2") == 0
    assert ledger.customer_balance_cents(store, "CUST-3") == 0
    assert ledger.rental_statement(store, 2)["balance_cents"] == 0
    assert ledger.rental_statement(store, 3)["deposit_refunded_cents"] == 0

    # Every refusal flavour leaves figures, rows and audit untouched,
    # including an anonymous actor and a blank one.
    refusals = [
        (ValidationError, "blank", lambda: ledger.add_charge(store, "  ", 1, "other", 1)),
        (ValidationError, "blank", lambda: ledger.record_payment(store, "", "CUST-1", 1)),
        (
            ConflictError,
            "rental_customer_mismatch",
            lambda: ledger.record_payment(store, ACTOR, "CUST-2", 1, rental_id=1),
        ),
        (
            ConflictError,
            "refund_exceeds_payments",
            lambda: ledger.record_payment(store, ACTOR, "CUST-3", 1, kind="refund"),
        ),
        (
            ConflictError,
            "writeoff_exceeds_balance",
            lambda: ledger.record_payment(store, ACTOR, "CUST-2", 1, kind="writeoff"),
        ),
        (
            ConflictError,
            "deposit_exceeded",
            lambda: ledger.refund_deposit(store, ACTOR, 2, DEPOSIT_HELD[2] + 1),
        ),
    ]
    for error, code, attempt in refusals:
        before = snapshot(store)
        with raises_code(error, code):
            attempt()
        assert snapshot(store) == before, code
    assert audit_count(store) == 7

    # A customer with no rentals can still hold credit, and refunding
    # it returns the balance to exactly zero.
    ledger.record_payment(store, ACTOR, "CUST-3", 12_345)
    assert ledger.customer_balance_cents(store, "CUST-3") == -12_345
    ledger.record_payment(store, ACTOR, "CUST-3", 12_345, kind="refund")
    assert ledger.customer_balance_cents(store, "CUST-3") == 0
    assert audit_count(store) == 9
