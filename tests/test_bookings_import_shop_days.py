"""Bookings import days are shop days, as the screen reads them.

The screen's create/move forms take ``starts_on``/``ends_on`` as days
in the configured shop timezone, so an imported booking for the same
days must land on the same stored instants: midnight shop time, not
midnight UTC shown back as 02:00 in Africa/Cairo.
"""

from __future__ import annotations

import pytest

from conftest import ensure_depot_category, insert_asset, insert_customer
from kitward import bookings
from kitward.bookings_import import import_bookings_csv
from kitward.errors import ValidationError
from kitward.store import Store
from kitward.webui_pages import shop_time_text

HEADER = "customer_code,asset_code,starts_on,ends_on\n"
FILE = HEADER + "CUST-1,DRILL-1,2027-12-27,2027-12-29\n"


def _seed(store: Store, timezone: str | None) -> None:
    insert_customer(store, "CUST-1")
    depot_id, category_id = ensure_depot_category(store)
    insert_asset(store, "DRILL-1", depot_id, category_id)
    if timezone is not None:
        store.connection.execute(
            "INSERT INTO shop_settings(id, name, timezone, currency, tax_percent, "
            "terms_days, updated_at) VALUES (1, 'Corner Hire', ?, 'EGP', 0, 14, "
            "'2026-12-29T00:00:00Z')",
            (timezone,),
        )
        store.connection.commit()


def test_import_days_are_shop_days_not_utc_days(store: Store, actor: str) -> None:
    _seed(store, "Africa/Cairo")  # UTC+2 in December
    result = import_bookings_csv(store, actor, FILE)
    assert result["booked"] == 1
    assert result["errors"] == []
    reservation = bookings.list_reservations(store)[0]
    # Shop midnight on the 27th, blocked through the whole return day:
    # the same instants a screen booking for those days stores.
    assert reservation["starts_at"] == "2027-12-26T22:00:00Z"
    assert reservation["ends_at"] == "2027-12-29T22:00:00Z"
    assert shop_time_text(reservation["starts_at"], "Africa/Cairo") == (
        "2027-12-27 00:00 Africa/Cairo"
    )
    assert shop_time_text(reservation["ends_at"], "Africa/Cairo") == (
        "2027-12-30 00:00 Africa/Cairo"
    )
    # Hire is still charged for the days between the two dates.
    assert result["bookings"][0]["quoted_cents"] == 2 * 10000


def test_reimport_in_shop_days_is_still_a_duplicate(store: Store, actor: str) -> None:
    _seed(store, "Africa/Cairo")
    assert import_bookings_csv(store, actor, FILE)["booked"] == 1
    again = import_bookings_csv(store, actor, FILE)
    assert again["booked"] == 0
    assert [error["code"] for error in again["errors"]] == ["duplicate_booking"]
    assert len(bookings.list_reservations(store)) == 1


def test_import_without_shop_setup_keeps_utc_days(store: Store, actor: str) -> None:
    # Command-line-only use has no configured shop timezone; its days
    # have always read as UTC days and keep doing so until setup.
    _seed(store, None)
    assert import_bookings_csv(store, actor, FILE)["booked"] == 1
    reservation = bookings.list_reservations(store)[0]
    assert reservation["starts_at"] == "2027-12-27T00:00:00Z"
    assert reservation["ends_at"] == "2027-12-30T00:00:00Z"


def test_import_refuses_an_unusable_configured_timezone(store: Store, actor: str) -> None:
    _seed(store, "Not/AZone")
    with pytest.raises(ValidationError) as caught:
        import_bookings_csv(store, actor, FILE)
    assert caught.value.code == "bad_timezone"
    assert "Not/AZone" in caught.value.message
    assert bookings.list_reservations(store) == []
