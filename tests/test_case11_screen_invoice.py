"""Case 11 on screen: a sent invoice keeps its figures.

Hand numbers (same ledger as test_fix_case11): March charges
1500.00, tax 10% = 150.00, total 1650.00, paid 500.00 by
31 March, balance due 1150.00. April then records a -100.00
correction and 200.00 more paid, so today's ledger reads total
1540.00, paid 700.00, due 840.00. The invoice issued on
31 March must still read 1650.00 / 500.00 / 1150.00 when it is
opened again in April, exactly as the command rebuilt with
``--at 2026-03-31`` reads; the day page's balance due is the
current 840.00, one meaning, tax counted once.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from kitward import webui
from kitward.invoices import build_invoice
from kitward.store import Store
from kitward.webui import WebApp, ensure_tables
from test_fix_case11 import seed

HOST = {"host": "127.0.0.1:8767"}


def test_sent_invoice_on_screen_keeps_march_figures(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed(store)
    ensure_tables(store)
    store.connection.execute(
        "INSERT INTO shop_settings(id, name, timezone, currency, tax_percent, "
        "terms_days, updated_at) VALUES (1, 'Harbor Hire', 'Africa/Cairo', "
        "'EGP', 10, 14, '2026-03-01T08:00:00Z')"
    )
    store.connection.commit()
    db_path = Path(store.path)
    app = WebApp(str(db_path))

    # The invoice is issued (first opened) on 31 March.
    monkeypatch.setattr(webui, "utc_now", lambda: datetime(2026, 3, 31, tzinfo=timezone.utc))
    status, march = app.handle("GET", "/reservations/7/invoice", HOST, b"")
    assert status == 200
    assert "Total 1650.00 EGP" in march
    assert "Paid 500.00 EGP" in march
    assert "Balance due 1150.00 EGP" in march

    # Opened again in April, after April money, it is the same
    # document the command rebuilds with the original --at.
    monkeypatch.setattr(webui, "utc_now", lambda: datetime(2026, 4, 30, tzinfo=timezone.utc))
    status, april = app.handle("GET", "/reservations/7/invoice", HOST, b"")
    assert status == 200
    assert "Total 1650.00 EGP" in april
    assert "Paid 500.00 EGP" in april
    assert "Balance due 1150.00 EGP" in april
    assert "paid 700.00 EGP in all, balance due now 840.00 EGP" in april
    command = build_invoice(
        store, 7, tax_percent=10, issued_at=datetime(2026, 3, 31, tzinfo=timezone.utc)
    )
    assert command["total_cents"] == 165000
    assert command["payments_applied_cents"] == 50000
    assert command["balance_due_cents"] == 115000

    # The day page balance is today's: 1540.00 - 700.00 = 840.00,
    # tax counted once, not the sent document's 1150.00.
    status, home = app.handle("GET", "/", HOST, b"")
    assert status == 200
    assert "balance due including tax 840.00 EGP" in home


def test_since_issue_names_each_post_issue_item_with_its_tax(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Hand numbers: rent 200.00, tax 10% = 20.00, sent invoice
    # 220.00 due. Cleaning 10.00 taxed after issue carries 1.00
    # tax, so today 231.00 is due and the since-issue line names
    # both figures, not only the new balance.
    seed(store)
    ensure_tables(store)
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO shop_settings(id, name, timezone, currency, tax_percent, "
            "terms_days, updated_at) VALUES (1, 'Harbor Hire', 'Africa/Cairo', "
            "'EGP', 10, 14, '2026-03-01T08:00:00Z')"
        )
        conn.execute("UPDATE charges SET amount_cents = 20000 WHERE kind = 'rental'")
        conn.execute("DELETE FROM charges WHERE kind = 'other'")
        conn.execute("DELETE FROM payments WHERE kind != 'deposit'")
    app = WebApp(str(Path(store.path)))
    monkeypatch.setattr(webui, "utc_now", lambda: datetime(2026, 3, 31, tzinfo=timezone.utc))
    status, march = app.handle("GET", "/reservations/7/invoice", HOST, b"")
    assert status == 200
    assert "Balance due 220.00 EGP" in march
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO charges(rental_id, kind, amount_cents, note, taxable, created_at) "
            "VALUES (7, 'cleaning', 1000, 'cleaning after issue', 1, '2026-04-05T08:00:00Z')"
        )
    monkeypatch.setattr(webui, "utc_now", lambda: datetime(2026, 4, 30, tzinfo=timezone.utc))
    status, april = app.handle("GET", "/reservations/7/invoice", HOST, b"")
    assert status == 200
    assert "Balance due 220.00 EGP" in april
    assert "Since issue: cleaning 10.00 EGP, tax 1.00 EGP" in april
    assert "balance due now 231.00 EGP" in april
