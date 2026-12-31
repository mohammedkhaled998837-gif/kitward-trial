"""A sent invoice keeps its terms, shop name and timezone (point 8).

Hand dates: the booking runs 27-29 Dec 2026 under 14-day terms, so
the invoice page shows "(14 days)" and one due instant. The shop
then moves to 30-day terms and a new name: the same invoice must
still show 14 days, the same due instant, and the old shop name.
"""

from __future__ import annotations

import re
from pathlib import Path

from test_webui import (
    GOOD_CUSTOMER,
    Screen,
    add_registry,
    assert_ok,
    import_customers,
    post_setup,
    rows,
)


def test_sent_invoice_keeps_terms_and_identity(tmp_path: Path) -> None:
    screen = Screen(tmp_path / "kitward.db")
    assert_ok(post_setup(screen, terms_days="14"))
    add_registry(screen)
    import_customers(screen, GOOD_CUSTOMER)
    bookings = b"customer_code,asset_code,starts_on,ends_on\nCUST-1,DRILL-1,27/12/2026,29/12/2026\n"
    preview = assert_ok(
        screen.preview("bookings", bookings, filename="bookings.csv", date_format="%d/%m/%Y")
    )
    applied, _fields = screen.apply("bookings", preview)
    assert_ok(applied)
    reservation_id = rows(screen.db_path, "SELECT id FROM reservations")[0][0]
    base = f"/reservations/{reservation_id}"
    assert_ok(screen.post(f"{base}/checkout", {"deposit_held": "100.00", "at": "2026-12-27T09:00"}))
    assert_ok(
        screen.post(
            f"{base}/return", {"at": "2026-12-29T09:00", "damage": "0.00", "cleaning": "0.00"}
        )
    )
    before = assert_ok(screen.get(f"{base}/invoice")).text
    assert "<h1>Harbor Hire</h1>" in before
    assert "(14 days)" in before
    due_before = re.search(r"Due: ([^<]+) \(14 days\)", before)
    assert due_before is not None, before

    # The shop changes its terms 14 -> 30 and renames itself.
    assert_ok(
        screen.post(
            "/setup",
            {
                "name": "New Name Hire",
                "timezone": "Africa/Cairo",
                "currency": "EGP",
                "tax_percent": "0",
                "terms_days": "30",
            },
        )
    )
    after = assert_ok(screen.get(f"{base}/invoice")).text
    assert "<h1>Harbor Hire</h1>" in after
    assert "(14 days)" in after
    assert f"Due: {due_before.group(1)} (14 days)" in after
    home = screen.get().text
    assert "Payment terms: 14 days" in home
