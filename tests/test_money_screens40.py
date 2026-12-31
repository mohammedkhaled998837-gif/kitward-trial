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

from money_screen_helpers import (
    assert_invoice,
    checkout,
    december_counter_shop,
    hire_and_return,
    pay,
    pay_and_refund,
    payments_of,
    refund,
    refunds_of,
    return_asset,
    stale_form,
    statement_of,
)
from money_screen_helpers import book_reservation as book
from test_webui import Screen, assert_refused, form_fields, rows


@pytest.fixture(autouse=True)
def pinned_today(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("kitward.store.shop_today", lambda store: date(2026, 12, 30))


def statement(screen: Screen, starts: str, ends: str) -> dict:
    return statement_of(screen, "CUST-1", starts, ends)


def test_case1_deposit_refund_by_deposit_method_refused(tmp_path: Path) -> None:
    screen = december_counter_shop(tmp_path, asset=None)
    base = book(screen, "2026-12-27", "2026-12-29")
    hire_and_return(screen, base, "2026-12-27T09:00", "2026-12-29T09:00", "0.00")

    refused = assert_refused(
        screen.post(f"{base}/refund-deposit", {"amount": "100.00", "method": "deposit"})
    )
    assert "deposit" in refused.text.lower()
    assert payments_of(screen) == [("deposit", "", 10000)]
    assert_invoice(screen, base, "Balance due 50.00 EGP")

    refund(screen, base, "50.00")
    stale = stale_form(screen, f"{base}/refund-deposit", amount="1.00", method="cash")
    pay(screen, base, "50.00", "deposit")
    assert_refused(screen.submit(f"{base}/refund-deposit", stale))
    # Sent invoice paid 0.00/due 50.00; since issue paid in full.
    assert_invoice(
        screen,
        base,
        "Paid 0.00 EGP",
        "Balance due 50.00 EGP",
        "paid 50.00 EGP in all, balance due now 0.00 EGP",
    )
    assert refunds_of(screen) == [("refund", "cash", 5000)]


def test_case2_dubai_month_boundary(tmp_path: Path) -> None:
    screen = december_counter_shop(tmp_path, timezone="Asia/Dubai", asset=None)
    base = book(screen, "2026-04-01", "2026-04-03")
    checkout(screen, base, "2026-04-01T00:30")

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

    return_asset(screen, base, "2026-04-03T09:00", "10.00", cleaning="0.00")
    april = statement(screen, "2026-03-31T20:00:00Z", "2026-04-30T20:00:00Z")
    assert april["closing_balance_cents"] == 6000
    assert april["closing_custody_held_cents"] == 10000


def test_case10_overdue_out_deposit_refused(tmp_path: Path) -> None:
    screen = december_counter_shop(tmp_path, asset=None)
    base = book(screen, "2026-12-27", "2026-12-29")
    checkout(screen, base, "2026-12-27T09:00")

    page = screen.get().text
    assert f'action="{base}/return"' in page
    stale = form_fields(page, f"{base}/return")
    stale.update({"amount": "100.00", "method": "cash"})
    assert_refused(screen.submit(f"{base}/refund-deposit", stale))
    assert rows(screen.db_path, "SELECT kind, amount_cents FROM payments ORDER BY id") == [
        ("deposit", 10000)
    ]

    pay(screen, base, "20.00", "cash")
    assert_invoice(screen, base, "Balance due 30.00 EGP")
    assert f'action="{base}/return"' in screen.get().text

    return_asset(screen, base, "2026-12-30T09:00", "0.00", cleaning="0.00")
    # Issued on return: total 75.00, paid 0.00, due 75.00 on the
    # document; the 20.00 paid while out is since-issue money
    # here, so today's balance due is 55.00.
    assert_invoice(
        screen,
        base,
        "Total 75.00 EGP",
        "Balance due 75.00 EGP",
        "paid 20.00 EGP in all, balance due now 55.00 EGP",
    )
    pay_and_refund(screen, base, pay_amount="55.00", due=None)
    assert_invoice(screen, base, "Balance due 75.00 EGP", "balance due now 0.00 EGP")
