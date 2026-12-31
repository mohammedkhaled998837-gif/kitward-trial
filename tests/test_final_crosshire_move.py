"""Moving a booking keeps its live cross-hire (point 9, 750c5617).

Hand numbers: DRILL-1 quotes 50.00 for two days. A supplier
cross-hire covers that booking at 30.00 cost against the 50.00
customer charge, a 20.00 margin, for the same window. Moving the
booking unchanged must not strand the cross-hire on the cancelled
booking. A move outside the supplier window refuses by name and
changes nothing.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from kitward import booking_lifecycle, bookings, cross_hire
from kitward.store import Store
from kitward.vendors import create_vendor
from test_webui import (
    GOOD_CUSTOMER,
    add_registry,
    assert_ok,
    form_fields,
    import_customers,
    make_screen,
    rows,
)


def test_move_keeps_cross_hire_covering_the_booking(tmp_path: Path) -> None:
    screen = make_screen(tmp_path)
    add_registry(screen)
    import_customers(screen, GOOD_CUSTOMER)
    with Store.open(screen.db_path) as store:
        created = bookings.create_reservation(
            store,
            "counter",
            "CUST-1",
            datetime(2027, 12, 27, 7, tzinfo=timezone.utc),
            datetime(2027, 12, 29, 7, tzinfo=timezone.utc),
            asset_codes=["DRILL-1"],
        )
        booking_lifecycle.confirm_reservation(store, "counter", int(created["id"]))
        create_vendor(store, "counter", "SUPPLY", "Supply Co")
        hired = cross_hire.create_cross_hire(
            store,
            "counter",
            "SUPPLY",
            int(created["id"]),
            "equivalent drill",
            datetime(2027, 12, 27, 7, tzinfo=timezone.utc),
            datetime(2027, 12, 29, 7, tzinfo=timezone.utc),
            3000,
            5000,
        )
    assert hired["margin_cents"] == 2000

    base = f"/reservations/{created['id']}"
    move = form_fields(screen.get().text, f"{base}/modify")
    assert_ok(screen.post(f"{base}/modify", move))
    assert rows(
        screen.db_path,
        "SELECT reservation_id, supplier_cost_cents, customer_charge_cents, status "
        "FROM cross_hires",
    ) == [(2, 3000, 5000, "planned")]

    move = form_fields(screen.get().text, "/reservations/2/modify")
    move["starts_on"] = "2028-01-10"
    move["ends_on"] = "2028-01-12"
    refused = screen.post("/reservations/2/modify", move)
    assert refused.status == 409, refused.text
    assert "cross-hire" in refused.text
    assert rows(screen.db_path, "SELECT id, status FROM reservations ORDER BY id") == [
        (1, "cancelled"),
        (2, "confirmed"),
    ]
    assert rows(screen.db_path, "SELECT reservation_id FROM cross_hires") == [(2,)]
