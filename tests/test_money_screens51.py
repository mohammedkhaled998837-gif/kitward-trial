"""Money cases 4, 2 and 10 through the counter screens (pass 51).

Hand figures, worked before running. Drill 25.00 a day, 100.00
deposit, tax 0 unless stated.

Case 4 (partial settlement by deposit, forged applied marker):
booking 2026-03-10 to 03-12 charges 50.00, deposit held 100.00,
returned on time. The pay form reads a note field; sending it with
the note "deposit applied to balance" and method deposit must
refuse by name and record nothing: that note is the marker
apply_deposit_to_balance writes together with its custody twin
row, and a hand payment carrying it alone leaves the customer
statement showing 100.00 custody still held after 50.00 was spent
and 50.00 refunded -- 50.00 of phantom custody no report can
settle. The honest hand payment of 50.00 by deposit then closes
the balance, statement custody falls to 50.00, refunding that
50.00 once leaves statement balance and custody both 0.00, and a
stale second refund refuses.

Case 2 (month boundary west of UTC across spring-forward): shop
America/New_York, USD. Booking 2026-03-07 to 03-09 quotes two
days = 50.00 although the clock jumps an hour on 03-08, deposit
100.00. Checkout 03-07 09:00 New York, return 03-09 09:00: no
late charge, charges rental 5000 only. The March statement window
[2026-03-01, 2026-04-01) New York holds deposit_held 10000 and
rental 5000, closing balance 5000 and custody 10000; the April
window opens at 5000/10000 with no March line repeated. Pay
50.00 and refund 100.00 close at 0.00 due.

Case 10 (overdue rental, customer blocked while it is out):
booking 2026-03-10 to 03-12 charges 50.00, deposit 100.00,
checked out 03-10. Blocking the customer while the drill is out
must not strand the money: the rental stays listed out with its
return form, a new booking for the blocked customer refuses and
records nothing, but return on 03-13 (one late day, 25.00) lands
total 75.00, paying 75.00 and refunding the 100.00 deposit close
at 0.00 due and 0.00 custody even while blocked.
"""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from kitward.ledger_reports import customer_statement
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


def _shop(tmp_path: Path) -> Screen:
    screen = make_screen(tmp_path)
    add_registry(screen)
    import_customers(screen, GOOD_CUSTOMER)
    return screen


def _book(screen: Screen, starts_on: str, ends_on: str) -> str:
    assert_ok(
        screen.post(
            "/booking",
            {
                "customer_code": "CUST-1",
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


def test_case4_forged_applied_marker_note_refuses(tmp_path: Path) -> None:
    screen = _shop(tmp_path)
    base = _book(screen, "2026-03-10", "2026-03-12")
    assert_ok(screen.post(f"{base}/checkout", {"deposit_held": "100.00", "at": "2026-03-10T09:00"}))
    assert_ok(screen.post(f"{base}/return", {"at": "2026-03-12T09:00"}))
    assert _due(screen, base) == "50.00 EGP"

    fields = form_fields(screen.get().text, f"{base}/pay")
    fields.update({"amount": "50.00", "method": "deposit", "note": "deposit applied to balance"})
    reply = assert_refused(screen.submit(f"{base}/pay", fields))
    assert "deposit applied to balance" in reply.text
    # Nothing recorded: only the checkout deposit row stands.
    assert rows(screen.db_path, "SELECT kind, method, amount_cents FROM payments") == [
        ("deposit", "", 10000)
    ]
    assert _due(screen, base) == "50.00 EGP"

    assert_ok(screen.post(f"{base}/pay", {"amount": "50.00", "method": "deposit"}))
    assert _due(screen, base) == "0.00 EGP"
    with Store.open(screen.db_path) as store:
        statement = customer_statement(store, "CUST-1")
    assert statement["closing_balance_cents"] == 0
    assert statement["closing_custody_held_cents"] == 5000

    refund_fields = form_fields(screen.get().text, f"{base}/refund-deposit")
    refund_fields.update({"amount": "50.00", "method": "cash"})
    assert_ok(screen.submit(f"{base}/refund-deposit", refund_fields))
    assert_refused(screen.submit(f"{base}/refund-deposit", refund_fields))
    with Store.open(screen.db_path) as store:
        statement = customer_statement(store, "CUST-1")
    assert statement["closing_balance_cents"] == 0
    assert statement["closing_custody_held_cents"] == 0
    assert rows(screen.db_path, "SELECT kind, method, amount_cents FROM payments ORDER BY id") == [
        ("deposit", "", 10000),
        ("payment", "deposit", 5000),
        ("refund", "cash", 5000),
    ]


def test_case2_new_york_spring_forward_month(tmp_path: Path) -> None:
    screen = Screen(tmp_path / "kitward.db")
    assert_ok(
        screen.post(
            "/setup",
            {
                "name": "Harbor Hire",
                "timezone": "America/New_York",
                "currency": "USD",
                "tax_percent": "0",
                "terms_days": "14",
            },
        )
    )
    add_registry(screen)
    import_customers(screen, GOOD_CUSTOMER)
    base = _book(screen, "2026-03-07", "2026-03-09")
    assert rows(screen.db_path, "SELECT quoted_cents, deposit_cents FROM reservations") == [
        (5000, 10000)
    ]
    assert_ok(screen.post(f"{base}/checkout", {"deposit_held": "100.00", "at": "2026-03-07T09:00"}))
    assert_ok(screen.post(f"{base}/return", {"at": "2026-03-09T09:00"}))
    assert rows(screen.db_path, "SELECT kind, amount_cents FROM charges") == [("rental", 5000)]
    assert _due(screen, base) == "50.00 USD"

    zone = ZoneInfo("America/New_York")
    with Store.open(screen.db_path) as store:
        march = customer_statement(
            store,
            "CUST-1",
            datetime(2026, 3, 1, tzinfo=zone),
            datetime(2026, 4, 1, tzinfo=zone),
        )
        april = customer_statement(
            store,
            "CUST-1",
            datetime(2026, 4, 1, tzinfo=zone),
            datetime(2026, 5, 1, tzinfo=zone),
        )
    assert [(line["kind"], line["amount_cents"]) for line in march["lines"]] == [
        ("deposit_held", 10000),
        ("rental", 5000),
    ]
    assert march["closing_balance_cents"] == 5000
    assert march["closing_custody_held_cents"] == 10000
    assert april["lines"] == []
    assert april["opening_balance_cents"] == 5000
    assert april["opening_custody_held_cents"] == 10000

    assert_ok(screen.post(f"{base}/pay", {"amount": "50.00", "method": "cash"}))
    assert_ok(screen.post(f"{base}/refund-deposit", {"amount": "100.00", "method": "cash"}))
    assert _due(screen, base) == "0.00 USD"


def test_case10_blocked_while_overdue_still_settles(tmp_path: Path) -> None:
    screen = _shop(tmp_path)
    base = _book(screen, "2026-03-10", "2026-03-12")
    assert_ok(screen.post(f"{base}/checkout", {"deposit_held": "100.00", "at": "2026-03-10T09:00"}))
    assert_ok(screen.post("/customers/CUST-1/block", {}))

    home = screen.get().text
    assert "Rental 1: out" in home
    assert f'action="{base}/return"' in home
    assert_refused(
        screen.post(
            "/booking",
            {
                "customer_code": "CUST-1",
                "asset_codes": "DRILL-1",
                "starts_on": "2026-03-20",
                "ends_on": "2026-03-22",
            },
        )
    )
    assert rows(screen.db_path, "SELECT COUNT(*) FROM reservations") == [(1,)]

    assert_ok(screen.post(f"{base}/return", {"at": "2026-03-13T09:00"}))
    assert rows(screen.db_path, "SELECT kind, amount_cents FROM charges ORDER BY id") == [
        ("rental", 5000),
        ("late", 2500),
    ]
    assert _due(screen, base) == "75.00 EGP"
    assert_ok(screen.post(f"{base}/pay", {"amount": "75.00", "method": "cash"}))
    assert_ok(screen.post(f"{base}/refund-deposit", {"amount": "100.00", "method": "cash"}))
    assert _due(screen, base) == "0.00 EGP"
    with Store.open(screen.db_path) as store:
        statement = customer_statement(store, "CUST-1")
    assert statement["closing_balance_cents"] == 0
    assert statement["closing_custody_held_cents"] == 0
