"""The counter screen under the three display rules.

Shop time, not stored UTC; money always with two places (75 is
75.00); and a read error — corrupt file, missing table or column,
unreadable invoice or stored instant — is shown as an error, never
as an empty shop, a missing invoice, or a time the clerk can trust.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from kitward import webui_pages
from kitward.errors import ValidationError
from kitward.money import format_money
from kitward.webui import WebApp
from test_webui import (
    GOOD_CUSTOMER,
    HOST,
    Screen,
    add_registry,
    assert_ok,
    import_customers,
    make_screen,
    rows,
)


def _checked_out_screen(tmp_path: Path) -> tuple[Screen, int]:
    """One booking checked out at 00:30 shop time (Africa/Cairo)."""
    screen = make_screen(tmp_path)
    add_registry(screen)
    import_customers(screen, GOOD_CUSTOMER)
    bookings = b"customer_code,asset_code,starts_on,ends_on\nCUST-1,DRILL-1,01/01/2027,02/01/2027\n"
    preview = assert_ok(
        screen.preview("bookings", bookings, filename="bookings.csv", date_format="%d/%m/%Y")
    )
    applied, _fields = screen.apply("bookings", preview)
    assert_ok(applied)
    reservation_id = int(rows(screen.db_path, "SELECT id FROM reservations")[0][0])
    assert_ok(
        screen.post(
            f"/reservations/{reservation_id}/checkout",
            {"deposit_held": "100.00", "at": "2027-01-01T00:30"},
        )
    )
    return screen, reservation_id


def _corrupt(db_path: Path, sql: str) -> None:
    connection = sqlite3.connect(db_path)
    try:
        connection.execute(sql)
        connection.commit()
    finally:
        connection.close()


def test_money_75_is_shown_as_75_00(tmp_path: Path) -> None:
    assert format_money(7500) == "75.00"
    screen = make_screen(tmp_path)
    assert_ok(screen.post("/depot", {"code": "MAIN", "name": "Main depot"}))
    assert_ok(screen.post("/category", {"code": "TOOLS", "name": "Power tools"}))
    reply = assert_ok(
        screen.post(
            "/asset",
            {
                "code": "DRILL-1",
                "name": "Rotary drill",
                "category_code": "TOOLS",
                "depot_code": "MAIN",
                "daily_rate": "75",
                "deposit": "75",
                "replacement": "450",
            },
        )
    )
    assert "daily rate 75.00 EGP" in reply.text
    assert " 75 EGP" not in reply.text
    assert "7500" not in reply.text


def test_near_midnight_checkout_shows_shop_time(tmp_path: Path) -> None:
    screen, _reservation_id = _checked_out_screen(tmp_path)
    # 00:30 in Africa/Cairo is 22:30 UTC the day before; storage keeps
    # UTC, the screen shows the shop time the clerk typed, labelled.
    assert rows(screen.db_path, "SELECT checked_out_at FROM rentals") == [("2026-12-31T22:30:00Z",)]
    home = screen.get().text
    assert "out 2027-01-01 00:30 Africa/Cairo" in home
    assert "2026-12-31T22:30:00Z" not in home


def test_garbage_database_is_an_error_not_an_empty_shop(tmp_path: Path) -> None:
    db_path = tmp_path / "kitward.db"
    db_path.write_bytes(b"not a sqlite database at all" * 8)
    status, page = WebApp(str(db_path)).handle("GET", "/", {"host": HOST}, b"")
    assert status >= 400
    assert "cannot open" in page
    assert "No reservations yet" not in page
    assert "not set up yet" not in page


def test_missing_table_is_a_read_error_not_an_empty_shop(tmp_path: Path) -> None:
    screen = make_screen(tmp_path)
    _corrupt(screen.db_path, "DROP TABLE reservations")
    status, page = screen.app.handle("GET", "/", {"host": HOST}, b"")
    assert status == 500
    assert "could not be read" in page
    assert "not an empty shop" in page
    assert "No reservations yet" not in page


def test_unreadable_rental_tax_is_a_read_error(tmp_path: Path) -> None:
    screen, _reservation_id = _checked_out_screen(tmp_path)
    _corrupt(screen.db_path, "ALTER TABLE rental_tax RENAME COLUMN tax_percent TO tax_pct")
    status, page = screen.app.handle("GET", "/", {"host": HOST}, b"")
    # Not silently taxed at today's rate as if nothing were pinned.
    assert status == 500
    assert "could not be read" in page


def test_unreadable_timezone_and_instant_are_labelled(tmp_path: Path) -> None:
    screen, _reservation_id = _checked_out_screen(tmp_path)
    _corrupt(screen.db_path, "UPDATE shop_settings SET timezone = 'Not/AZone'")
    home = screen.get().text
    assert "2026-12-31T22:30:00Z (stored UTC; shop timezone not set or unreadable)" in home
    _corrupt(screen.db_path, "UPDATE shop_settings SET timezone = 'Africa/Cairo'")
    _corrupt(screen.db_path, "UPDATE rentals SET checked_out_at = 'garbage'")
    home = screen.get().text
    assert "unreadable stored time: garbage" in home
    assert "out garbage," not in home


def test_unreadable_invoice_is_shown_and_payment_withheld(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    screen, _reservation_id = _checked_out_screen(tmp_path)

    def broken_invoice(*_args: object, **_kwargs: object) -> dict[str, object]:
        raise ValidationError("charge row is unreadable", code="bad_charge")

    monkeypatch.setattr(webui_pages, "build_invoice", broken_invoice)
    home = screen.get().text
    assert "invoice for this booking could not be read" in home
    assert "charge row is unreadable" in home
    assert "Take a payment" not in home
