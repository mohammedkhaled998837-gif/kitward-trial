"""Keeping a deposit against the balance must not pay it out twice.

The walk that found this: refund part of the deposit, record the rest
as a payment with method "deposit", pay the balance off — and the
refund form still handed the applied part back, so the customer got
the deposit back in full plus the payment credit. Applying a deposit
now links the held money and the balance in one action, and a refund
of deposit already applied is refused by name, however it was applied.
"""

from __future__ import annotations

from typing import Any

import pytest

from conftest import (
    at,
    insert_asset,
    insert_category,
    insert_customer,
    insert_depot,
    insert_returned_rental,
    raises_code,
    stamp,
)
from kitward import ledger, reports
from kitward.errors import ConflictError
from kitward.store import Store


@pytest.fixture()
def world(store: Store) -> dict[str, int]:
    """One returned rental (id 1) for CUST-1, 100.00 deposit held."""
    depot_id = insert_depot(store, "NORTH")
    category_id = insert_category(store, "POWER")
    asset_id = insert_asset(store, "GEN-1", depot_id, category_id)
    customer_id = insert_customer(store, "CUST-1")
    insert_returned_rental(
        store,
        1,
        customer_id,
        [asset_id],
        checked_out_at=stamp(at()),
        due_at=stamp(at(days=2)),
        deposit_held_cents=10_000,
    )
    return {"customer_id": customer_id, "rental_id": 1}


def test_apply_deposit_moves_held_and_balance_together(store: Store, world: dict[str, int]) -> None:
    ledger.add_charge(store, "tester", 1, "rental", 11_500)
    ledger.record_payment(store, "tester", "CUST-1", 2_000, rental_id=1, method="cash")
    refund = ledger.refund_deposit(store, "tester", 1, 4_000, method="cash")
    assert refund["deposit_remaining_cents"] == 6_000

    applied = ledger.apply_deposit_to_balance(store, "tester", 1, 6_000)
    assert applied["deposit_applied_cents"] == 6_000
    assert applied["deposit_remaining_cents"] == 0
    # Balance fell by the applied part; held deposit is gone with it.
    assert ledger.customer_balance_cents(store, "CUST-1") == 11_500 - 2_000 - 6_000
    statement = ledger.rental_statement(store, 1)
    assert statement["deposit_applied_cents"] == 6_000
    assert statement["deposit_remaining_cents"] == 0
    assert statement["payments_cents"] == 8_000

    # The applied 60.00 cannot also be refunded.
    with raises_code(ConflictError, "deposit_exceeded") as caught:
        ledger.refund_deposit(store, "tester", 1, 6_000, method="cash")
    assert "60.00" in str(caught.value)
    assert "already applied to the balance" in str(caught.value)


def test_hand_recorded_deposit_payment_blocks_second_refund(
    store: Store, world: dict[str, int]
) -> None:
    # The older two-step way, exactly as the walk did it.
    ledger.add_charge(store, "tester", 1, "rental", 11_500)
    ledger.refund_deposit(store, "tester", 1, 4_000, method="cash")
    ledger.record_payment(store, "tester", "CUST-1", 6_000, rental_id=1, method="deposit")
    statement = ledger.rental_statement(store, 1)
    assert statement["deposit_applied_cents"] == 6_000
    assert statement["deposit_remaining_cents"] == 0
    with raises_code(ConflictError, "deposit_exceeded") as caught:
        ledger.refund_deposit(store, "tester", 1, 1, method="cash")
    assert "60.00" in str(caught.value)
    assert "already applied to the balance" in str(caught.value)
    # Nothing was recorded by the refused refund.
    assert ledger.rental_statement(store, 1)["deposit_refunded_cents"] == 4_000


def test_apply_is_capped_at_deposit_still_held(store: Store, world: dict[str, int]) -> None:
    ledger.refund_deposit(store, "tester", 1, 4_000, method="cash")
    with raises_code(ConflictError, "deposit_exceeded") as caught:
        ledger.apply_deposit_to_balance(store, "tester", 1, 6_001)
    assert "60.00" in str(caught.value)
    # A refused apply writes neither row.
    assert store.fetch_all("SELECT id FROM payments WHERE kind = 'payment'") == []
    assert ledger.rental_statement(store, 1)["deposit_remaining_cents"] == 6_000


def test_partial_apply_leaves_rest_refundable(store: Store, world: dict[str, int]) -> None:
    ledger.add_charge(store, "tester", 1, "rental", 3_500)
    ledger.apply_deposit_to_balance(store, "tester", 1, 3_500)
    refund = ledger.refund_deposit(store, "tester", 1, 6_500, method="card")
    assert refund["deposit_remaining_cents"] == 0
    assert ledger.customer_balance_cents(store, "CUST-1") == 0
    rows: list[dict[str, Any]] = store.fetch_all(
        "SELECT kind, method, amount_cents FROM payments ORDER BY id"
    )
    assert [(row["kind"], row["method"], row["amount_cents"]) for row in rows] == [
        ("payment", "deposit", 3_500),
        ("refund", "deposit", 3_500),
        ("refund", "card", 6_500),
    ]


def test_applied_deposit_is_not_still_held_and_correction_frees_it(
    store: Store, world: dict[str, int]
) -> None:
    # Walk 12 stop: refund 40.00, keep the other 60.00 against the
    # balance by hand, pay the rest in cash — held stayed 60.00
    # forever, and correcting the deposit payment did not free it.
    ledger.add_charge(store, "tester", 1, "rental", 16_530)
    ledger.refund_deposit(store, "tester", 1, 4_000, method="cash")
    ledger.record_payment(store, "tester", "CUST-1", 6_000, rental_id=1, method="deposit")
    ledger.record_payment(store, "tester", "CUST-1", 10_530, rental_id=1, method="cash")
    assert ledger.customer_balance_cents(store, "CUST-1") == 0
    statement = ledger.rental_statement(store, 1)
    assert statement["deposit_applied_cents"] == 6_000
    assert statement["deposit_remaining_cents"] == 0
    balances = reports.customer_balances(store)
    assert balances[0]["deposit_held_cents"] == 0

    # Correcting the deposit payment puts the balance back up and
    # returns the 60.00 to refundable custody.
    ledger.record_payment(
        store,
        "tester",
        "CUST-1",
        6_000,
        kind="refund",
        rental_id=1,
        note="payment correction",
    )
    assert ledger.customer_balance_cents(store, "CUST-1") == 6_000
    statement = ledger.rental_statement(store, 1)
    assert statement["deposit_applied_cents"] == 0
    assert statement["deposit_remaining_cents"] == 6_000
    assert reports.customer_balances(store)[0]["deposit_held_cents"] == 6_000
    refund = ledger.refund_deposit(store, "tester", 1, 6_000, method="cash")
    assert refund["deposit_remaining_cents"] == 0
    assert reports.customer_balances(store)[0]["deposit_held_cents"] == 0


def test_correction_releases_linked_apply_but_not_later_apply(
    store: Store, world: dict[str, int]
) -> None:
    ledger.add_charge(store, "tester", 1, "rental", 11_500)
    # Correcting an earlier cash payment releases nothing applied later.
    ledger.record_payment(store, "tester", "CUST-1", 2_000, rental_id=1, method="cash")
    ledger.record_payment(
        store,
        "tester",
        "CUST-1",
        2_000,
        kind="refund",
        rental_id=1,
        note="payment correction",
    )
    ledger.apply_deposit_to_balance(store, "tester", 1, 6_000)
    statement = ledger.rental_statement(store, 1)
    assert statement["deposit_applied_cents"] == 6_000
    assert statement["deposit_remaining_cents"] == 4_000
    # Correcting the linked apply frees it again.
    ledger.record_payment(
        store,
        "tester",
        "CUST-1",
        6_000,
        kind="refund",
        rental_id=1,
        note="payment correction",
    )
    statement = ledger.rental_statement(store, 1)
    assert statement["deposit_applied_cents"] == 0
    assert statement["deposit_remaining_cents"] == 10_000
    assert reports.customer_balances(store)[0]["deposit_held_cents"] == 10_000
