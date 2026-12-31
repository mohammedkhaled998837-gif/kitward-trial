"""Money cases 4, 6 and 5 through the screen forms (pass 49).

Hand arithmetic, worked before running anything.

Case 4: ODD-1 rents at 33.33 for 1 day, deposit 100.00, returned
with 11.11 damage and 5.55 cleaning. Charges are
33.33 + 11.11 + 5.55 = 49.99; tax at 14% is 6.9986, rounded once
to 7.00, so the invoice total is 56.99. Settling in parts: 20.00
cash leaves 36.99 due, then 36.99 by method "deposit" closes it,
leaving 100.00 - 36.99 = 63.01 of custody refundable exactly once.
Money in is 100.00 deposit + 20.00 cash = 120.00, money out is the
63.01 refund, and the shop keeps 56.99, the invoice total.

Case 6: booking with a case-variant customer code (cust-1) or a
case-variant asset code (drill-1) must not attach money to, or
invent, another account: both are refused and no reservation is
recorded. The same codes typed with surrounding spaces are the
stored CUST-1 / DRILL-1 booking, quoted 50.00 with 100.00 deposit
for 2 days at 25.00, and its invoice names CUST-1 only.

Case 5: a 4-day booking quoted 100.00 (4 x 25.00) shortened by the
move form to 1 day quotes 25.00 once; the old booking stays
cancelled, moving or checking out the cancelled booking is
refused, and the shortened booking settles at 25.00 paid with the
100.00 deposit refunded once.
"""

from __future__ import annotations

from pathlib import Path

from money_screen_helpers import (
    add_asset,
    assert_charges,
    assert_invoice,
    assert_payments,
    book_reservation,
    hire_and_return,
    invoice_text,
    money_shop,
    move_booking,
    pay,
    pay_and_refund,
    post_booking,
    quoted_of,
    refund,
    setup_counter_shop,
    two_customers,
)
from test_webui import assert_ok, assert_refused, form_fields, import_customers, rows

CUSTOMERS = two_customers()


def test_case4_odd_cent_tax_settles_in_parts_and_refunds_the_rest(
    tmp_path: Path,
) -> None:
    screen = setup_counter_shop(tmp_path, tax_percent="14")
    add_asset(screen, "ODD-1", "Odd-priced cutter", "33.33", "100.00")
    import_customers(screen, CUSTOMERS)
    base = book_reservation(screen, "2026-12-20", "2026-12-21", asset_codes="ODD-1")
    hire_and_return(screen, base, "2026-12-20T09:00", "2026-12-21T09:00", "11.11", cleaning="5.55")
    assert_charges(screen, ("rental", 3333), ("damage", 1111), ("cleaning", 555))
    assert_invoice(screen, base, "Tax 14%: 7.00 EGP", "Total 56.99 EGP", "Balance due 56.99 EGP")

    pay(screen, base, "20.00", "cash")
    home = screen.get()
    assert "balance due including tax 36.99 EGP" in home.text
    pay(screen, base, "36.99", "deposit")
    # The sent invoice keeps its issued figures (paid 0.00, due
    # 56.99); payments since issue are named separately.
    assert_invoice(
        screen,
        base,
        "Paid 0.00 EGP",
        "Balance due 56.99 EGP",
        "paid 56.99 EGP in all, balance due now 0.00 EGP",
    )
    home = screen.get()
    assert "applied to balance 36.99 EGP, remaining 63.01 EGP" in home.text

    refund(screen, base, "63.01")
    token = form_fields(screen.get().text, "/backup")["token"]
    assert_refused(
        screen.submit(
            f"{base}/refund-deposit", {"token": token, "amount": "0.01", "method": "cash"}
        )
    )
    assert_payments(
        screen,
        ("deposit", "", 10000),
        ("payment", "cash", 2000),
        ("payment", "deposit", 3699),
        ("refund", "cash", 6301),
    )


def test_case6_case_variant_codes_record_nothing_spaces_attach_to_stored(
    tmp_path: Path,
) -> None:
    screen = money_shop(tmp_path, CUSTOMERS)
    for customer_code, asset_codes in [("cust-1", "DRILL-1"), ("CUST-1", "drill-1")]:
        assert_refused(post_booking(screen, "2026-12-20", "2026-12-22", customer_code, asset_codes))
    assert rows(screen.db_path, "SELECT id FROM reservations") == []
    assert rows(screen.db_path, "SELECT code FROM customers ORDER BY code") == [
        ("CUST-1",),
        ("CUST-2",),
    ]

    base = book_reservation(
        screen, "2026-12-20", "2026-12-22", customer_code=" CUST-1 ", asset_codes=" DRILL-1 "
    )
    assert rows(
        screen.db_path,
        "SELECT c.code, r.quoted_cents, r.deposit_cents, r.status "
        "FROM reservations r JOIN customers c ON c.id = r.customer_id",
    ) == [("CUST-1", 5000, 10000, "confirmed")]
    hire_and_return(screen, base, "2026-12-20T09:00", "2026-12-22T09:00", "0.00")
    pay_and_refund(screen, base, due=None)
    invoice = invoice_text(screen, base)
    assert "CUST-1" in invoice
    assert "CUST-2" not in invoice
    assert "Delta Fitout" not in invoice
    assert "Total 50.00 EGP" in invoice
    # Sent invoice due 50.00; paid since issue, balance now 0.00.
    assert "Balance due 50.00 EGP" in invoice
    assert "balance due now 0.00 EGP" in invoice


def test_case5_shortened_booking_quotes_once_cancelled_stays_dead(
    tmp_path: Path,
) -> None:
    screen = money_shop(tmp_path, CUSTOMERS)
    book_reservation(screen, "2026-12-20", "2026-12-24")
    assert quoted_of(screen) == [(10000, 10000)]
    assert_ok(move_booking(screen, "/reservations/1", "2026-12-20", "2026-12-21"))
    assert rows(
        screen.db_path, "SELECT id, status, quoted_cents FROM reservations ORDER BY id"
    ) == [(1, "cancelled", 10000), (2, "confirmed", 2500)]

    token = form_fields(screen.get().text, "/backup")["token"]
    assert_refused(
        screen.submit(
            "/reservations/1/modify",
            {"token": token, "starts_on": "2026-12-25", "ends_on": "2026-12-27"},
        )
    )
    assert_refused(
        screen.submit(
            "/reservations/1/checkout",
            {"token": token, "deposit_held": "100.00", "at": "2026-12-25T09:00"},
        )
    )
    assert rows(
        screen.db_path, "SELECT id, status, quoted_cents FROM reservations ORDER BY id"
    ) == [(1, "cancelled", 10000), (2, "confirmed", 2500)]

    base = "/reservations/2"
    hire_and_return(screen, base, "2026-12-20T09:00", "2026-12-21T09:00", "0.00")
    assert_charges(screen, ("rental", 2500))
    pay_and_refund(screen, base, pay_amount="25.00", due=None)
    # Sent invoice paid 0.00/due 25.00; since issue paid in full.
    assert_invoice(
        screen,
        base,
        "Total 25.00 EGP",
        "Paid 0.00 EGP",
        "Balance due 25.00 EGP",
        "paid 25.00 EGP in all, balance due now 0.00 EGP",
    )
    assert_payments(
        screen, ("deposit", "", 10000), ("payment", "cash", 2500), ("refund", "cash", 10000)
    )
