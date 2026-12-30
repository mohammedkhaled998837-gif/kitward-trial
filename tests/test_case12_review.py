"""Case 12 review, independent hand figures (shop Africa/Cairo, EGP).

Shorten: 10 days at 100.00 = 1,000.00, deposit 80.00; catalogue
becomes 130.00, move to 9 days -> 900.00, deposit 80.00.
Lengthen: same booking moved to 12 days -> 1,200.00, deposit 80.00.
Tax: 1,000.00 at 10% = 1,100.00; tax becomes 20%, name corrected,
invoice stays 1,100.00 (difference 0.00).
Discount/waiver: 10 x 100.00 less 20% = 800.00, waiver 5% = 40.00
capped at 300.00 deposit; shorten to 9 after 130.00: 720.00,
waiver 36.00, cap 300.00.
Extension/late: 3 x 100.00 = 300.00; rate becomes 130.00 while
out; extend 1 day +100.00, return 1 late day +100.00 = 500.00.
Deposit plan: deposit 100.00, plan 100.00, 80.00 paid on account;
move the booking shorter; the 80.00 must follow, so checkout asks
20.00 more, never the whole 100.00 again (customer pays 100.00
total, not 180.00).
"""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from kitward import bookings, deposit_instalments, extensions, price_history, pricing
from kitward.store import Store
from test_case12_old_terms import _asset, _book, _invoice, _shop
from test_webui import assert_ok, form_fields, rows

CAIRO = ZoneInfo("Africa/Cairo")


def test_review_shorten_and_lengthen_keep_booked_rate(tmp_path: Path) -> None:
    screen = _shop(tmp_path, "0")
    _asset(screen, "MIX-1", "100.00", "80.00")
    base = _book(screen, "MIX-1", "2026-04-01", "2026-04-11")
    store = Store.open(screen.db_path)
    try:
        price_history.record_rate_change(store, "clerk", "MIX-1", 13000, "new list")
    finally:
        store.close()
    reply = assert_ok(
        screen.post(f"{base}/modify", {"starts_on": "2026-04-01", "ends_on": "2026-04-10"})
    )
    assert "900.00" in reply.text
    assert rows(
        screen.db_path,
        "SELECT quoted_cents, deposit_cents FROM reservations WHERE status = 'confirmed'",
    ) == [(90000, 8000)]
    new_id = int(rows(screen.db_path, "SELECT MAX(id) FROM reservations")[0][0])
    reply = assert_ok(
        screen.post(
            f"/reservations/{new_id}/modify",
            {"starts_on": "2026-04-01", "ends_on": "2026-04-13"},
        )
    )
    assert "1,200.00" in reply.text or "1200.00" in reply.text
    assert rows(
        screen.db_path,
        "SELECT quoted_cents, deposit_cents FROM reservations WHERE status = 'confirmed'",
    ) == [(120000, 8000)]


def test_review_tax_change_and_word_correction(tmp_path: Path) -> None:
    screen = _shop(tmp_path, "10")
    _asset(screen, "DRILL-9", "100.00", "200.00")
    base = _book(screen, "DRILL-9", "2026-05-01", "2026-05-11")
    assert_ok(screen.post(f"{base}/checkout", {"deposit_held": "200.00", "at": "2026-05-01T09:00"}))
    assert_ok(screen.post(f"{base}/return", {"at": "2026-05-11T09:00"}))
    assert "Tax 10%: 100.00 EGP" in _invoice(screen, base)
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


def test_review_discount_and_waiver_survive_shortening(tmp_path: Path) -> None:
    screen = _shop(tmp_path, "0")
    _asset(screen, "GEN-9", "100.00", "300.00")
    store = Store.open(screen.db_path)
    try:
        created = bookings.create_reservation(
            store,
            "clerk",
            "CUST-1",
            datetime(2026, 6, 1, tzinfo=CAIRO),
            datetime(2026, 6, 11, tzinfo=CAIRO),
            asset_codes=["GEN-9"],
            pricing_rule=pricing.PricingRule(customer_discount_percent=20),
            damage_waiver_percent=5,
        )
        assert created["quoted_cents"] == 80000
        assert created["damage_waiver_cents"] == 4000
        bookings.confirm_reservation(store, "clerk", int(created["id"]))
        price_history.record_rate_change(store, "clerk", "GEN-9", 13000, "new list")
        moved = bookings.move_reservation(
            store,
            "clerk",
            int(created["id"]),
            datetime(2026, 6, 1, tzinfo=CAIRO),
            datetime(2026, 6, 10, tzinfo=CAIRO),
            quoted_days=9,
        )
    finally:
        store.close()
    assert moved["quoted_cents"] == 72000
    assert moved["damage_waiver_cents"] == 3600
    assert moved["damage_waiver_cap_cents"] == 30000


def test_review_extension_and_late_keep_booked_rate(tmp_path: Path) -> None:
    screen = _shop(tmp_path, "0")
    _asset(screen, "PUMP-1", "100.00", "100.00")
    base = _book(screen, "PUMP-1", "2026-07-01", "2026-07-04")
    assert_ok(screen.post(f"{base}/checkout", {"deposit_held": "100.00", "at": "2026-07-01T09:00"}))
    rental_id = int(rows(screen.db_path, "SELECT MAX(id) FROM rentals")[0][0])
    store = Store.open(screen.db_path)
    try:
        price_history.record_rate_change(store, "clerk", "PUMP-1", 13000, "new list")
        extended = extensions.extend_rental(
            store, "clerk", rental_id, datetime(2026, 7, 5, 9, 0, tzinfo=CAIRO)
        )
    finally:
        store.close()
    assert extended["extension"]["charge_cents"] == 10000
    assert_ok(screen.post(f"{base}/return", {"at": "2026-07-06T09:00"}))
    assert rows(screen.db_path, "SELECT kind, amount_cents FROM charges ORDER BY id") == [
        ("rental", 30000),
        ("rental", 10000),
        ("late", 10000),
    ]
    assert "Balance due 500.00 EGP" in _invoice(screen, base)


def test_review_deposit_plan_money_follows_the_move(tmp_path: Path) -> None:
    screen = _shop(tmp_path, "0")
    _asset(screen, "SAW-9", "100.00", "100.00")
    base = _book(screen, "SAW-9", "2026-08-01", "2026-08-11")
    reservation_id = int(base.rsplit("/", 1)[1])
    store = Store.open(screen.db_path)
    try:
        deposit_instalments.create_plan(
            store, "clerk", reservation_id, 2, datetime(2026, 7, 1, tzinfo=CAIRO)
        )
        deposit_instalments.record_payment(
            store,
            "clerk",
            reservation_id,
            8000,
            method="cash",
            paid_at=datetime(2026, 7, 1, 10, 0, tzinfo=CAIRO),
        )
        price_history.record_rate_change(store, "clerk", "SAW-9", 13000, "new list")
        moved = bookings.move_reservation(
            store,
            "clerk",
            reservation_id,
            datetime(2026, 8, 1, tzinfo=CAIRO),
            datetime(2026, 8, 10, tzinfo=CAIRO),
            quoted_days=9,
        )
        assert moved["quoted_cents"] == 90000
        position = deposit_instalments.checkout_position(store, int(moved["id"]))
    finally:
        store.close()
    assert position == (10000, 8000)
