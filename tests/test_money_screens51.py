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

from pathlib import Path
from zoneinfo import ZoneInfo

from money_screen_helpers import (
    assert_charges,
    assert_due,
    assert_month_boundary_statement,
    assert_payments,
    assert_settled_payments,
    booked_shop,
    checkout,
    closing_of,
    hire_and_return,
    pay_and_refund,
    pay_expect_due,
    post_booking,
    quoted_of,
    return_asset,
    returned_shop,
    shop_in_timezone,
    stale_form,
)
from money_screen_helpers import book_reservation as _book
from test_webui import assert_ok, assert_refused, rows


def test_case4_forged_applied_marker_note_refuses(tmp_path: Path) -> None:
    screen, base = returned_shop(tmp_path, "2026-03-10", "2026-03-12")
    assert_due(screen, base, "50.00 EGP")

    fields = stale_form(
        screen, f"{base}/pay", amount="50.00", method="deposit", note="deposit applied to balance"
    )
    reply = assert_refused(screen.submit(f"{base}/pay", fields))
    assert "deposit applied to balance" in reply.text
    # Nothing recorded: only the checkout deposit row stands.
    assert_payments(screen, ("deposit", "", 10000))
    assert_due(screen, base, "50.00 EGP")

    pay_expect_due(screen, base, "50.00", "deposit", "0.00 EGP")
    assert closing_of(screen) == (0, 5000)

    refund_fields = stale_form(screen, f"{base}/refund-deposit", amount="50.00", method="cash")
    assert_ok(screen.submit(f"{base}/refund-deposit", refund_fields))
    assert_refused(screen.submit(f"{base}/refund-deposit", refund_fields))
    assert_settled_payments(
        screen, ("deposit", "", 10000), ("payment", "deposit", 5000), ("refund", "cash", 5000)
    )


def test_case2_new_york_spring_forward_month(tmp_path: Path) -> None:
    screen = shop_in_timezone(tmp_path, "America/New_York", currency="USD")
    base = _book(screen, "2026-03-07", "2026-03-09")
    assert quoted_of(screen) == [(5000, 10000)]
    hire_and_return(screen, base, "2026-03-07T09:00", "2026-03-09T09:00")
    assert_charges(screen, ("rental", 5000))
    assert_due(screen, base, "50.00 USD")

    assert_month_boundary_statement(screen, ZoneInfo("America/New_York"), [])

    pay_and_refund(screen, base, due="0.00 USD")


def test_case10_blocked_while_overdue_still_settles(tmp_path: Path) -> None:
    screen, base = booked_shop(tmp_path, "2026-03-10", "2026-03-12")
    checkout(screen, base, "2026-03-10T09:00")
    assert_ok(screen.post("/customers/CUST-1/block", {}))

    home = screen.get().text
    assert "Rental 1: out" in home
    assert f'action="{base}/return"' in home
    assert_refused(post_booking(screen, "2026-03-20", "2026-03-22"))
    assert rows(screen.db_path, "SELECT COUNT(*) FROM reservations") == [(1,)]

    return_asset(screen, base, "2026-03-13T09:00")
    assert_charges(screen, ("rental", 5000), ("late", 2500))
    assert_due(screen, base, "75.00 EGP")
    pay_and_refund(screen, base, pay_amount="75.00")
    assert closing_of(screen) == (0, 0)
