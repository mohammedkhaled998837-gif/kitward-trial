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
from pathlib import Path
from zoneinfo import ZoneInfo

from kitward import deposit_instalments, ledger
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


def _shop(tmp_path: Path) -> Screen:
    screen = make_screen(tmp_path)
    add_registry(screen)
    import_customers(screen, GOOD_CUSTOMER)
    return screen


def _setup(screen: Screen, **values: str) -> object:
    fields = {
        "name": "Harbor Hire",
        "timezone": "Africa/Cairo",
        "currency": "EGP",
        "tax_percent": "0",
        "terms_days": "14",
    }
    fields.update(values)
    return screen.post("/setup", fields)


def _book(screen: Screen) -> int:
    assert_ok(
        screen.post(
            "/booking",
            {
                "customer_code": "CUST-1",
                "asset_codes": "DRILL-1",
                "starts_on": "2026-03-10",
                "ends_on": "2026-03-13",
            },
        )
    )
    return int(rows(screen.db_path, "SELECT MAX(id) FROM reservations")[0][0])


def test_currency_change_before_any_booking_saves(tmp_path: Path) -> None:
    screen = _shop(tmp_path)
    assert_ok(_setup(screen, currency="USD"))
    assert rows(screen.db_path, "SELECT currency FROM shop_settings") == [("USD",)]
    assert_ok(_setup(screen, name="Harbor Hire Ltd", currency="USD"))
    assert rows(screen.db_path, "SELECT name, currency FROM shop_settings") == [
        ("Harbor Hire Ltd", "USD")
    ]


def test_currency_change_after_cancelled_only_booking_saves(tmp_path: Path) -> None:
    screen = _shop(tmp_path)
    reservation_id = _book(screen)
    assert rows(screen.db_path, "SELECT quoted_cents FROM reservations") == [(7500,)]
    assert_ok(screen.post(f"/reservations/{reservation_id}/cancel", {}))
    assert_ok(_setup(screen, currency="USD"))
    assert rows(screen.db_path, "SELECT currency FROM shop_settings") == [("USD",)]


def test_currency_locked_by_plan_money_on_cancelled_booking(tmp_path: Path) -> None:
    screen = _shop(tmp_path)
    reservation_id = _book(screen)
    with Store.open(screen.db_path) as store:
        deposit_instalments.create_plan(
            store,
            "operator",
            reservation_id,
            1,
            datetime(2026, 3, 1, 9, 0, tzinfo=ZoneInfo("Africa/Cairo")),
            total_cents=8000,
        )
        deposit_instalments.record_payment(store, "operator", reservation_id, 8000, method="cash")
    assert_ok(screen.post(f"/reservations/{reservation_id}/cancel", {}))
    reply = assert_refused(_setup(screen, currency="USD"))
    assert "currency cannot change from EGP to USD" in reply.text
    assert rows(screen.db_path, "SELECT currency FROM shop_settings") == [("EGP",)]
    # Name-only correction still saves, money stays EGP.
    assert_ok(_setup(screen, name="Harbor Hire Ltd"))
    assert rows(screen.db_path, "SELECT name, currency FROM shop_settings") == [
        ("Harbor Hire Ltd", "EGP")
    ]


def test_currency_locked_by_payment_on_account_without_booking(
    tmp_path: Path,
) -> None:
    screen = _shop(tmp_path)
    with Store.open(screen.db_path) as store:
        ledger.record_payment(store, "operator", "CUST-1", 6000, method="cash")
    reply = assert_refused(_setup(screen, currency="USD"))
    assert "currency cannot change from EGP to USD" in reply.text
    assert rows(screen.db_path, "SELECT currency FROM shop_settings") == [("EGP",)]
