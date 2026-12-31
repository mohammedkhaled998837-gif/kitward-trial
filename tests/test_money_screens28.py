"""Money cases 9, 1 and 4 through the counter screens (pass 28).

Hand figures, worked before running. Tax 0, shop Africa/Cairo, drill
25.00 a day with a 100.00 deposit.

Case 9 (correcting a word in a quoted debt): booking 2026-03-10 to
03-12 quotes two days = 50.00 with a 100.00 deposit, in EGP. Before
any checkout, changing the shop currency to USD on the setup form
must refuse by name and save nothing: the customer already holds a
50.00 EGP quote, and relabelling it 50.00 USD converts nothing.
Renaming the shop alone is a harmless word correction and saves.
Checkout, return, pay 50.00 and refund 100.00 then close at 0.00 due
in EGP.

Case 1 (the same kit handed out twice): CUST-1 books 2026-03-20 to
03-22 (50.00) and checks the drill out early on 03-10, deposit
100.00. CUST-2 books the same drill 03-11 to 03-13 (50.00); that
window does not clash with CUST-1's booked window, but the drill is
physically out, so CUST-2's checkout on 03-11 must refuse and record
no rental, charge or deposit for CUST-2. CUST-1 returns 03-12, pays
50.00, refunds 100.00. Only then CUST-2 checks out 03-12, returns
03-13, pays 50.00 and refunds 100.00. Two rentals, charges 50.00
each, deposits 100.00 each, both invoices 0.00 due.

Case 4 (partial settlement across the return): booking 2026-03-10
to 03-12 charges 50.00, deposit held 100.00. Paying 20.00 cash
while still out leaves 30.00 due. Return 03-12 with 30.00 damage
and 5.00 cleaning: total 85.00, paid 20.00, due 65.00. Pay 25.00
card: due 40.00. Correct 10.00 of it back: paid 35.00, due 50.00,
the cash part standing. Pay 40.00 by deposit: due 10.00, custody
60.00. Pay the last 10.00 cash: due 0.00. Refund the remaining
60.00 custody once; 1.00 more refuses and records nothing.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from kitward import turnaround
from kitward.store import Store
from money_screen_helpers import (
    assert_charges,
    assert_currency_locked,
    assert_due,
    assert_payments,
    booked_shop,
    checkout,
    correct_expect_due,
    hire_and_return,
    pay_and_refund,
    pay_expect_due,
    quoted_of,
    return_asset,
    two_customers,
)
from money_screen_helpers import book_reservation as _book
from test_webui import assert_ok, assert_refused, form_fields, rows

TWO_CUSTOMERS = two_customers("300.00", "Second Hire Co", "desk@secondhire.example")


def test_case9_currency_change_after_quote_refuses(tmp_path: Path) -> None:
    screen, base = booked_shop(tmp_path, "2026-03-10", "2026-03-12")
    assert quoted_of(screen) == [(5000, 10000)]

    # A name-only correction is a word, not money: it saves, and the
    # quote still reads in EGP at the same numbers.
    assert_currency_locked(screen, rename_saves=True)

    hire_and_return(screen, base, "2026-03-10T09:00", "2026-03-12T09:00")
    assert_due(screen, base, "50.00 EGP")
    pay_and_refund(screen, base)


def test_case1_early_checkout_blocks_second_checkout_until_return(tmp_path: Path) -> None:
    screen, first = booked_shop(tmp_path, "2026-03-20", "2026-03-22", customers=TWO_CUSTOMERS)
    checkout(screen, first, "2026-03-10T09:00")
    second = _book(screen, "2026-03-11", "2026-03-13", customer_code="CUST-2")
    assert_refused(
        screen.post(f"{second}/checkout", {"deposit_held": "100.00", "at": "2026-03-11T09:00"})
    )
    # Nothing recorded for CUST-2: one rental, one charge, one deposit.
    assert rows(screen.db_path, "SELECT COUNT(*) FROM rentals") == [(1,)]
    assert_charges(screen, ("rental", 5000))
    assert rows(screen.db_path, "SELECT kind, amount_cents FROM payments") == [("deposit", 10000)]

    return_asset(screen, first, "2026-03-12T09:00")
    # The returned drill sits in turnaround and the screen has no
    # turnaround control yet, so the operator step is the module call
    # the counter program itself uses (as in test_webui's full day).
    with Store.open(screen.db_path) as store:
        turnaround.mark_ready(
            store,
            "counter",
            "DRILL-1",
            at=datetime(2026, 3, 12, 9, 30, tzinfo=ZoneInfo("Africa/Cairo")),
        )
    pay_and_refund(screen, first)

    hire_and_return(screen, second, "2026-03-12T10:00", "2026-03-13T09:00")
    pay_and_refund(screen, second)
    assert rows(
        screen.db_path,
        "SELECT kind, SUM(amount_cents) FROM charges GROUP BY kind",
    ) == [("rental", 10000)]
    assert rows(
        screen.db_path,
        "SELECT kind, SUM(amount_cents) FROM payments GROUP BY kind ORDER BY kind",
    ) == [("deposit", 20000), ("payment", 10000), ("refund", 20000)]


def test_case4_partial_settlement_across_return(tmp_path: Path) -> None:
    screen, base = booked_shop(tmp_path, "2026-03-10", "2026-03-12")
    checkout(screen, base, "2026-03-10T09:00")
    pay_expect_due(screen, base, "20.00", "cash", "30.00 EGP")

    return_asset(screen, base, "2026-03-12T09:00", "30.00", cleaning="5.00")
    assert_due(screen, base, "65.00 EGP")

    pay_expect_due(screen, base, "25.00", "card", "40.00 EGP")
    correct_expect_due(screen, base, "10.00", "card", "50.00 EGP")

    pay_expect_due(screen, base, "40.00", "deposit", "10.00 EGP")
    pay_expect_due(screen, base, "10.00", "cash", "0.00 EGP")

    refund_fields = form_fields(screen.get().text, f"{base}/refund-deposit")
    refund_fields.update({"amount": "60.00", "method": "cash"})
    assert_ok(screen.submit(f"{base}/refund-deposit", refund_fields))
    # Custody is exhausted, so the form leaves the page; sending the
    # captured form again with 1.00 must still refuse, not pay twice.
    refund_fields["amount"] = "1.00"
    assert_refused(screen.submit(f"{base}/refund-deposit", refund_fields))
    assert_payments(
        screen,
        ("deposit", "", 10000),
        ("payment", "cash", 2000),
        ("payment", "card", 2500),
        ("refund", "card", 1000),
        ("payment", "deposit", 4000),
        ("payment", "cash", 1000),
        ("refund", "cash", 6000),
    )
