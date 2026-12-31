"""Money cases 4, 1 and 6 through the screen forms (dup-stop-2341).

Hand arithmetic, worked before running anything. Tax is 0%.

CUST-1 rents DRILL-1 at 25.00 a day for 2 days (50.00) and returns it
with 80.00 of damage: charges 130.00, deposit held 100.00. Settling
in parts from the held deposit: 60.00 by method "deposit" leaves
40.00 of custody and 70.00 due. A second deposit part of 70.00 asks
for 30.00 more custody than the shop holds, so it must be refused
with nothing recorded; the honest parts are 40.00 from the deposit
(due 30.00, custody 0.00) and 30.00 cash (due 0.00). After that the
applied deposit cannot be refunded as well (case 1).

CUST-2 rents SAW-1 at 40.00 for 1 day, deposit 60.00, no damage:
charges 40.00 still due. Each customer's invoice page names only
that customer and that customer's figures (case 6).
"""

from __future__ import annotations

from pathlib import Path

from money_screen_helpers import (
    add_asset,
    book_reservation,
    hire_and_return,
    invoice_text,
    money_shop,
    pay,
    two_customers,
)
from test_webui import assert_refused, form_fields, rows


def test_partial_deposit_settlement_cannot_spend_custody_twice(tmp_path: Path) -> None:
    screen = money_shop(tmp_path, two_customers())
    add_asset(screen, "SAW-1", "Circular saw", "40.00", "60.00")
    base1 = book_reservation(screen, "2026-12-20", "2026-12-22")
    base2 = book_reservation(
        screen, "2026-12-20", "2026-12-21", customer_code="CUST-2", asset_codes="SAW-1"
    )
    hire_and_return(screen, base1, "2026-12-20T09:00", "2026-12-22T09:00", "80.00")
    hire_and_return(screen, base2, "2026-12-20T09:00", "2026-12-21T09:00", "0.00", deposit="60.00")
    assert rows(
        screen.db_path,
        "SELECT rental_id, SUM(amount_cents) FROM charges GROUP BY rental_id ORDER BY rental_id",
    ) == [(1, 13000), (2, 4000)]

    # Case 4, part one: 60.00 of the held deposit settles part of the
    # 130.00; 70.00 stays due and 40.00 of custody remains.
    pay(screen, base1, "60.00", "deposit")
    home = screen.get()
    assert "balance due including tax 70.00 EGP" in home.text
    assert (
        "Deposit held 100.00 EGP, refunded 0.00 EGP, "
        "applied to balance 60.00 EGP, remaining 40.00 EGP" in home.text
    )

    # Case 4, the dishonest part: 70.00 more by method "deposit" would
    # spend 130.00 of a 100.00 deposit. Refused by name, zero rows move.
    refused = assert_refused(screen.post(f"{base1}/pay", {"amount": "70.00", "method": "deposit"}))
    assert "70.00" in refused.text
    assert "40.00" in refused.text
    assert rows(
        screen.db_path,
        "SELECT kind, method, amount_cents FROM payments "
        "WHERE rental_id = 1 AND kind = 'payment' ORDER BY id",
    ) == [("payment", "deposit", 6000)]

    # The honest remainder: last 40.00 of custody, then 30.00 cash.
    pay(screen, base1, "40.00", "deposit")
    home = screen.get()
    assert "balance due including tax 30.00 EGP" in home.text
    assert "applied to balance 100.00 EGP, remaining 0.00 EGP" in home.text
    pay(screen, base1, "30.00", "cash")
    invoice1 = invoice_text(screen, base1)
    assert "Total 130.00 EGP" in invoice1
    assert "paid 130.00 EGP in all" in invoice1
    assert "balance due now 0.00 EGP" in invoice1

    # Case 1: the applied 100.00 cannot also be refunded. The form is
    # gone from the page, and posting it anyway is refused, zero rows.
    home = screen.get()
    assert f'action="{base1}/refund-deposit"' not in home.text
    token = form_fields(home.text, "/backup")["token"]
    refused = assert_refused(
        screen.submit(
            f"{base1}/refund-deposit",
            {"token": token, "amount": "1.00", "method": "cash"},
        )
    )
    assert "0.00" in refused.text
    assert rows(
        screen.db_path,
        "SELECT kind, method, SUM(amount_cents) FROM payments "
        "WHERE rental_id = 1 AND kind = 'payment' GROUP BY kind, method ORDER BY method",
    ) == [("payment", "cash", 3000), ("payment", "deposit", 10000)]

    # Case 6: each invoice page carries only its own customer.
    assert "CUST-1" in invoice1
    assert "CUST-2" not in invoice1
    assert "Delta Fitout" not in invoice1
    invoice2 = invoice_text(screen, base2)
    assert "CUST-2" in invoice2
    assert "CUST-1" not in invoice2
    assert "Harbor Build Ltd" not in invoice2
    assert "Total 40.00 EGP" in invoice2
    assert "Balance due 40.00 EGP" in invoice2
