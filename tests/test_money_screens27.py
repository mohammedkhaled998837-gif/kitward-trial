"""Money cases 2, 5 and 7 through the screen forms, hand figures first.

Tax is 0%, DRILL-1 hires at 25.00 a day with a 100.00 deposit, and
the shop timezone is Africa/Cairo.

Case 2 (month boundary): booking 2026-03-31 to 2026-04-02 is two
charged days, quoted 50.00. Checkout typed 2026-04-01T00:30 shop
time puts the 50.00 rental charge and the 100.00 deposit held in
April only: the March statement window closes at 0.00 owed and 0.00
custody, April opens at 0.00 and closes at 50.00 owed with 100.00
custody. Changing the shop timezone to UTC afterwards would read
that same instant as 2026-03-31 and move the money into March, so
once a booking exists the timezone must refuse to change, exactly
as the currency already does; before any booking it may still be
corrected.

Case 5 (cancellation inside a move): two confirmed bookings for the
same drill, 2026-03-10 to 03-12 and 2026-03-20 to 03-22, each
quoted 50.00 with a 100.00 deposit. Moving the first onto the
second's days clashes, so the whole move rolls back: both bookings
stay confirmed at 50.00 and no third booking appears. Moving the
first to the free days 2026-03-24 to 03-26 then works: the old
booking is cancelled, the new one is confirmed quoted 50.00, and
the second booking is untouched.

Case 7 (same movement recorded twice): one bookings file with a
single row, CUST-1 and DRILL-1 for 2026-03-10 to 03-12, quoted
50.00 with a 100.00 deposit. Applying the preview creates that one
booking; applying the same form again and previewing the same file
again both refuse, so the booking and its money exist exactly
once. Checking it out and returning it on time charges 50.00 once,
paying 50.00 and refunding the 100.00 deposit close it at 0.00 due
and 0.00 held.
"""

from __future__ import annotations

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
    import_customers,
    make_screen,
    rows,
)

CAIRO = ZoneInfo("Africa/Cairo")
BOOKINGS_FILE = (
    b"customer_code,asset_code,starts_on,ends_on\nCUST-1,DRILL-1,2026-03-10,2026-03-12\n"
)


def _shop(tmp_path: Path) -> Screen:
    screen = make_screen(tmp_path)
    add_registry(screen)
    import_customers(screen, GOOD_CUSTOMER)
    return screen


def _book(screen: Screen, starts_on: str, ends_on: str) -> None:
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


def _month(screen: Screen, month: int) -> tuple[int, int, int, int]:
    start = datetime(2026, month, 1, tzinfo=CAIRO)
    end = datetime(2026, month + 1, 1, tzinfo=CAIRO)
    with Store.open(screen.db_path) as store:
        statement = customer_statement(store, "CUST-1", start, end)
    return (
        int(statement["opening_balance_cents"]),
        int(statement["closing_balance_cents"]),
        int(statement["opening_custody_held_cents"]),
        int(statement["closing_custody_held_cents"]),
    )


def test_timezone_change_cannot_move_money_across_a_month(tmp_path: Path) -> None:
    screen = _shop(tmp_path)
    # Before any booking the timezone is still a correctable setting.
    assert_ok(screen.post("/setup", {"timezone": "UTC"}))
    assert_ok(screen.post("/setup", {"timezone": "Africa/Cairo"}))

    _book(screen, "2026-03-31", "2026-04-02")
    assert_ok(
        screen.post(
            "/reservations/1/checkout",
            {"deposit_held": "100.00", "at": "2026-04-01T00:30"},
        )
    )
    assert _month(screen, 3) == (0, 0, 0, 0)
    assert _month(screen, 4) == (0, 5000, 0, 10000)

    refused = assert_refused(screen.post("/setup", {"timezone": "UTC"}))
    assert "timezone" in refused.text.lower()
    assert rows(screen.db_path, "SELECT timezone FROM shop_settings") == [("Africa/Cairo",)]
    assert _month(screen, 3) == (0, 0, 0, 0)
    assert _month(screen, 4) == (0, 5000, 0, 10000)


def test_move_onto_a_clash_rolls_the_whole_move_back(tmp_path: Path) -> None:
    screen = _shop(tmp_path)
    _book(screen, "2026-03-10", "2026-03-12")
    _book(screen, "2026-03-20", "2026-03-22")

    assert_refused(
        screen.post(
            "/reservations/1/modify",
            {"starts_on": "2026-03-20", "ends_on": "2026-03-22"},
        )
    )
    assert rows(
        screen.db_path,
        "SELECT id, status, quoted_cents, deposit_cents FROM reservations ORDER BY id",
    ) == [(1, "confirmed", 5000, 10000), (2, "confirmed", 5000, 10000)]

    assert_ok(
        screen.post(
            "/reservations/1/modify",
            {"starts_on": "2026-03-24", "ends_on": "2026-03-26"},
        )
    )
    assert rows(
        screen.db_path,
        "SELECT id, status, quoted_cents, deposit_cents FROM reservations ORDER BY id",
    ) == [
        (1, "cancelled", 5000, 10000),
        (2, "confirmed", 5000, 10000),
        (3, "confirmed", 5000, 10000),
    ]


def test_same_bookings_file_cannot_record_the_booking_twice(tmp_path: Path) -> None:
    screen = _shop(tmp_path)
    preview = assert_ok(
        screen.preview("bookings", BOOKINGS_FILE, filename="b.csv", date_format="%Y-%m-%d")
    )
    applied, fields = screen.apply("bookings", preview)
    assert_ok(applied)
    assert rows(
        screen.db_path,
        "SELECT id, status, quoted_cents, deposit_cents FROM reservations",
    ) == [(1, "confirmed", 5000, 10000)]

    assert_refused(screen.submit("/import/bookings/apply", fields))
    assert_refused(
        screen.preview("bookings", BOOKINGS_FILE, filename="b.csv", date_format="%Y-%m-%d")
    )
    assert rows(screen.db_path, "SELECT COUNT(*) FROM reservations") == [(1,)]

    assert_ok(
        screen.post(
            "/reservations/1/checkout",
            {"deposit_held": "100.00", "at": "2026-03-10T09:00"},
        )
    )
    assert_ok(
        screen.post(
            "/reservations/1/return",
            {"at": "2026-03-12T09:00", "damage": "0.00", "cleaning": "0.00"},
        )
    )
    assert rows(screen.db_path, "SELECT kind, amount_cents FROM charges") == [("rental", 5000)]
    assert_ok(screen.post("/reservations/1/pay", {"amount": "50.00", "method": "cash"}))
    assert_ok(screen.post("/reservations/1/refund-deposit", {"amount": "100.00", "method": "cash"}))
    invoice = screen.get("/reservations/1/invoice").text
    assert "Total 50.00" in invoice
    assert "Paid 50.00" in invoice
    assert "Balance due 0.00" in invoice
