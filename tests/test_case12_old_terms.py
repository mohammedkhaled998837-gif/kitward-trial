"""Case 12: a correction today is priced on the old document's terms.

Hand figures, worked before running. Shop Africa/Cairo, EGP.

12a (tax percent): drill 100.00 a day, deposit 200.00, booked
2026-03-10 to 03-20 = 10 days, quoted 1,000.00. Tax 10% at issue:
invoice 1,000.00 + 100.00 tax = 1,100.00 due. The shop tax then
becomes 20% and only a word is corrected (the customer name).
Expected: the invoice still reads tax 100.00, total 1,100.00,
difference 0.00; paying 1,100.00 closes it.

12b (daily rate): saw 100.00 a day, deposit 50.00, booked 10 days
2026-03-10 to 03-20, quoted 1,000.00. The catalogue rate then
becomes 130.00 and the booking is corrected to 9 days
(03-10 to 03-19) on the screen. Expected: 9 x 100.00 = 900.00
quoted, deposit still 50.00 -- not 9 x 130.00 = 1,170.00.

12c (extension and late fee after a rate change): generator
100.00 a day, deposit 100.00, booked 2 days = 200.00, tax 0.
Catalogue rate becomes 130.00 while it is out. Extending one day
charges the stored 100.00, and returning one late day past the
grace charges the stored 100.00: charges 200.00 + 100.00 +
100.00 = 400.00, never 460.00. Currency is locked once quoted
(case 28), and there is no commission, withholding, interest or
exchange rate in the program to reprice.
"""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from kitward import bookings, extensions, price_history, pricing
from kitward.store import Store
from test_webui import (
    Screen,
    assert_ok,
    form_fields,
    import_customers,
    make_screen,
    rows,
)

CAIRO = ZoneInfo("Africa/Cairo")


def _shop(tmp_path: Path, tax_percent: str) -> Screen:
    screen = make_screen(tmp_path, setup=False)
    assert_ok(
        screen.post(
            "/setup",
            {
                "name": "Harbor Hire",
                "timezone": "Africa/Cairo",
                "currency": "EGP",
                "tax_percent": tax_percent,
                "terms_days": "14",
            },
        )
    )
    assert_ok(screen.post("/depot", {"code": "MAIN", "name": "Main depot"}))
    assert_ok(screen.post("/category", {"code": "TOOLS", "name": "Power tools"}))
    import_customers(
        screen,
        b"code,name,contact,credit_limit\n"
        b"CUST-1,Harbor Build Ltd,ops@harborbuild.example,5000.00\n",
    )
    return screen


def _asset(screen: Screen, code: str, rate: str, deposit: str) -> None:
    assert_ok(
        screen.post(
            "/asset",
            {
                "code": code,
                "name": code.title(),
                "category_code": "TOOLS",
                "depot_code": "MAIN",
                "daily_rate": rate,
                "deposit": deposit,
                "replacement": "900.00",
            },
        )
    )


def _book(screen: Screen, asset: str, starts_on: str, ends_on: str) -> str:
    assert_ok(
        screen.post(
            "/booking",
            {
                "customer_code": "CUST-1",
                "asset_codes": asset,
                "starts_on": starts_on,
                "ends_on": ends_on,
            },
        )
    )
    reservation_id = int(rows(screen.db_path, "SELECT MAX(id) FROM reservations")[0][0])
    return f"/reservations/{reservation_id}"


def _invoice(screen: Screen, base: str) -> str:
    return screen.get(f"{base}/invoice").text


def test_case12a_tax_change_and_word_correction_keep_invoice(tmp_path: Path) -> None:
    screen = _shop(tmp_path, "10")
    _asset(screen, "DRILL-1", "100.00", "200.00")
    base = _book(screen, "DRILL-1", "2026-03-10", "2026-03-20")
    assert rows(screen.db_path, "SELECT quoted_cents, deposit_cents FROM reservations") == [
        (100000, 20000)
    ]
    assert_ok(screen.post(f"{base}/checkout", {"deposit_held": "200.00", "at": "2026-03-10T09:00"}))
    assert_ok(screen.post(f"{base}/return", {"at": "2026-03-20T09:00"}))
    before = _invoice(screen, base)
    assert "Tax 10%: 100.00 EGP" in before
    assert re.search(r"Balance due 1,?100\.00 EGP", before)

    # Tax becomes 20%; only a word in the customer name is corrected.
    assert_ok(
        screen.post(
            "/setup",
            {
                "name": "Harbor Hire",
                "timezone": "Africa/Cairo",
                "currency": "EGP",
                "tax_percent": "20",
                "terms_days": "14",
            },
        )
    )
    fields = form_fields(screen.get().text, "/customers/CUST-1/edit")
    fields["name"] = "Harbor Build Limited"
    assert_ok(screen.post("/customers/CUST-1/edit", fields))

    after = _invoice(screen, base)
    assert "Tax 10%: 100.00 EGP" in after
    assert re.search(r"Balance due 1,?100\.00 EGP", after)
    assert_ok(screen.post(f"{base}/pay", {"amount": "1100.00", "method": "cash"}))
    assert "Balance due 0.00 EGP" in _invoice(screen, base)
    assert_ok(screen.post(f"{base}/refund-deposit", {"amount": "200.00", "method": "cash"}))


def test_case12b_shortening_booking_keeps_booked_rate(tmp_path: Path) -> None:
    screen = _shop(tmp_path, "0")
    _asset(screen, "SAW-1", "100.00", "50.00")
    base = _book(screen, "SAW-1", "2026-03-10", "2026-03-20")
    assert rows(screen.db_path, "SELECT quoted_cents, deposit_cents FROM reservations") == [
        (100000, 5000)
    ]

    store = Store.open(screen.db_path)
    try:
        price_history.record_rate_change(store, "clerk", "SAW-1", 13000, "new price list")
    finally:
        store.close()

    reply = assert_ok(
        screen.post(f"{base}/modify", {"starts_on": "2026-03-10", "ends_on": "2026-03-19"})
    )
    assert "900.00" in reply.text
    assert rows(
        screen.db_path,
        "SELECT quoted_cents, deposit_cents FROM reservations WHERE status = 'confirmed'",
    ) == [(90000, 5000)]
    assert rows(
        screen.db_path,
        "SELECT daily_rate_cents, deposit_cents FROM reservation_lines "
        "WHERE reservation_id = (SELECT MAX(id) FROM reservations)",
    ) == [(10000, 5000)]


def test_case12c_extension_and_late_fee_keep_booked_rate(tmp_path: Path) -> None:
    screen = _shop(tmp_path, "0")
    _asset(screen, "GEN-1", "100.00", "100.00")
    base = _book(screen, "GEN-1", "2026-03-10", "2026-03-12")
    assert_ok(screen.post(f"{base}/checkout", {"deposit_held": "100.00", "at": "2026-03-10T09:00"}))
    rental_id = int(rows(screen.db_path, "SELECT MAX(id) FROM rentals")[0][0])

    store = Store.open(screen.db_path)
    try:
        price_history.record_rate_change(store, "clerk", "GEN-1", 13000, "new price list")
        extended = extensions.extend_rental(
            store, "clerk", rental_id, datetime(2026, 3, 13, 9, 0, tzinfo=CAIRO)
        )
    finally:
        store.close()
    assert extended["extension"]["charge_cents"] == 10000

    # Due 2026-03-13 09:00 Cairo after extension; return a day late.
    assert_ok(screen.post(f"{base}/return", {"at": "2026-03-14T09:00"}))
    charges = rows(
        screen.db_path,
        "SELECT kind, amount_cents FROM charges ORDER BY id",
    )
    assert charges == [("rental", 20000), ("rental", 10000), ("late", 10000)]
    assert "Balance due 400.00 EGP" in _invoice(screen, base)


def test_case12c_discount_and_waiver_survive_the_move(tmp_path: Path) -> None:
    # 100.00 a day for 10 days = 1,000.00, customer discount 10%
    # quotes 900.00, damage waiver 10% adds a 90.00 fee capped at
    # the 500.00 deposit. After the catalogue rate becomes 130.00,
    # shortening to 9 days on the booked terms: base 900.00 less
    # 10% = 810.00 quoted, waiver fee 81.00, cap still 500.00.
    screen = _shop(tmp_path, "0")
    _asset(screen, "GEN-1", "100.00", "500.00")
    store = Store.open(screen.db_path)
    try:
        created = bookings.create_reservation(
            store,
            "clerk",
            "CUST-1",
            datetime(2026, 3, 10, tzinfo=CAIRO),
            datetime(2026, 3, 20, tzinfo=CAIRO),
            asset_codes=["GEN-1"],
            pricing_rule=pricing.PricingRule(customer_discount_percent=10),
            damage_waiver_percent=10,
        )
        assert created["quoted_cents"] == 90000
        assert created["damage_waiver_cents"] == 9000
        bookings.confirm_reservation(store, "clerk", int(created["id"]))
        price_history.record_rate_change(store, "clerk", "GEN-1", 13000, "new price list")
        moved = bookings.move_reservation(
            store,
            "clerk",
            int(created["id"]),
            datetime(2026, 3, 10, tzinfo=CAIRO),
            datetime(2026, 3, 20, tzinfo=CAIRO),
            quoted_days=9,
        )
    finally:
        store.close()
    assert moved["quoted_cents"] == 81000
    assert moved["deposit_cents"] == 50000
    assert moved["damage_waiver_percent"] == 10
    assert moved["damage_waiver_cents"] == 8100
    assert moved["damage_waiver_cap_cents"] == 50000
