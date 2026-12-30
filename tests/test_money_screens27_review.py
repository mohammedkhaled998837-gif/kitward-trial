"""Non-author review of the timezone lock, independent figures first.

DRILL-1 hires at 25.00 a day with a 100.00 deposit, tax 0%, shop
timezone Africa/Cairo, currency EGP.

Before any booking, correcting timezone, currency and shop name in
one setup form saves all three, and correcting them back saves too:
nothing has been recorded in the old settings yet.

A booking 2026-05-10 to 2026-05-12 is two charged days quoted
50.00. Cancelled with no money taken, it holds no live days and no
recorded money, so correcting the timezone afterwards must still
save. The same booking with a negotiated 80.00 deposit plan and
35.00 paid on account, then cancelled, still holds the customer's
35.00 recorded in Cairo shop time: the timezone change must refuse
and the 35.00 stays held.

With a live booking, one setup form changing name, currency and
timezone together refuses as a whole: the stored row stays
Harbor Hire / Africa/Cairo / EGP / 0% / 14 days, so no part of a
refused form is saved.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from kitward import deposit_instalments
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

SETTINGS = "SELECT name, timezone, currency, tax_percent, terms_days FROM shop_settings"


def _shop(tmp_path: Path) -> Screen:
    screen = make_screen(tmp_path)
    add_registry(screen)
    import_customers(screen, GOOD_CUSTOMER)
    return screen


def _book_may(screen: Screen) -> None:
    assert_ok(
        screen.post(
            "/booking",
            {
                "customer_code": "CUST-1",
                "asset_codes": "DRILL-1",
                "starts_on": "2026-05-10",
                "ends_on": "2026-05-12",
            },
        )
    )
    assert rows(screen.db_path, "SELECT status, quoted_cents, deposit_cents FROM reservations") == [
        ("confirmed", 5000, 10000)
    ]


def test_timezone_correctable_before_any_booking(tmp_path: Path) -> None:
    screen = _shop(tmp_path)
    assert_ok(
        screen.post(
            "/setup",
            {"name": "Harbor Hire London", "timezone": "Europe/London", "currency": "USD"},
        )
    )
    assert rows(screen.db_path, SETTINGS) == [("Harbor Hire London", "Europe/London", "USD", 0, 14)]
    assert_ok(
        screen.post(
            "/setup",
            {"name": "Harbor Hire", "timezone": "Africa/Cairo", "currency": "EGP"},
        )
    )
    assert rows(screen.db_path, SETTINGS) == [("Harbor Hire", "Africa/Cairo", "EGP", 0, 14)]


def test_cancelled_booking_without_money_does_not_lock_timezone(tmp_path: Path) -> None:
    screen = _shop(tmp_path)
    _book_may(screen)
    assert_ok(screen.post("/reservations/1/cancel", {}))
    assert rows(screen.db_path, "SELECT status FROM reservations") == [("cancelled",)]
    assert rows(screen.db_path, "SELECT COUNT(*) FROM payments") == [(0,)]

    assert_ok(screen.post("/setup", {"timezone": "UTC"}))
    assert rows(screen.db_path, SETTINGS) == [("Harbor Hire", "UTC", "EGP", 0, 14)]


def test_cancelled_booking_with_on_account_money_stays_locked(tmp_path: Path) -> None:
    screen = _shop(tmp_path)
    _book_may(screen)
    with Store.open(screen.db_path) as store:
        deposit_instalments.create_plan(
            store,
            "operator",
            1,
            1,
            datetime(2026, 5, 1, 9, 0, tzinfo=ZoneInfo("Africa/Cairo")),
            total_cents=8000,
        )
        deposit_instalments.record_payment(store, "operator", 1, 3500, method="cash")
    assert_ok(screen.post("/reservations/1/cancel", {}))
    assert rows(screen.db_path, "SELECT amount_cents FROM deposit_instalment_payments") == [(3500,)]

    refused = assert_refused(screen.post("/setup", {"timezone": "UTC"}))
    assert "timezone" in refused.text.lower()
    assert rows(screen.db_path, SETTINGS) == [("Harbor Hire", "Africa/Cairo", "EGP", 0, 14)]


def test_combined_setup_change_refuses_as_a_whole(tmp_path: Path) -> None:
    screen = _shop(tmp_path)
    _book_may(screen)

    refused = assert_refused(
        screen.post(
            "/setup",
            {"name": "Renamed Hire", "timezone": "UTC", "currency": "USD"},
        )
    )
    assert "timezone" in refused.text.lower()
    assert rows(screen.db_path, SETTINGS) == [("Harbor Hire", "Africa/Cairo", "EGP", 0, 14)]
