"""One cash function: drawer, cash report, statement, invoice, page agree.

Shaaban's final batch, group C (items 9-11), run on 341bf4f: cash was
counted from one of three tables (payments only), so a consumable cash
sale and a deposit instalment never reached the drawer or the cash
report, a manual deposit application inflated net cash and custody,
and an account counter sale was invisible to the balances page and
the cash report's billed side.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from conftest import (
    insert_asset,
    insert_category,
    insert_customer,
    insert_depot,
    insert_returned_rental,
)
from kitward import consumables, ledger, ledger_reports, reports
from kitward.cash_drawer import reconcile_cash_drawer
from kitward.cash_flow import cash_flow
from kitward.invoices import build_invoice
from kitward.invoices_render import render_invoice_csv, render_invoice_text
from kitward.store import Store
from kitward.webui_pages import render_day


def _window() -> tuple[datetime, datetime]:
    now = datetime.now(timezone.utc).replace(microsecond=0)
    return now - timedelta(days=1), now + timedelta(days=1)


def test_consumable_cash_and_instalment_reach_drawer_and_cash_report(
    store: Store, actor: str
) -> None:
    # Item 9: consumable sale 75.00 cash + deposit instalment 25.00
    # cash. Drawer expected was 0, cash report 0; both must be 100.00.
    customer = insert_customer(store, "CUST-1")
    consumables.add_consumable(
        store, actor, "DISC-115", "Cutting disc", price_cents=7500, stock_qty=10
    )
    consumables.sell_consumable(store, actor, "DISC-115", 1)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO reservations(id, customer_id, starts_at, ends_at, status,"
            " created_at) VALUES (1, ?, ?, ?, 'confirmed', ?)",
            (customer, now, "2099-01-01T00:00:00Z", now),
        )
        conn.execute(
            "INSERT INTO deposit_instalment_plans(id, reservation_id, total_cents,"
            " created_at) VALUES (1, 1, 2500, ?)",
            (now,),
        )
        conn.execute(
            "INSERT INTO deposit_instalments(plan_id, number, due_at, amount_cents)"
            " VALUES (1, 1, ?, 2500)",
            (now,),
        )
        conn.execute(
            "INSERT INTO deposit_instalment_payments(plan_id, amount_cents, method,"
            " paid_at, created_at) VALUES (1, 2500, 'cash', ?, ?)",
            (now, now),
        )
    drawer = reconcile_cash_drawer(store, tz="UTC", counts={10000: 1})
    assert drawer["expected_cents"] == 10000
    assert drawer["balanced"] is True
    start, end = _window()
    totals = cash_flow(store, start, end)["totals"]
    assert totals["net_cash_cents"] == 10000
    assert totals["cash_in_cents"] == 10000


def test_manual_deposit_application_net_cash_custody_and_invoice(store: Store, actor: str) -> None:
    # Item 10: deposit 100.00 held, 40.00 kept by --method deposit,
    # 60.00 refunded cash. Net cash was 80.00 (right: 40.00), statement
    # custody held 40.00 (right: 0), invoice lacked the 40.00 line.
    customer = insert_customer(store, "CUST-1")
    depot = insert_depot(store, "MAIN")
    category = insert_category(store, "TOOLS")
    asset = insert_asset(store, "DRILL-1", depot, category)
    now = datetime.now(timezone.utc)
    stamp = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    insert_returned_rental(
        store,
        1,
        customer,
        [asset],
        checked_out_at=stamp,
        due_at="2099-01-01T00:00:00Z",
        deposit_held_cents=10000,
    )
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO payments(customer_id, rental_id, kind, amount_cents,"
            " method, note, created_at) VALUES (?, 1, 'deposit', 10000, 'cash', '', ?)",
            (customer, stamp),
        )
    ledger.record_payment(store, actor, "CUST-1", 4000, rental_id=1, method="deposit")
    ledger.refund_deposit(store, actor, 1, 6000, method="cash")
    start, end = _window()
    totals = cash_flow(store, start, end)["totals"]
    assert totals["net_cash_cents"] == 4000
    statement = ledger_reports.customer_statement(store, "CUST-1")
    assert statement["closing_custody_held_cents"] == 0
    invoice = build_invoice(store, 1)
    assert invoice["custody"]["deposit_applied_cents"] == 4000
    assert "Deposit applied" in render_invoice_text(invoice)
    assert "40.00" in render_invoice_text(invoice)
    assert "deposit_applied" in render_invoice_csv(invoice)


def test_account_sale_without_rental_on_page_and_cash_report(store: Store, actor: str) -> None:
    # Item 11: account sale 75.00, no rental. balances said 75.00;
    # the balances page and the cash report said 0.
    insert_customer(store, "CUST-1")
    consumables.add_consumable(
        store, actor, "DISC-115", "Cutting disc", price_cents=7500, stock_qty=10
    )
    consumables.sell_consumable(
        store, actor, "DISC-115", 1, settlement="account", customer_code="CUST-1"
    )
    assert reports.customer_balances(store)[0]["balance_cents"] == 7500
    page = render_day(store, token=actor)
    assert "75.00" in page
    start, end = _window()
    totals = cash_flow(store, start, end)["totals"]
    assert totals["billed_net_cents"] == 7500
    assert totals["receivables_change_cents"] == 7500
    assert totals["net_cash_cents"] == 0
