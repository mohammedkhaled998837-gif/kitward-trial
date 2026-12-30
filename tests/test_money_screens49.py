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

from test_webui import (
    Screen,
    add_registry,
    assert_ok,
    assert_refused,
    form_fields,
    import_customers,
    make_screen,
    rows,
)

CUSTOMERS = (
    b"code,name,contact,credit_limit\n"
    b"CUST-1,Harbor Build Ltd,ops@harborbuild.example,500.00\n"
    b"CUST-2,Delta Fitout,crew@deltafitout.example,500.00\n"
)


def test_case4_odd_cent_tax_settles_in_parts_and_refunds_the_rest(
    tmp_path: Path,
) -> None:
    screen = Screen(tmp_path / "kitward.db")
    assert_ok(
        screen.post(
            "/setup",
            {
                "name": "Harbor Hire",
                "timezone": "Africa/Cairo",
                "currency": "EGP",
                "tax_percent": "14",
                "terms_days": "14",
            },
        )
    )
    add_registry(screen)
    assert_ok(
        screen.post(
            "/asset",
            {
                "code": "ODD-1",
                "name": "Odd-priced cutter",
                "category_code": "TOOLS",
                "depot_code": "MAIN",
                "daily_rate": "33.33",
                "deposit": "100.00",
                "replacement": "300.00",
            },
        )
    )
    import_customers(screen, CUSTOMERS)
    assert_ok(
        screen.post(
            "/booking",
            {
                "customer_code": "CUST-1",
                "asset_codes": "ODD-1",
                "starts_on": "2026-12-20",
                "ends_on": "2026-12-21",
            },
        )
    )
    base = "/reservations/1"
    assert_ok(screen.post(f"{base}/checkout", {"deposit_held": "100.00", "at": "2026-12-20T09:00"}))
    assert_ok(
        screen.post(
            f"{base}/return", {"at": "2026-12-21T09:00", "damage": "11.11", "cleaning": "5.55"}
        )
    )
    assert rows(screen.db_path, "SELECT kind, amount_cents FROM charges ORDER BY id") == [
        ("rental", 3333),
        ("damage", 1111),
        ("cleaning", 555),
    ]
    invoice = screen.get(f"{base}/invoice")
    assert "Tax 14%: 7.00 EGP" in invoice.text
    assert "Total 56.99 EGP" in invoice.text
    assert "Balance due 56.99 EGP" in invoice.text

    assert_ok(screen.post(f"{base}/pay", {"amount": "20.00", "method": "cash"}))
    home = screen.get()
    assert "balance due including tax 36.99 EGP" in home.text
    assert_ok(screen.post(f"{base}/pay", {"amount": "36.99", "method": "deposit"}))
    invoice = screen.get(f"{base}/invoice")
    assert "Paid 56.99 EGP" in invoice.text
    assert "Balance due 0.00 EGP" in invoice.text
    home = screen.get()
    assert "applied to balance 36.99 EGP, remaining 63.01 EGP" in home.text

    assert_ok(screen.post(f"{base}/refund-deposit", {"amount": "63.01", "method": "cash"}))
    token = form_fields(screen.get().text, "/backup")["token"]
    assert_refused(
        screen.submit(
            f"{base}/refund-deposit", {"token": token, "amount": "0.01", "method": "cash"}
        )
    )
    assert rows(
        screen.db_path,
        "SELECT kind, method, amount_cents FROM payments ORDER BY id",
    ) == [
        ("deposit", "", 10000),
        ("payment", "cash", 2000),
        ("payment", "deposit", 3699),
        ("refund", "cash", 6301),
    ]


def test_case6_case_variant_codes_record_nothing_spaces_attach_to_stored(
    tmp_path: Path,
) -> None:
    screen = make_screen(tmp_path)
    add_registry(screen)
    import_customers(screen, CUSTOMERS)
    for customer_code, asset_codes in [("cust-1", "DRILL-1"), ("CUST-1", "drill-1")]:
        assert_refused(
            screen.post(
                "/booking",
                {
                    "customer_code": customer_code,
                    "asset_codes": asset_codes,
                    "starts_on": "2026-12-20",
                    "ends_on": "2026-12-22",
                },
            )
        )
    assert rows(screen.db_path, "SELECT id FROM reservations") == []
    assert rows(screen.db_path, "SELECT code FROM customers ORDER BY code") == [
        ("CUST-1",),
        ("CUST-2",),
    ]

    assert_ok(
        screen.post(
            "/booking",
            {
                "customer_code": " CUST-1 ",
                "asset_codes": " DRILL-1 ",
                "starts_on": "2026-12-20",
                "ends_on": "2026-12-22",
            },
        )
    )
    assert rows(
        screen.db_path,
        "SELECT c.code, r.quoted_cents, r.deposit_cents, r.status "
        "FROM reservations r JOIN customers c ON c.id = r.customer_id",
    ) == [("CUST-1", 5000, 10000, "confirmed")]
    base = "/reservations/1"
    assert_ok(screen.post(f"{base}/checkout", {"deposit_held": "100.00", "at": "2026-12-20T09:00"}))
    assert_ok(
        screen.post(
            f"{base}/return", {"at": "2026-12-22T09:00", "damage": "0.00", "cleaning": "0.00"}
        )
    )
    assert_ok(screen.post(f"{base}/pay", {"amount": "50.00", "method": "cash"}))
    assert_ok(screen.post(f"{base}/refund-deposit", {"amount": "100.00", "method": "cash"}))
    invoice = screen.get(f"{base}/invoice")
    assert "CUST-1" in invoice.text
    assert "CUST-2" not in invoice.text
    assert "Delta Fitout" not in invoice.text
    assert "Total 50.00 EGP" in invoice.text
    assert "Balance due 0.00 EGP" in invoice.text


def test_case5_shortened_booking_quotes_once_cancelled_stays_dead(
    tmp_path: Path,
) -> None:
    screen = make_screen(tmp_path)
    add_registry(screen)
    import_customers(screen, CUSTOMERS)
    assert_ok(
        screen.post(
            "/booking",
            {
                "customer_code": "CUST-1",
                "asset_codes": "DRILL-1",
                "starts_on": "2026-12-20",
                "ends_on": "2026-12-24",
            },
        )
    )
    assert rows(screen.db_path, "SELECT quoted_cents, deposit_cents FROM reservations") == [
        (10000, 10000)
    ]
    assert_ok(
        screen.post("/reservations/1/modify", {"starts_on": "2026-12-20", "ends_on": "2026-12-21"})
    )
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
    assert_ok(screen.post(f"{base}/checkout", {"deposit_held": "100.00", "at": "2026-12-20T09:00"}))
    assert_ok(
        screen.post(
            f"{base}/return", {"at": "2026-12-21T09:00", "damage": "0.00", "cleaning": "0.00"}
        )
    )
    assert rows(screen.db_path, "SELECT kind, amount_cents FROM charges") == [("rental", 2500)]
    assert_ok(screen.post(f"{base}/pay", {"amount": "25.00", "method": "cash"}))
    assert_ok(screen.post(f"{base}/refund-deposit", {"amount": "100.00", "method": "cash"}))
    invoice = screen.get(f"{base}/invoice")
    assert "Total 25.00 EGP" in invoice.text
    assert "Paid 25.00 EGP" in invoice.text
    assert "Balance due 0.00 EGP" in invoice.text
    assert rows(
        screen.db_path,
        "SELECT kind, method, amount_cents FROM payments ORDER BY id",
    ) == [("deposit", "", 10000), ("payment", "cash", 2500), ("refund", "cash", 10000)]
