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

import re
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from kitward import turnaround
from kitward.store import Store
from test_webui import (
    GOOD_CUSTOMER,
    Screen,
    add_registry,
    assert_ok,
    assert_refused,
    form_fields,
    import_customers,
    make_screen,
    rows,
)

TWO_CUSTOMERS = (
    b"code,name,contact,credit_limit\n"
    b"CUST-1,Harbor Build Ltd,ops@harborbuild.example,300.00\n"
    b"CUST-2,Second Hire Co,desk@secondhire.example,300.00\n"
)


def _shop(tmp_path: Path, customers: bytes = GOOD_CUSTOMER) -> Screen:
    screen = make_screen(tmp_path)
    add_registry(screen)
    import_customers(screen, customers)
    return screen


def _book(screen: Screen, customer: str, starts_on: str, ends_on: str) -> str:
    assert_ok(
        screen.post(
            "/booking",
            {
                "customer_code": customer,
                "asset_codes": "DRILL-1",
                "starts_on": starts_on,
                "ends_on": ends_on,
            },
        )
    )
    reservation_id = int(rows(screen.db_path, "SELECT MAX(id) FROM reservations")[0][0])
    return f"/reservations/{reservation_id}"


def _due(screen: Screen, base: str) -> str:
    match = re.search(r"Balance due ([^<]+)", screen.get(f"{base}/invoice").text)
    assert match is not None
    return match.group(1)


def _setup(screen: Screen, **values: str) -> object:
    fields = {
        "name": "Harbor Hire",
        "timezone": "Africa/Cairo",
        "currency": "EGP",
        "tax_percent": "0",
        "terms_days": "14",
    }
    fields.update(values)
    return screen.post("/setup", fields)


def test_case9_currency_change_after_quote_refuses(tmp_path: Path) -> None:
    screen = _shop(tmp_path)
    base = _book(screen, "CUST-1", "2026-03-10", "2026-03-12")
    assert rows(screen.db_path, "SELECT quoted_cents, deposit_cents FROM reservations") == [
        (5000, 10000)
    ]

    reply = assert_refused(_setup(screen, currency="USD"))
    assert "currency cannot change from EGP to USD" in reply.text
    assert rows(screen.db_path, "SELECT currency FROM shop_settings") == [("EGP",)]

    # A name-only correction is a word, not money: it saves, and the
    # quote still reads in EGP at the same numbers.
    assert_ok(_setup(screen, name="Harbor Hire Ltd"))
    assert rows(screen.db_path, "SELECT name, currency FROM shop_settings") == [
        ("Harbor Hire Ltd", "EGP")
    ]

    assert_ok(screen.post(f"{base}/checkout", {"deposit_held": "100.00", "at": "2026-03-10T09:00"}))
    assert_ok(screen.post(f"{base}/return", {"at": "2026-03-12T09:00"}))
    assert _due(screen, base) == "50.00 EGP"
    assert_ok(screen.post(f"{base}/pay", {"amount": "50.00", "method": "cash"}))
    assert_ok(screen.post(f"{base}/refund-deposit", {"amount": "100.00", "method": "cash"}))
    assert _due(screen, base) == "0.00 EGP"


def test_case1_early_checkout_blocks_second_checkout_until_return(tmp_path: Path) -> None:
    screen = _shop(tmp_path, TWO_CUSTOMERS)
    first = _book(screen, "CUST-1", "2026-03-20", "2026-03-22")
    assert_ok(
        screen.post(f"{first}/checkout", {"deposit_held": "100.00", "at": "2026-03-10T09:00"})
    )
    second = _book(screen, "CUST-2", "2026-03-11", "2026-03-13")
    assert_refused(
        screen.post(f"{second}/checkout", {"deposit_held": "100.00", "at": "2026-03-11T09:00"})
    )
    # Nothing recorded for CUST-2: one rental, one charge, one deposit.
    assert rows(screen.db_path, "SELECT COUNT(*) FROM rentals") == [(1,)]
    assert rows(screen.db_path, "SELECT kind, amount_cents FROM charges") == [("rental", 5000)]
    assert rows(screen.db_path, "SELECT kind, amount_cents FROM payments") == [("deposit", 10000)]

    assert_ok(screen.post(f"{first}/return", {"at": "2026-03-12T09:00"}))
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
    assert_ok(screen.post(f"{first}/pay", {"amount": "50.00", "method": "cash"}))
    assert_ok(screen.post(f"{first}/refund-deposit", {"amount": "100.00", "method": "cash"}))
    assert _due(screen, first) == "0.00 EGP"

    assert_ok(
        screen.post(f"{second}/checkout", {"deposit_held": "100.00", "at": "2026-03-12T10:00"})
    )
    assert_ok(screen.post(f"{second}/return", {"at": "2026-03-13T09:00"}))
    assert_ok(screen.post(f"{second}/pay", {"amount": "50.00", "method": "cash"}))
    assert_ok(screen.post(f"{second}/refund-deposit", {"amount": "100.00", "method": "cash"}))
    assert _due(screen, second) == "0.00 EGP"
    assert rows(
        screen.db_path,
        "SELECT kind, SUM(amount_cents) FROM charges GROUP BY kind",
    ) == [("rental", 10000)]
    assert rows(
        screen.db_path,
        "SELECT kind, SUM(amount_cents) FROM payments GROUP BY kind ORDER BY kind",
    ) == [("deposit", 20000), ("payment", 10000), ("refund", 20000)]


def test_case4_partial_settlement_across_return(tmp_path: Path) -> None:
    screen = _shop(tmp_path)
    base = _book(screen, "CUST-1", "2026-03-10", "2026-03-12")
    assert_ok(screen.post(f"{base}/checkout", {"deposit_held": "100.00", "at": "2026-03-10T09:00"}))
    assert_ok(screen.post(f"{base}/pay", {"amount": "20.00", "method": "cash"}))
    assert _due(screen, base) == "30.00 EGP"

    assert_ok(
        screen.post(
            f"{base}/return",
            {"at": "2026-03-12T09:00", "damage": "30.00", "cleaning": "5.00"},
        )
    )
    assert _due(screen, base) == "65.00 EGP"

    assert_ok(screen.post(f"{base}/pay", {"amount": "25.00", "method": "card"}))
    assert _due(screen, base) == "40.00 EGP"
    assert_ok(screen.post(f"{base}/correct-payment", {"amount": "10.00", "method": "card"}))
    assert _due(screen, base) == "50.00 EGP"

    assert_ok(screen.post(f"{base}/pay", {"amount": "40.00", "method": "deposit"}))
    assert _due(screen, base) == "10.00 EGP"
    assert_ok(screen.post(f"{base}/pay", {"amount": "10.00", "method": "cash"}))
    assert _due(screen, base) == "0.00 EGP"

    refund_fields = form_fields(screen.get().text, f"{base}/refund-deposit")
    refund_fields.update({"amount": "60.00", "method": "cash"})
    assert_ok(screen.submit(f"{base}/refund-deposit", refund_fields))
    # Custody is exhausted, so the form leaves the page; sending the
    # captured form again with 1.00 must still refuse, not pay twice.
    refund_fields["amount"] = "1.00"
    assert_refused(screen.submit(f"{base}/refund-deposit", refund_fields))
    assert rows(
        screen.db_path,
        "SELECT kind, method, amount_cents FROM payments ORDER BY id",
    ) == [
        ("deposit", "", 10000),
        ("payment", "cash", 2000),
        ("payment", "card", 2500),
        ("refund", "card", 1000),
        ("payment", "deposit", 4000),
        ("payment", "cash", 1000),
        ("refund", "cash", 6000),
    ]
