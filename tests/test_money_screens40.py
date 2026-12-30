"""Money cases 1, 2 and 10 through the screen forms (pass 40).

Hand figures, worked before running. Tax 0, today pinned by mock
to 2026-12-30. The drill is 25.00 a day with a 100.00 deposit.

Case 1 (custody handed back by a method that crosses no counter):
hire 2 days = 50.00, deposit held 100.00, returned on time. A
deposit refund of 100.00 by method "deposit" must refuse whole:
that method keeps custody against the balance, it does not hand
money back, so recording it would make the 100.00 custody vanish
while the 50.00 balance stayed due. Zero rows change. Refunding
50.00 in cash and paying the 50.00 balance by method "deposit"
then closes at 0.00 due and 0.00 held, and a second refund of
1.00 refuses.

Case 2 (month boundary in a shop east of UTC): shop timezone
Asia/Dubai (UTC+4). Checkout typed 2026-04-01T00:30 Dubai time is
2026-03-31T20:30Z, April money in Dubai. March in Dubai
[2026-02-28T20:00Z, 2026-03-31T20:00Z) closes 0.00 owed and
0.00 custody with no lines; April opens 0.00, shows the 100.00
deposit and the 50.00 hire, and closes 50.00 owed / 100.00
custody. A 10.00 damage charge on return 2026-04-03 stays in
April: closing 60.00 owed.

Case 10 (overdue and still out): hire 2026-12-27 to 2026-12-29
= 50.00, deposit 100.00. On 2026-12-30 the rental is still
listed out with its return form; refunding the deposit while it
is out refuses and changes nothing; paying 20.00 while out
leaves 30.00 due and the rental still listed. Returning
2026-12-30 adds one late day 25.00: total 75.00, due 55.00.
Paying 55.00 and refunding the 100.00 deposit closes 0.00/0.00.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from kitward.ledger_reports import customer_statement
from kitward.store import Store
from test_webui import Screen, add_registry, assert_ok, assert_refused, form_fields, rows


@pytest.fixture(autouse=True)
def pinned_today(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("kitward.store.shop_today", lambda store: date(2026, 12, 30))


def make_shop(tmp_path: Path, timezone: str = "Africa/Cairo") -> Screen:
    screen = Screen(tmp_path / "kitward.db")
    assert_ok(
        screen.post(
            "/setup",
            {
                "name": "Harbor Hire",
                "timezone": timezone,
                "currency": "EGP",
                "tax_percent": "0",
                "terms_days": "14",
            },
        )
    )
    add_registry(screen)
    assert_ok(
        screen.post(
            "/customer",
            {"code": "CUST-1", "name": "Harbor Build", "contact": "", "credit_limit": "300.00"},
        )
    )
    return screen


def book(screen: Screen, starts: str, ends: str) -> str:
    assert_ok(
        screen.post(
            "/booking",
            {
                "customer_code": "CUST-1",
                "asset_codes": "DRILL-1",
                "starts_on": starts,
                "ends_on": ends,
            },
        )
    )
    reservation_id = rows(screen.db_path, "SELECT MAX(id) FROM reservations")[0][0]
    return f"/reservations/{reservation_id}"


def statement(screen: Screen, starts: str, ends: str) -> dict:
    with Store.open(screen.db_path) as store:
        return customer_statement(store, "CUST-1", starts, ends)


def test_case1_deposit_refund_by_deposit_method_refused(tmp_path: Path) -> None:
    screen = make_shop(tmp_path)
    base = book(screen, "2026-12-27", "2026-12-29")
    assert_ok(screen.post(f"{base}/checkout", {"deposit_held": "100.00", "at": "2026-12-27T09:00"}))
    assert_ok(
        screen.post(
            f"{base}/return", {"at": "2026-12-29T09:00", "damage": "0.00", "cleaning": "0.00"}
        )
    )

    refused = assert_refused(
        screen.post(f"{base}/refund-deposit", {"amount": "100.00", "method": "deposit"})
    )
    assert "deposit" in refused.text.lower()
    assert rows(screen.db_path, "SELECT kind, method, amount_cents FROM payments ORDER BY id") == [
        ("deposit", "", 10000)
    ]
    invoice = screen.get(f"{base}/invoice").text
    assert "Balance due 50.00 EGP" in invoice

    assert_ok(screen.post(f"{base}/refund-deposit", {"amount": "50.00", "method": "cash"}))
    stale = form_fields(screen.get().text, f"{base}/refund-deposit")
    stale.update({"amount": "1.00", "method": "cash"})
    assert_ok(screen.post(f"{base}/pay", {"amount": "50.00", "method": "deposit"}))
    assert_refused(screen.submit(f"{base}/refund-deposit", stale))
    invoice = screen.get(f"{base}/invoice").text
    assert "Paid 50.00 EGP" in invoice
    assert "Balance due 0.00 EGP" in invoice
    assert rows(
        screen.db_path,
        "SELECT kind, method, amount_cents FROM payments WHERE kind = 'refund' ORDER BY id",
    ) == [("refund", "cash", 5000)]


def test_case2_dubai_month_boundary(tmp_path: Path) -> None:
    screen = make_shop(tmp_path, timezone="Asia/Dubai")
    base = book(screen, "2026-04-01", "2026-04-03")
    assert_ok(screen.post(f"{base}/checkout", {"deposit_held": "100.00", "at": "2026-04-01T00:30"}))

    march = statement(screen, "2026-02-28T20:00:00Z", "2026-03-31T20:00:00Z")
    assert march["lines"] == []
    assert march["closing_balance_cents"] == 0
    assert march["closing_custody_held_cents"] == 0

    april = statement(screen, "2026-03-31T20:00:00Z", "2026-04-30T20:00:00Z")
    assert april["opening_balance_cents"] == 0
    assert [(line["kind"], line["amount_cents"]) for line in april["lines"]] == [
        ("deposit_held", 10000),
        ("rental", 5000),
    ]
    assert april["closing_balance_cents"] == 5000
    assert april["closing_custody_held_cents"] == 10000

    assert_ok(
        screen.post(
            f"{base}/return", {"at": "2026-04-03T09:00", "damage": "10.00", "cleaning": "0.00"}
        )
    )
    april = statement(screen, "2026-03-31T20:00:00Z", "2026-04-30T20:00:00Z")
    assert april["closing_balance_cents"] == 6000
    assert april["closing_custody_held_cents"] == 10000


def test_case10_overdue_out_deposit_refund_refused(tmp_path: Path) -> None:
    screen = make_shop(tmp_path)
    base = book(screen, "2026-12-27", "2026-12-29")
    assert_ok(screen.post(f"{base}/checkout", {"deposit_held": "100.00", "at": "2026-12-27T09:00"}))

    page = screen.get().text
    assert f'action="{base}/return"' in page
    stale = form_fields(page, f"{base}/return")
    stale.update({"amount": "100.00", "method": "cash"})
    assert_refused(screen.submit(f"{base}/refund-deposit", stale))
    assert rows(screen.db_path, "SELECT kind, amount_cents FROM payments ORDER BY id") == [
        ("deposit", 10000)
    ]

    assert_ok(screen.post(f"{base}/pay", {"amount": "20.00", "method": "cash"}))
    invoice = screen.get(f"{base}/invoice").text
    assert "Balance due 30.00 EGP" in invoice
    assert f'action="{base}/return"' in screen.get().text

    assert_ok(
        screen.post(
            f"{base}/return", {"at": "2026-12-30T09:00", "damage": "0.00", "cleaning": "0.00"}
        )
    )
    invoice = screen.get(f"{base}/invoice").text
    assert "Total 75.00 EGP" in invoice
    assert "Balance due 55.00 EGP" in invoice
    assert_ok(screen.post(f"{base}/pay", {"amount": "55.00", "method": "cash"}))
    assert_ok(screen.post(f"{base}/refund-deposit", {"amount": "100.00", "method": "cash"}))
    invoice = screen.get(f"{base}/invoice").text
    assert "Balance due 0.00 EGP" in invoice
