"""Creating a booking from the counter screen form.

The form is read off the rendered page and posted back like a browser
does, through the helpers in ``test_webui``. The quote and deposit are
the reservation service's own numbers; a clash, a blocked customer or
a window the wrong way round is refused with its reason, keeps the
typed values, and leaves no booking behind.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from urllib.parse import urlencode

from test_webui import (
    GOOD_CUSTOMER,
    Screen,
    add_registry,
    assert_ok,
    assert_refused,
    count,
    form_fields,
    import_customers,
    make_screen,
    rows,
)


def _screen_with_customer(tmp_path: Path) -> Screen:
    screen = make_screen(tmp_path)
    add_registry(screen)  # DRILL-1 at 25.00 a day, 100.00 deposit
    import_customers(screen, GOOD_CUSTOMER)
    return screen


def test_booking_form_creates_and_confirms(tmp_path: Path) -> None:
    screen = _screen_with_customer(tmp_path)
    home = screen.get()
    fields = form_fields(home.text, "/booking")
    assert fields["customer_code"] == "CUST-1"
    assert "25.00 EGP a day, deposit 100.00 EGP" in home.text
    assert "shop time, Africa/Cairo" in home.text

    reply = assert_ok(
        screen.post(
            "/booking",
            {
                "customer_code": "CUST-1",
                "asset_codes": "DRILL-1",
                "starts_on": "2027-02-01",
                "ends_on": "2027-02-04",
                "note": "site gate 2",
            },
        )
    )
    # Three charged days at 25.00; the return day itself is not charged.
    assert "quoted 75.00 EGP, deposit 100.00 EGP" in reply.text
    assert "2027-02-01 to 2027-02-04 shop time, Africa/Cairo" in reply.text
    assert rows(
        screen.db_path,
        "SELECT status, quoted_cents, deposit_cents, starts_at, note FROM reservations",
    ) == [("confirmed", 7500, 10000, "2027-01-31T22:00:00Z", "site gate 2")]


def test_booking_list_end_day_matches_success_message(tmp_path: Path) -> None:
    screen = _screen_with_customer(tmp_path)
    reply = assert_ok(
        screen.post(
            "/booking",
            {
                "customer_code": "CUST-1",
                "asset_codes": "DRILL-1",
                "starts_on": "2027-03-01",
                "ends_on": "2027-03-03",
            },
        )
    )
    # Two charged days; the stored window ends at shop midnight after
    # the return day, but neither the success message nor the
    # reservations list may name that extra day to the customer.
    assert "2 charged day(s), quoted 50.00 EGP" in reply.text
    assert reply.text.count("2027-03-01 to 2027-03-03 shop time, Africa/Cairo") == 2
    assert "2027-03-04" not in reply.text
    assert rows(screen.db_path, "SELECT starts_at, ends_at FROM reservations") == [
        ("2027-02-28T22:00:00Z", "2027-03-03T22:00:00Z")
    ]


def test_booking_form_ticks_several_assets(tmp_path: Path) -> None:
    screen = _screen_with_customer(tmp_path)
    assert_ok(
        screen.post(
            "/asset",
            {
                "code": "SAW-1",
                "name": "Cut-off saw",
                "category_code": "TOOLS",
                "depot_code": "MAIN",
                "daily_rate": "50",
                "deposit": "200",
                "replacement": "900",
            },
        )
    )
    # A browser sends one asset_codes field per ticked box.
    fields = form_fields(screen.get().text, "/booking")
    pairs = [
        ("token", fields["token"]),
        ("customer_code", "CUST-1"),
        ("asset_codes", "DRILL-1"),
        ("asset_codes", "SAW-1"),
        ("starts_on", "2027-02-01"),
        ("ends_on", "2027-02-02"),
    ]
    reply = screen.request(
        "POST",
        "/booking",
        urlencode(pairs).encode(),
        {"content-type": "application/x-www-form-urlencoded", "origin": "http://127.0.0.1:8767"},
    )
    assert_ok(reply)
    assert "quoted 75.00 EGP, deposit 300.00 EGP" in reply.text
    assert count(screen.db_path, "reservation_lines") == 2


def test_booking_clash_is_refused_with_reason_and_values_kept(tmp_path: Path) -> None:
    screen = _screen_with_customer(tmp_path)
    assert_ok(
        screen.post(
            "/booking",
            {
                "asset_codes": "DRILL-1",
                "starts_on": "2027-02-01",
                "ends_on": "2027-02-04",
            },
        )
    )
    reply = assert_refused(
        screen.post(
            "/booking",
            {
                "asset_codes": "DRILL-1",
                "starts_on": "2027-02-03",
                "ends_on": "2027-02-05",
                "note": "second crew",
            },
        )
    )
    assert reply.status == 409, reply
    assert "DRILL-1" in reply.text
    assert count(screen.db_path, "reservations") == 1
    # What was typed is still on the form, box ticked, to correct.
    assert 'value="2027-02-03"' in reply.text
    assert 'value="second crew"' in reply.text
    assert 'value="DRILL-1" checked' in reply.text


def test_booking_without_asset_or_with_backwards_days(tmp_path: Path) -> None:
    screen = _screen_with_customer(tmp_path)
    reply = assert_refused(
        screen.post(
            "/booking",
            {
                "starts_on": "2027-02-01",
                "ends_on": "2027-02-04",
            },
        )
    )
    assert "tick at least one asset" in reply.text
    reply = assert_refused(
        screen.post(
            "/booking",
            {
                "asset_codes": "DRILL-1",
                "starts_on": "2027-02-04",
                "ends_on": "2027-02-01",
            },
        )
    )
    assert "return day must be after the start day" in reply.text
    assert count(screen.db_path, "reservations") == 0


def test_booking_for_blocked_customer_is_refused(tmp_path: Path) -> None:
    screen = _screen_with_customer(tmp_path)
    connection = sqlite3.connect(screen.db_path)
    connection.execute("UPDATE customers SET blocked = 1 WHERE code = 'CUST-1'")
    connection.commit()
    connection.close()
    assert "CUST-1 — Harbor Build Ltd (blocked)" in screen.get().text
    reply = assert_refused(
        screen.post(
            "/booking",
            {
                "asset_codes": "DRILL-1",
                "starts_on": "2027-02-01",
                "ends_on": "2027-02-02",
            },
        )
    )
    assert "blocked" in reply.text
    assert count(screen.db_path, "reservations") == 0


def test_booking_form_waits_for_customer_and_asset(tmp_path: Path) -> None:
    screen = make_screen(tmp_path)
    home = screen.get()
    assert 'action="/booking"' not in home.text
    assert "the booking form appears once both exist" in home.text


def test_unreadable_register_is_not_an_empty_shop(tmp_path: Path) -> None:
    screen = _screen_with_customer(tmp_path)
    connection = sqlite3.connect(screen.db_path)
    connection.execute("ALTER TABLE customers RENAME COLUMN code TO code_x")
    connection.commit()
    connection.close()
    reply = screen.request("GET", "/")
    assert reply.status == 500, reply
    assert "could not be read" in reply.text
    assert "not an empty shop" in reply.text
    assert "No customers yet" not in reply.text
