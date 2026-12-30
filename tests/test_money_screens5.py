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

from test_webui import (
    add_registry,
    assert_ok,
    assert_refused,
    form_fields,
    import_customers,
    make_screen,
    rows,
)


def test_partial_deposit_settlement_cannot_spend_custody_twice(tmp_path: Path) -> None:
    screen = make_screen(tmp_path)
    add_registry(screen)
    assert_ok(
        screen.post(
            "/asset",
            {
                "code": "SAW-1",
                "name": "Circular saw",
                "category_code": "TOOLS",
                "depot_code": "MAIN",
                "daily_rate": "40.00",
                "deposit": "60.00",
                "replacement": "300.00",
            },
        )
    )
    import_customers(
        screen,
        b"code,name,contact,credit_limit\n"
        b"CUST-1,Harbor Build Ltd,ops@harborbuild.example,500.00\n"
        b"CUST-2,Delta Fitout,crew@deltafitout.example,500.00\n",
    )
    assert_ok(
        screen.post(
            "/booking",
            {
                "customer_code": "CUST-1",
                "asset_codes": "DRILL-1",
                "starts_on": "2026-12-20",
                "ends_on": "2026-12-22",
            },
        )
    )
    assert_ok(
        screen.post(
            "/booking",
            {
                "customer_code": "CUST-2",
                "asset_codes": "SAW-1",
                "starts_on": "2026-12-20",
                "ends_on": "2026-12-21",
            },
        )
    )
    first, second = [
        row[0] for row in rows(screen.db_path, "SELECT id FROM reservations ORDER BY id")
    ]
    base1, base2 = f"/reservations/{first}", f"/reservations/{second}"
    assert_ok(
        screen.post(f"{base1}/checkout", {"deposit_held": "100.00", "at": "2026-12-20T09:00"})
    )
    assert_ok(
        screen.post(
            f"{base1}/return", {"at": "2026-12-22T09:00", "damage": "80.00", "cleaning": "0.00"}
        )
    )
    assert_ok(screen.post(f"{base2}/checkout", {"deposit_held": "60.00", "at": "2026-12-20T09:00"}))
    assert_ok(
        screen.post(
            f"{base2}/return", {"at": "2026-12-21T09:00", "damage": "0.00", "cleaning": "0.00"}
        )
    )
    assert rows(
        screen.db_path,
        "SELECT rental_id, SUM(amount_cents) FROM charges GROUP BY rental_id ORDER BY rental_id",
    ) == [(1, 13000), (2, 4000)]

    # Case 4, part one: 60.00 of the held deposit settles part of the
    # 130.00; 70.00 stays due and 40.00 of custody remains.
    assert_ok(screen.post(f"{base1}/pay", {"amount": "60.00", "method": "deposit"}))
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
    assert_ok(screen.post(f"{base1}/pay", {"amount": "40.00", "method": "deposit"}))
    home = screen.get()
    assert "balance due including tax 30.00 EGP" in home.text
    assert "applied to balance 100.00 EGP, remaining 0.00 EGP" in home.text
    assert_ok(screen.post(f"{base1}/pay", {"amount": "30.00", "method": "cash"}))
    invoice1 = screen.get(f"{base1}/invoice")
    assert "Total 130.00 EGP" in invoice1.text
    assert "Paid 130.00 EGP" in invoice1.text
    assert "Balance due 0.00 EGP" in invoice1.text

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
    assert "CUST-1" in invoice1.text
    assert "CUST-2" not in invoice1.text
    assert "Delta Fitout" not in invoice1.text
    invoice2 = screen.get(f"{base2}/invoice")
    assert "CUST-2" in invoice2.text
    assert "CUST-1" not in invoice2.text
    assert "Harbor Build Ltd" not in invoice2.text
    assert "Total 40.00 EGP" in invoice2.text
    assert "Balance due 40.00 EGP" in invoice2.text
