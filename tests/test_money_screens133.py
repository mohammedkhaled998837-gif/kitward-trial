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

from pathlib import Path
from zoneinfo import ZoneInfo

from money_screen_helpers import (
    assert_charges,
    assert_due,
    assert_month_boundary_statement,
    assert_payments,
    booked_shop,
    closing_of,
    correct_expect_due,
    hire_and_return,
    latest_reservation,
    move_booking,
    pay_expect_due,
    quoted_of,
    refund_once,
    returned_shop,
    shop_in_timezone,
    stale_form,
)
from money_screen_helpers import book_reservation as _book
from test_webui import assert_ok, assert_refused, rows


def test_case4_cash_correction_keeps_applied_deposit_spent(tmp_path: Path) -> None:
    screen, base = returned_shop(tmp_path, "2026-03-10", "2026-03-12")
    pay_expect_due(screen, base, "50.00", "deposit", "0.00 EGP")

    # Cash handed back reopens the balance and releases nothing:
    # the 50.00 kept from the deposit stays spent, so custody
    # refundable is the untouched 50.00 only, never the whole
    # 100.00 (that would pay the same 50.00 twice).
    correct_expect_due(screen, base, "50.00", "cash", "50.00 EGP")
    assert_refused(screen.post(f"{base}/refund-deposit", {"amount": "100.00", "method": "cash"}))
    refund_once(screen, base, "50.00")
    pay_expect_due(screen, base, "50.00", "cash", "0.00 EGP")
    assert_payments(
        screen,
        ("deposit", "", 10000),
        ("payment", "deposit", 5000),
        ("refund", "cash", 5000),
        ("refund", "cash", 5000),
        ("payment", "cash", 5000),
    )
    assert closing_of(screen) == (0, 0)


def test_case5_booking_moved_twice_settles_once(tmp_path: Path) -> None:
    screen, first = booked_shop(tmp_path, "2026-03-10", "2026-03-12")
    stale_first = stale_form(
        screen, f"{first}/checkout", deposit_held="100.00", at="2026-03-24T09:00"
    )
    assert_ok(move_booking(screen, first, "2026-03-17", "2026-03-19"))
    second = latest_reservation(screen)
    stale_second = stale_form(
        screen, f"{second}/checkout", deposit_held="100.00", at="2026-03-24T09:00"
    )
    assert_ok(move_booking(screen, second, "2026-03-24", "2026-03-26"))
    third = latest_reservation(screen)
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

    hire_and_return(screen, third, "2026-03-24T09:00", "2026-03-26T09:00")
    assert_charges(screen, ("rental", 5000))
    assert_due(screen, third, "50.00 EGP")
    pay_expect_due(screen, third, "50.00", "cash", "0.00 EGP")
    refund_once(screen, third, "100.00")
    assert_due(screen, third, "0.00 EGP")
    assert_payments(
        screen, ("deposit", "", 10000), ("payment", "cash", 5000), ("refund", "cash", 10000)
    )


def test_case2_kiritimati_month_boundary(tmp_path: Path) -> None:
    screen = shop_in_timezone(tmp_path, "Pacific/Kiritimati")
    base = _book(screen, "2026-03-30", "2026-04-01")
    assert quoted_of(screen) == [(5000, 10000)]
    hire_and_return(screen, base, "2026-03-31T23:30", "2026-04-01T00:30", "10.00")
    assert_charges(screen, ("rental", 5000), ("damage", 1000))
    assert_due(screen, base, "60.00 EGP")

    assert_month_boundary_statement(
        screen, ZoneInfo("Pacific/Kiritimati"), [("damage", 1000)], april_closing_cents=6000
    )

    pay_expect_due(screen, base, "60.00", "cash", "0.00 EGP")
    refund_once(screen, base, "100.00")
    assert_due(screen, base, "0.00 EGP")
