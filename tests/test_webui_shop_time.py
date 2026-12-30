"""Screen times are shop time, labelled, while storage stays UTC.

The forms take shop time (a checkout typed as 09:00 in Africa/Cairo is
stored as 07:00Z), so the page must show 09:00 Africa/Cairo back to
the operator, not the stored UTC text they would have to convert in
their head. The move-booking form is prefilled in shop days too:
submitting it unchanged must not shift the booking a day.
"""

from __future__ import annotations

from pathlib import Path

from test_webui import (
    GOOD_CUSTOMER,
    add_registry,
    assert_ok,
    form_fields,
    import_customers,
    make_screen,
    rows,
)


def test_screen_shows_shop_time_and_storage_stays_utc(tmp_path: Path) -> None:
    screen = make_screen(tmp_path)  # Africa/Cairo, UTC+2 in December
    add_registry(screen)
    import_customers(screen, GOOD_CUSTOMER)
    bookings = b"customer_code,asset_code,starts_on,ends_on\nCUST-1,DRILL-1,27/12/2027,29/12/2027\n"
    preview = assert_ok(
        screen.preview("bookings", bookings, filename="bookings.csv", date_format="%d/%m/%Y")
    )
    applied, _fields = screen.apply("bookings", preview)
    assert_ok(applied)
    reservation_id = rows(screen.db_path, "SELECT id FROM reservations")[0][0]
    base = f"/reservations/{reservation_id}"

    # The import reads its days as shop days, like the create/move
    # forms: stored in UTC as shop midnight, and shown back as the
    # start and return days the operator entered — the stored window
    # ends at midnight after the return day, and naming that extra
    # day would tell the customer a day later than they booked.
    assert rows(screen.db_path, "SELECT starts_at, ends_at FROM reservations") == [
        ("2027-12-26T22:00:00Z", "2027-12-29T22:00:00Z")
    ]
    home = screen.get().text
    assert "2027-12-27 to 2027-12-29 shop time, Africa/Cairo" in home
    assert "2027-12-30" not in home
    assert "2027-12-27 02:00 Africa/Cairo" not in home
    assert "2027-12-26T22:00:00Z" not in home
    assert "2027-12-29T22:00:00Z" not in home

    # The move form is prefilled with the shop days the operator
    # entered, so an unchanged submit keeps the same booking window.
    move = form_fields(home, f"{base}/modify")
    assert move["starts_on"] == "2027-12-27"
    assert move["ends_on"] == "2027-12-29"

    # Checkout typed 09:00 shop time is stored 07:00Z and shown back
    # as 09:00 shop time, labelled with the timezone.
    assert_ok(screen.post(f"{base}/checkout", {"deposit_held": "100.00", "at": "2027-12-27T09:00"}))
    assert rows(screen.db_path, "SELECT checked_out_at FROM rentals") == [("2027-12-27T07:00:00Z",)]
    home = screen.get().text
    assert "out 2027-12-27 09:00 Africa/Cairo" in home
    assert "2027-12-27T07:00:00Z" not in home

    # Same for the return.
    assert_ok(
        screen.post(
            f"{base}/return", {"at": "2027-12-29T09:00", "damage": "0.00", "cleaning": "0.00"}
        )
    )
    assert rows(screen.db_path, "SELECT returned_at FROM rentals") == [("2027-12-29T07:00:00Z",)]
    home = screen.get().text
    assert "returned 2027-12-29 09:00 Africa/Cairo" in home
    assert "2027-12-29T07:00:00Z" not in home

    # The invoice due date is shop time too, like the issued time
    # beside it: due at shop midnight on 13 Jan, stored
    # 2028-01-12T22:00:00Z, it must not read as the 12th. Both the
    # day page summary and the invoice page show it labelled.
    assert "(due 2028-01-13 00:00 Africa/Cairo)" in home
    assert "2028-01-12T22:00:00Z" not in home
    invoice = screen.get(f"{base}/invoice").text
    assert "Due: 2028-01-13 00:00 Africa/Cairo (14 days)" in invoice
    assert "2028-01-12T22:00:00Z" not in invoice

    # The timezone is part of the record once a booking exists:
    # relabelling the shop to New York would read the same stored
    # instant as 02:00 EST and move recorded money across shop-day
    # and month boundaries, so the change refuses and the page keeps
    # showing the Cairo shop time the money was recorded in.
    refused = screen.post(
        "/setup",
        {
            "name": "Harbor Hire",
            "timezone": "America/New_York",
            "currency": "EGP",
            "tax_percent": "0",
            "terms_days": "14",
        },
    )
    assert refused.status >= 400, refused
    home = screen.get().text
    assert "out 2027-12-27 09:00 Africa/Cairo" in home
    assert "America/New_York" not in home
    assert rows(screen.db_path, "SELECT checked_out_at FROM rentals") == [("2027-12-27T07:00:00Z",)]
