"""Non-author review of the currency lock (money-screens28).

Hand figures, worked before running. Drill 25.00 a day, deposit
100.00, tax 0, shop starts in EGP.

- Before any booking, EGP -> USD is a setup correction: it saves.
- A cancelled-only booking (quoted 75.00 for three days, no money
  taken) holds no document the customer can still use: USD saves.
- But a cancelled booking whose deposit plan was paid 80.00 on
  account still holds 80.00 of the customer's money in EGP.
  Relabelling it 80.00 USD converts nothing, so the change must
  refuse by name and save nothing.
- A 60.00 payment recorded on account with no booking at all is
  money held in EGP: the change must refuse.
- A name-only correction always saves at the same currency.
"""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from kitward import ledger
from kitward.store import Store
from money_screen_helpers import assert_currency_locked, deposit_plan_paid
from money_screen_helpers import book_reservation as _book
from money_screen_helpers import post_setup as _setup
from test_webui import Screen, assert_ok, rows


def test_currency_change_before_any_booking_saves(screen: Screen) -> None:
    assert_ok(_setup(screen, currency="USD"))
    assert rows(screen.db_path, "SELECT currency FROM shop_settings") == [("USD",)]
    assert_ok(_setup(screen, name="Harbor Hire Ltd", currency="USD"))
    assert rows(screen.db_path, "SELECT name, currency FROM shop_settings") == [
        ("Harbor Hire Ltd", "USD")
    ]


def test_currency_change_after_cancelled_only_booking_saves(screen: Screen) -> None:
    base = _book(screen, "2026-03-10", "2026-03-13")
    assert rows(screen.db_path, "SELECT quoted_cents FROM reservations") == [(7500,)]
    assert_ok(screen.post(f"{base}/cancel", {}))
    assert_ok(_setup(screen, currency="USD"))
    assert rows(screen.db_path, "SELECT currency FROM shop_settings") == [("USD",)]


def test_currency_locked_by_plan_money_on_cancelled_booking(screen: Screen) -> None:
    reservation_id = int(_book(screen, "2026-03-10", "2026-03-13").rsplit("/", 1)[1])
    deposit_plan_paid(
        screen,
        reservation_id,
        datetime(2026, 3, 1, 9, 0, tzinfo=ZoneInfo("Africa/Cairo")),
        8000,
        8000,
    )
    assert_ok(screen.post(f"/reservations/{reservation_id}/cancel", {}))
    # Name-only correction still saves, money stays EGP.
    assert_currency_locked(screen, rename_saves=True)


def test_currency_locked_by_payment_on_account_without_booking(screen: Screen) -> None:
    with Store.open(screen.db_path) as store:
        ledger.record_payment(store, "operator", "CUST-1", 6000, method="cash")
    assert_currency_locked(screen)
