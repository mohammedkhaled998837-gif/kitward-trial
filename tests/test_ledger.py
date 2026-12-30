"""Ledger row helpers and balances: typed refusals, exact custody maths.

The insert helpers are the one way charges and payments are written, so
they must refuse absurd or inconsistent rows themselves instead of
leaking raw sqlite errors or silently attributing money to the wrong
customer.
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
from kitward import ledger
from kitward.errors import ConflictError, NotFoundError, ValidationError
from kitward.store import Store


@pytest.fixture()
def world(store: Store) -> dict[str, int]:
    """Two customers and one returned rental (id 1) for CUST-1."""
    depot_id = insert_depot(store, "NORTH")
    category_id = insert_category(store, "POWER")
    asset_id = insert_asset(store, "GEN-1", depot_id, category_id)
    customer_id = insert_customer(store, "CUST-1")
    other_id = insert_customer(store, "CUST-2")
    insert_returned_rental(
        store,
        1,
        customer_id,
        [asset_id],
        checked_out_at=stamp(at()),
        due_at=stamp(at(days=2)),
        deposit_held_cents=50_000,
    )
    return {"customer_id": customer_id, "other_id": other_id, "rental_id": 1}


def test_absurd_kind_is_typed_not_raw(store: Store, world: dict[str, int]) -> None:
    absurd: Any = 10**5000
    with raises_code(ValidationError, "bad_choice"):
        ledger.add_charge(store, "tester", 1, absurd, 100)
    with raises_code(ValidationError, "bad_choice"):
        ledger.record_payment(store, "tester", "CUST-1", 100, kind=absurd)
    with raises_code(ValidationError, "bad_choice"):
        ledger.insert_charge(store, 1, absurd, 100, "note")
    with raises_code(ValidationError, "bad_choice"):
        ledger.insert_payment(store, world["customer_id"], 1, absurd, 100, "", "")
    assert store.fetch_all("SELECT id FROM charges") == []
    assert store.fetch_all("SELECT id FROM payments") == []


def test_insert_charge_unknown_rental_is_typed(store: Store, world: dict[str, int]) -> None:
    with raises_code(NotFoundError, "not_found"):
        ledger.insert_charge(store, 999_999, "rental", 100, "note")
    assert store.fetch_all("SELECT id FROM charges") == []


def test_insert_payment_unknown_rows_are_typed(store: Store, world: dict[str, int]) -> None:
    with raises_code(NotFoundError, "not_found"):
        ledger.insert_payment(store, 999_999, None, "payment", 100, "", "")
    with raises_code(NotFoundError, "not_found"):
        ledger.insert_payment(store, world["customer_id"], 999_999, "payment", 100, "", "")
    assert store.fetch_all("SELECT id FROM payments") == []


def test_insert_payment_rental_of_other_customer_is_refused(
    store: Store, world: dict[str, int]
) -> None:
    # Attributing the payment to CUST-2 while the statement counts it on
    # CUST-1's rental would make balance and statement disagree.
    with raises_code(ConflictError, "rental_customer_mismatch"):
        ledger.insert_payment(store, world["other_id"], 1, "payment", 100, "", "")
    assert store.fetch_all("SELECT id FROM payments") == []
    assert ledger.customer_balance_cents(store, "CUST-2") == 0
    assert ledger.rental_statement(store, 1)["payments_cents"] == 0


def test_insert_helpers_refuse_non_text_note_and_method(
    store: Store, world: dict[str, int]
) -> None:
    missing: Any = None
    blob: Any = b"deposit refund"
    with raises_code(ValidationError, "bad_text"):
        ledger.insert_charge(store, 1, "rental", 100, missing)
    with raises_code(ValidationError, "bad_text"):
        ledger.insert_payment(store, world["customer_id"], 1, "payment", 100, missing, "")
    with raises_code(ValidationError, "bad_text"):
        ledger.insert_payment(store, world["customer_id"], 1, "payment", 100, "", blob)
    with raises_code(ValidationError, "too_long"):
        ledger.insert_charge(store, 1, "rental", 100, "x" * 5_000)
    assert store.fetch_all("SELECT id FROM charges") == []
    assert store.fetch_all("SELECT id FROM payments") == []


def test_balance_and_lines_for_unknown_rows_are_typed(store: Store, world: dict[str, int]) -> None:
    # A mistyped id must not read as "owes nothing" / "no lines".
    with raises_code(NotFoundError, "not_found"):
        ledger.balance_for_customer_id(store, 999_999)
    with raises_code(NotFoundError, "not_found"):
        ledger.reservation_lines(store, 999_999)


def test_public_api_refuses_non_text_note_and_method(store: Store, world: dict[str, int]) -> None:
    # optional_text defaults None to ""; the public ledger entry points
    # must refuse it like the insert helpers, never silently default.
    missing: Any = None
    with raises_code(ValidationError, "bad_text"):
        ledger.add_charge(store, "tester", 1, "rental", 100, note=missing)
    with raises_code(ValidationError, "bad_text"):
        ledger.record_payment(store, "tester", "CUST-1", 100, method=missing)
    with raises_code(ValidationError, "bad_text"):
        ledger.record_payment(store, "tester", "CUST-1", 100, note=missing)
    with raises_code(ValidationError, "bad_text"):
        ledger.refund_deposit(store, "tester", 1, 100, method=missing)
    with raises_code(ValidationError, "bad_text"):
        ledger.refund_deposit(store, "tester", 1, 100, note=missing)
    assert store.fetch_all("SELECT id FROM charges") == []
    assert store.fetch_all("SELECT id FROM payments") == []


def test_insert_payment_cannot_forge_deposit_refund_marker(
    store: Store, world: dict[str, int]
) -> None:
    # A forged marker refund would be excluded from the balance and eat
    # into the deposit cap without refund_deposit's returned/cap checks.
    with raises_code(ValidationError, "bad_choice"):
        ledger.insert_payment(
            store, world["customer_id"], 1, "refund", 50_000, "", "Deposit Refund: forged"
        )
    assert store.fetch_all("SELECT id FROM payments") == []
    assert ledger.rental_statement(store, 1)["deposit_refunded_cents"] == 0
    refund = ledger.refund_deposit(store, "tester", 1, 50_000)
    assert refund["deposit_remaining_cents"] == 0


def test_balance_sum_beyond_sqlite_int64_is_exact(store: Store, world: dict[str, int]) -> None:
    # Each charge is within the storable bound, but their sum passes
    # SQLite's signed 64-bit SUM, which raises a raw OverflowError.
    count = 92_234
    with store.transaction():
        store.connection.executemany(
            "INSERT INTO charges(rental_id, kind, amount_cents, note, created_at) "
            "VALUES (1, 'other', ?, '', '2026-01-01T00:00:00Z')",
            [(ledger.MAX_AMOUNT_CENTS,)] * count,
        )
    assert ledger.customer_balance_cents(store, "CUST-1") == count * ledger.MAX_AMOUNT_CENTS


def test_balance_statement_and_deposit_refund_agree(store: Store, world: dict[str, int]) -> None:
    ledger.add_charge(store, "tester", 1, "rental", 20_000)
    ledger.record_payment(store, "tester", "CUST-1", 12_000, rental_id=1, method="card")
    assert ledger.customer_balance_cents(store, "CUST-1") == 8_000

    refund = ledger.refund_deposit(store, "tester", 1, 50_000, method="card")
    assert refund["deposit_refunded_cents"] == 50_000
    assert refund["deposit_remaining_cents"] == 0
    # Custody money handed back never changes what is owed.
    assert ledger.customer_balance_cents(store, "CUST-1") == 8_000
    statement = ledger.rental_statement(store, 1)
    assert statement["charges_cents"] == 20_000
    assert statement["payments_cents"] == 12_000
    assert statement["balance_cents"] == 8_000
    assert statement["deposit_refunded_cents"] == 50_000

    with raises_code(ConflictError, "deposit_exceeded"):
        ledger.refund_deposit(store, "tester", 1, 1)
