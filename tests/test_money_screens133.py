"""Money cases 4, 5 and 2 through the counter screens (pass 133).

Hand figures, worked before running. Drill 25.00 a day, 100.00
deposit, tax 0 unless stated.

Case 4 (partial settlement, correction handed back by a real
method): booking 2026-03-10 to 03-12 charges 50.00, deposit held
100.00, returned on time and settled by paying 50.00 from the
deposit, so 50.00 of custody remains refundable. Correcting that
payment by method "cash" hands 50.00 back over the counter and
reopens the 50.00 balance; the kept deposit stays spent, so only
the untouched 50.00 of custody is refundable -- refunding the
whole 100.00 would pay the same money twice and must refuse.
Refunding the 50.00 once and paying the reopened 50.00 in cash
closes at 0.00 due and 0.00 custody on the statement; in 150.00,
out 100.00, the shop keeps the 50.00 hire exactly once. (This
test first pinned refusing the cash correction outright; the
chosen account instead lets a real-method correction pass and
keeps the applied deposit spent, which closes the same figures
without refusing honest money handed back.)

Case 5 (cancellation/reversal, booking moved twice in a chain):
booking 2026-03-10 to 03-12 quoted 50.00/100.00, moved to
03-17..03-19 and the replacement moved again to 03-24..03-26,
same quote both times. Stale checkout forms on the two cancelled
bookings refuse whole with zero rentals and zero payments; only
the final booking checks out on 03-24, returns 03-26 with no late
charge, pays 50.00 and is refunded 100.00 once, a stale second
refund refusing. One rental charge of 5000 in the whole shop.

Case 2 (month boundary at UTC+14): shop Pacific/Kiritimati.
Booking 2026-03-30 to 04-01 quoted 50.00/100.00. Checkout typed
2026-03-31T23:30 shop time is 2026-03-31T09:30Z and its rental
charge belongs to March; return 2026-04-01T00:30 shop time with
10.00 damage belongs to April. March statement: deposit_held
10000 and rental 5000, closing 5000 owed / 10000 custody. April
opens at 5000/10000, holds the damage line only, closes
6000/10000. Pay 60.00 and refund 100.00 once, 0.00 due.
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


def test_case4_cash_correction_keeps_applied_deposit_spent(tmp_path: Path) -> None:
    screen = _shop(tmp_path)
    base = _book(screen, "2026-03-10", "2026-03-12")
    assert_ok(screen.post(f"{base}/checkout", {"deposit_held": "100.00", "at": "2026-03-10T09:00"}))
    assert_ok(screen.post(f"{base}/return", {"at": "2026-03-12T09:00"}))
    assert_ok(screen.post(f"{base}/pay", {"amount": "50.00", "method": "deposit"}))
    assert _due(screen, base) == "0.00 EGP"

    # Cash handed back reopens the balance and releases nothing:
    # the 50.00 kept from the deposit stays spent, so custody
    # refundable is the untouched 50.00 only, never the whole
    # 100.00 (that would pay the same 50.00 twice).
    assert_ok(screen.post(f"{base}/correct-payment", {"amount": "50.00", "method": "cash"}))
    assert _due(screen, base) == "50.00 EGP"
    assert_refused(screen.post(f"{base}/refund-deposit", {"amount": "100.00", "method": "cash"}))
    stale = form_fields(screen.get().text, f"{base}/refund-deposit")
    stale.update({"amount": "0.01", "method": "cash"})
    assert_ok(screen.post(f"{base}/refund-deposit", {"amount": "50.00", "method": "cash"}))
    assert_refused(screen.submit(f"{base}/refund-deposit", stale))
    assert_ok(screen.post(f"{base}/pay", {"amount": "50.00", "method": "cash"}))
    assert _due(screen, base) == "0.00 EGP"
    assert rows(screen.db_path, "SELECT kind, method, amount_cents FROM payments ORDER BY id") == [
        ("deposit", "", 10000),
        ("payment", "deposit", 5000),
        ("refund", "cash", 5000),
        ("refund", "cash", 5000),
        ("payment", "cash", 5000),
    ]
    with Store.open(screen.db_path) as store:
        statement = customer_statement(store, "CUST-1")
    assert statement["closing_balance_cents"] == 0
    assert statement["closing_custody_held_cents"] == 0


def test_case5_booking_moved_twice_settles_once(tmp_path: Path) -> None:
    screen = _shop(tmp_path)
    first = _book(screen, "2026-03-10", "2026-03-12")
    stale_first = form_fields(screen.get().text, f"{first}/checkout")
    stale_first.update({"deposit_held": "100.00", "at": "2026-03-24T09:00"})
    assert_ok(screen.post(f"{first}/modify", {"starts_on": "2026-03-17", "ends_on": "2026-03-19"}))
    second_id = rows(screen.db_path, "SELECT MAX(id) FROM reservations")[0][0]
    second = f"/reservations/{second_id}"
    stale_second = form_fields(screen.get().text, f"{second}/checkout")
    stale_second.update({"deposit_held": "100.00", "at": "2026-03-24T09:00"})
    assert_ok(screen.post(f"{second}/modify", {"starts_on": "2026-03-24", "ends_on": "2026-03-26"}))
    third_id = rows(screen.db_path, "SELECT MAX(id) FROM reservations")[0][0]
    third = f"/reservations/{third_id}"
    assert rows(
        screen.db_path, "SELECT status, quoted_cents, deposit_cents FROM reservations ORDER BY id"
    ) == [
        ("cancelled", 5000, 10000),
        ("cancelled", 5000, 10000),
        ("confirmed", 5000, 10000),
    ]

    assert_refused(screen.submit(f"{first}/checkout", stale_first))
    assert_refused(screen.submit(f"{second}/checkout", stale_second))
    assert rows(screen.db_path, "SELECT COUNT(*) FROM rentals") == [(0,)]
    assert rows(screen.db_path, "SELECT COUNT(*) FROM payments") == [(0,)]

    assert_ok(
        screen.post(f"{third}/checkout", {"deposit_held": "100.00", "at": "2026-03-24T09:00"})
    )
    assert_ok(screen.post(f"{third}/return", {"at": "2026-03-26T09:00"}))
    assert rows(screen.db_path, "SELECT kind, amount_cents FROM charges") == [("rental", 5000)]
    assert _due(screen, third) == "50.00 EGP"
    assert_ok(screen.post(f"{third}/pay", {"amount": "50.00", "method": "cash"}))
    stale = form_fields(screen.get().text, f"{third}/refund-deposit")
    stale.update({"amount": "0.01", "method": "cash"})
    assert_ok(screen.post(f"{third}/refund-deposit", {"amount": "100.00", "method": "cash"}))
    assert_refused(screen.submit(f"{third}/refund-deposit", stale))
    assert _due(screen, third) == "0.00 EGP"
    assert rows(screen.db_path, "SELECT kind, method, amount_cents FROM payments ORDER BY id") == [
        ("deposit", "", 10000),
        ("payment", "cash", 5000),
        ("refund", "cash", 10000),
    ]


def test_case2_kiritimati_month_boundary(tmp_path: Path) -> None:
    screen = Screen(tmp_path / "kitward.db")
    assert_ok(
        screen.post(
            "/setup",
            {
                "name": "Harbor Hire",
                "timezone": "Pacific/Kiritimati",
                "currency": "EGP",
                "tax_percent": "0",
                "terms_days": "14",
            },
        )
    )
    add_registry(screen)
    import_customers(screen, GOOD_CUSTOMER)
    base = _book(screen, "2026-03-30", "2026-04-01")
    assert rows(screen.db_path, "SELECT quoted_cents, deposit_cents FROM reservations") == [
        (5000, 10000)
    ]
    assert_ok(screen.post(f"{base}/checkout", {"deposit_held": "100.00", "at": "2026-03-31T23:30"}))
    assert_ok(screen.post(f"{base}/return", {"at": "2026-04-01T00:30", "damage": "10.00"}))
    assert rows(screen.db_path, "SELECT kind, amount_cents FROM charges ORDER BY id") == [
        ("rental", 5000),
        ("damage", 1000),
    ]
    assert _due(screen, base) == "60.00 EGP"

    zone = ZoneInfo("Pacific/Kiritimati")
    with Store.open(screen.db_path) as store:
        march = customer_statement(
            store, "CUST-1", datetime(2026, 3, 1, tzinfo=zone), datetime(2026, 4, 1, tzinfo=zone)
        )
        april = customer_statement(
            store, "CUST-1", datetime(2026, 4, 1, tzinfo=zone), datetime(2026, 5, 1, tzinfo=zone)
        )
    assert [(line["kind"], line["amount_cents"]) for line in march["lines"]] == [
        ("deposit_held", 10000),
        ("rental", 5000),
    ]
    assert march["closing_balance_cents"] == 5000
    assert march["closing_custody_held_cents"] == 10000
    assert [(line["kind"], line["amount_cents"]) for line in april["lines"]] == [("damage", 1000)]
    assert april["opening_balance_cents"] == 5000
    assert april["opening_custody_held_cents"] == 10000
    assert april["closing_balance_cents"] == 6000
    assert april["closing_custody_held_cents"] == 10000

    assert_ok(screen.post(f"{base}/pay", {"amount": "60.00", "method": "cash"}))
    stale = form_fields(screen.get().text, f"{base}/refund-deposit")
    stale.update({"amount": "0.01", "method": "cash"})
    assert_ok(screen.post(f"{base}/refund-deposit", {"amount": "100.00", "method": "cash"}))
    assert_refused(screen.submit(f"{base}/refund-deposit", stale))
    assert _due(screen, base) == "0.00 EGP"
