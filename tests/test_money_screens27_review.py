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
from zoneinfo import ZoneInfo

from money_screen_helpers import assert_timezone_locked, deposit_plan_paid, post_setup, settings_of
from money_screen_helpers import book_reservation as _book
from test_webui import Screen, assert_ok, rows


def _book_may(screen: Screen) -> None:
    _book(screen, "2026-05-10", "2026-05-12")
    assert rows(screen.db_path, "SELECT status, quoted_cents, deposit_cents FROM reservations") == [
        ("confirmed", 5000, 10000)
    ]


def test_timezone_correctable_before_any_booking(screen: Screen) -> None:
    assert_ok(
        post_setup(screen, name="Harbor Hire London", timezone="Europe/London", currency="USD")
    )
    assert settings_of(screen) == [("Harbor Hire London", "Europe/London", "USD", 0, 14)]
    assert_ok(post_setup(screen))
    assert settings_of(screen) == [("Harbor Hire", "Africa/Cairo", "EGP", 0, 14)]


def test_cancelled_booking_without_money_does_not_lock_timezone(screen: Screen) -> None:
    _book_may(screen)
    assert_ok(screen.post("/reservations/1/cancel", {}))
    assert rows(screen.db_path, "SELECT status FROM reservations") == [("cancelled",)]
    assert rows(screen.db_path, "SELECT COUNT(*) FROM payments") == [(0,)]

    assert_ok(post_setup(screen, timezone="UTC"))
    assert settings_of(screen) == [("Harbor Hire", "UTC", "EGP", 0, 14)]


def test_cancelled_booking_with_on_account_money_stays_locked(screen: Screen) -> None:
    _book_may(screen)
    deposit_plan_paid(
        screen, 1, datetime(2026, 5, 1, 9, 0, tzinfo=ZoneInfo("Africa/Cairo")), 8000, 3500
    )
    assert_ok(screen.post("/reservations/1/cancel", {}))
    assert rows(screen.db_path, "SELECT amount_cents FROM deposit_instalment_payments") == [(3500,)]

    assert_timezone_locked(screen)


def test_combined_setup_change_refuses_as_a_whole(screen: Screen) -> None:
    _book_may(screen)

    assert_timezone_locked(screen, name="Renamed Hire", currency="USD")
