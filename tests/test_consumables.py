"""Counter consumables: stock, cash and account sales, counted once."""

from __future__ import annotations

import pytest

from conftest import (
    audit_actions,
    balance_cents,
    insert_asset,
    insert_category,
    insert_customer,
    insert_depot,
    insert_returned_rental,
    raises_code,
)
from kitward import consumables, ledger_reports, reports
from kitward.cli import main
from kitward.errors import ConflictError, EnvironmentError_, NotFoundError, StateError
from kitward.store import Store


def seed_item(store: Store, actor: str, *, stock: int = 10, price: int = 3750) -> dict:
    return consumables.add_consumable(
        store, actor, "DISC-115", "Cutting disc 115mm", price_cents=price, stock_qty=stock
    )


def test_cash_sale_takes_stock_down_and_needs_no_customer(store: Store, actor: str) -> None:
    seed_item(store, actor)
    sale = consumables.sell_consumable(store, actor, "DISC-115", 2)
    # 2 x 37.50 = 75.00, paid at the counter.
    assert sale["total_cents"] == 7500
    assert sale["settlement"] == "cash"
    assert sale["method"] == "cash"
    assert sale["customer_code"] is None
    assert sale["stock_qty"] == 8
    assert consumables.show_consumable(store, "DISC-115")["stock_qty"] == 8
    assert [s["total_cents"] for s in consumables.list_sales(store)] == [7500]


def test_selling_past_stock_refuses_whole_and_writes_nothing(store: Store, actor: str) -> None:
    seed_item(store, actor, stock=3)
    with raises_code(ConflictError, "insufficient_stock"):
        consumables.sell_consumable(store, actor, "DISC-115", 4)
    assert consumables.show_consumable(store, "DISC-115")["stock_qty"] == 3
    assert consumables.list_sales(store) == []


def test_account_sale_counts_once_in_balance_statement_and_report(store: Store, actor: str) -> None:
    insert_customer(store, "CUST-1")
    seed_item(store, actor)
    sale = consumables.sell_consumable(
        store, actor, "DISC-115", 2, settlement="account", customer_code="CUST-1"
    )
    assert sale["total_cents"] == 7500
    assert sale["charge_id"] is None
    assert balance_cents(store) == 7500
    statement = ledger_reports.customer_statement(store, "CUST-1")
    assert statement["closing_balance_cents"] == 7500
    assert [(line["kind"], line["amount_cents"]) for line in statement["lines"]] == [
        ("consumable", 7500)
    ]
    row = reports.customer_balances(store)[0]
    assert row["charges_cents"] == 7500
    assert row["balance_cents"] == 7500


def test_account_sale_on_rental_posts_one_charge_only(store: Store, actor: str) -> None:
    customer = insert_customer(store, "CUST-1")
    depot = insert_depot(store, "MAIN")
    category = insert_category(store, "TOOLS")
    asset = insert_asset(store, "DRILL-1", depot, category)
    insert_returned_rental(
        store,
        1,
        customer,
        [asset],
        checked_out_at="2026-01-02T09:00:00Z",
        due_at="2026-01-04T09:00:00Z",
        deposit_held_cents=0,
    )
    seed_item(store, actor)
    sale = consumables.sell_consumable(
        store, actor, "DISC-115", 2, settlement="account", rental_id=1
    )
    assert sale["customer_code"] == "CUST-1"
    assert sale["charge_id"] is not None
    charges = store.fetch_all("SELECT kind, amount_cents, note FROM charges")
    assert [(c["kind"], c["amount_cents"]) for c in charges] == [("other", 7500)]
    assert "DISC-115" in charges[0]["note"]
    # Counted once: the charge carries it, the sale row does not add again.
    assert balance_cents(store) == 7500
    statement = ledger_reports.customer_statement(store, "CUST-1")
    assert statement["closing_balance_cents"] == 7500


def test_account_sale_refuses_blocked_and_over_credit_limit(store: Store, actor: str) -> None:
    insert_customer(store, "BLOCKED", blocked=1)
    insert_customer(store, "CUST-1", credit_limit_cents=5000)
    seed_item(store, actor)
    with raises_code(StateError, "customer_blocked"):
        consumables.sell_consumable(
            store, actor, "DISC-115", 1, settlement="account", customer_code="BLOCKED"
        )
    with raises_code(ConflictError, "credit_limit"):
        consumables.sell_consumable(
            store, actor, "DISC-115", 2, settlement="account", customer_code="CUST-1"
        )
    assert consumables.show_consumable(store, "DISC-115")["stock_qty"] == 10
    assert consumables.list_sales(store) == []


def test_add_restock_duplicate_and_unknown(store: Store, actor: str) -> None:
    item = seed_item(store, actor, stock=1)
    with raises_code(ConflictError, "duplicate_code"):
        seed_item(store, actor)
    restocked = consumables.restock(store, actor, "DISC-115", 9)
    assert restocked["stock_qty"] == 10
    assert audit_actions(store, "consumable", int(item["id"])) == [
        "consumable.add",
        "consumable.restock",
    ]
    with raises_code(NotFoundError, "not_found"):
        consumables.show_consumable(store, "NOPE-1")
    with raises_code(NotFoundError, "not_found"):
        consumables.list_sales(store, code="NOPE-1")


def test_read_error_is_not_an_empty_shelf(store: Store, actor: str) -> None:
    seed_item(store, actor)
    store.connection.execute("DROP TABLE consumables")
    with raises_code(EnvironmentError_, "consumable_read_failed"):
        consumables.list_consumables(store)


def test_cli_sell_renders_75_as_75_00(
    tmp_path: pytest.TempPathFactory, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")  # type: ignore[operator]
    assert main(["--db", db, "init"]) == 0
    capsys.readouterr()
    assert (
        main(
            [
                "--db",
                db,
                "consumable",
                "add",
                "--code",
                "DISC-115",
                "--name",
                "Cutting disc",
                "--price",
                "37.50",
                "--stock",
                "10",
            ]
        )
        == 0
    )
    capsys.readouterr()
    assert main(["--db", db, "consumable", "sell", "DISC-115", "--quantity", "2"]) == 0
    out = capsys.readouterr().out
    assert "total_cents: 75.00" in out
    assert "stock_qty: 8" in out
