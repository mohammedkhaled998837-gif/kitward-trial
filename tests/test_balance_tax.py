"""One balance meaning: charges plus the tax stored with the rental.

Hand numbers first. A rental taxed at a stored 10%: rent 300.00
taxable and 50.00 not taxable carry tax 30.00, so 380.00 settles it
exactly and no 30.00 refund can follow. Taxable 200.00 unpaid is
220.00 owed on every surface. No stored rate is before tax.
"""

from __future__ import annotations

import sqlite3

import pytest

from conftest import Capsys, hire_february_cli, raises_code, returned_rental_world, seed_cli
from kitward import ledger, reports
from kitward.errors import ConflictError
from kitward.invoices import build_invoice
from kitward.ledger_reports import customer_statement, receivables_aging
from kitward.store import Store


@pytest.fixture()
def world(store: Store) -> dict[str, int]:
    return returned_rental_world(store, deposit_held_cents=0, other_customer=True)


def _freeze(store: Store, percent: int = 10) -> None:
    store.connection.execute(
        "INSERT INTO rental_tax(rental_id, tax_percent, frozen_at) VALUES (1, ?, ?)",
        (percent, "2026-01-01T00:00:00Z"),
    )


def test_paid_including_tax_leaves_no_refundable_credit(
    store: Store, world: dict[str, int]
) -> None:
    _freeze(store)
    ledger.add_charge(store, "tester", 1, "rental", 30_000, taxable=True)
    ledger.add_charge(store, "tester", 1, "other", 5_000, taxable=False)
    # 350.00 of charges, tax only on the 300.00: 380.00 settles all.
    assert ledger.customer_balance_cents(store, "CUST-1") == 38_000
    ledger.record_payment(store, "tester", "CUST-1", 38_000, rental_id=1, method="card")
    assert ledger.customer_balance_cents(store, "CUST-1") == 0
    statement = ledger.rental_statement(store, 1)
    assert statement["tax_cents"] == 3_000
    assert statement["tax_status"] == "incl. tax"
    assert statement["balance_cents"] == 0
    invoice = build_invoice(store, 1, tax_percent=10)
    assert invoice["subtotal_cents"] == 35_000
    assert invoice["tax_cents"] == 3_000
    assert invoice["total_cents"] == 38_000
    assert invoice["balance_due_cents"] == 0
    # The ledger balance is the same money, not tax added twice.
    assert invoice["ledger_balance_cents"] == 0
    with raises_code(ConflictError, "refund_exceeds_payments"):
        ledger.record_payment(
            store, "tester", "CUST-1", 3_000, kind="refund", rental_id=1, method="card"
        )
    assert ledger.customer_balance_cents(store, "CUST-1") == 0


def test_unpaid_taxable_200_is_220_everywhere(store: Store, world: dict[str, int]) -> None:
    _freeze(store)
    ledger.add_charge(store, "tester", 1, "rental", 20_000, taxable=True)
    assert ledger.customer_balance_cents(store, "CUST-1") == 22_000
    row = next(r for r in reports.customer_balances(store) if r["customer_code"] == "CUST-1")
    assert row["charges_cents"] == 20_000
    assert row["tax_cents"] == 2_000
    assert row["tax_status"] == "incl. tax"
    assert row["balance_cents"] == 22_000
    assert ledger.rental_statement(store, 1)["balance_cents"] == 22_000
    aging = receivables_aging(store, "2027-06-01T00:00:00Z")
    aged = next(r for r in aging["customers"] if r["customer_code"] == "CUST-1")
    assert aged["balance_cents"] == 22_000
    assert customer_statement(store, "CUST-1")["closing_balance_cents"] == 22_000
    invoice = build_invoice(store, 1, tax_percent=10)
    assert invoice["balance_due_cents"] == 22_000
    assert invoice["ledger_balance_cents"] == 22_000


def test_no_stored_rate_is_before_tax(store: Store, world: dict[str, int]) -> None:
    ledger.add_charge(store, "tester", 1, "rental", 20_000, taxable=True)
    assert ledger.customer_balance_cents(store, "CUST-1") == 20_000
    row = next(r for r in reports.customer_balances(store) if r["customer_code"] == "CUST-1")
    assert row["tax_cents"] == 0
    assert row["tax_status"] == "before tax"
    assert row["balance_cents"] == 20_000
    statement = ledger.rental_statement(store, 1)
    assert statement["tax_cents"] == 0
    assert statement["tax_status"] == "before tax"
    assert statement["balance_cents"] == 20_000


def test_checkout_from_cli_freezes_shop_tax(db: str, capsys: Capsys) -> None:
    seed_cli(db, capsys)
    with sqlite3.connect(db) as conn:
        conn.execute(
            "INSERT INTO shop_settings(id, name, timezone, currency, tax_percent,"
            " terms_days, updated_at) VALUES (1, 'Shop', 'Africa/Cairo', 'EGP', 10, 30,"
            " '2026-01-01T00:00:00Z')"
        )
    _reservation, rental_id = hire_february_cli(db, capsys, "DRILL-1", "0.00")
    with sqlite3.connect(db) as conn:
        frozen = conn.execute(
            "SELECT tax_percent FROM rental_tax WHERE rental_id = ?", (rental_id,)
        ).fetchone()
    assert frozen == (10,)
    with Store.open(db) as store:
        statement = ledger.rental_statement(store, rental_id)
        # Quoted rent plus its stored 10% tax, rounded once.
        assert statement["tax_cents"] == round(statement["charges_cents"] * 10 / 100)
        assert statement["balance_cents"] == statement["charges_cents"] + statement["tax_cents"]
        assert ledger.customer_balance_cents(store, "CUST-1") == statement["balance_cents"]
