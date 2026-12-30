"""Screen deposit figures against a negotiated instalment plan."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from kitward import deposit_instalments
from kitward.store import Store
from test_webui import GOOD_CUSTOMER, add_registry, assert_ok, import_customers, make_screen, rows


def test_negotiated_plan_total_is_not_a_deposit_shortfall(tmp_path: Path) -> None:
    # Booking deposit 100.00, negotiated plan total 80.00 paid in
    # full on account: counter due 0.00, total held 80.00, and the
    # shortfall against what was agreed is exactly 0.00.
    screen = make_screen(tmp_path)
    add_registry(screen)
    import_customers(screen, GOOD_CUSTOMER)
    preview = assert_ok(
        screen.preview(
            "bookings",
            b"customer_code,asset_code,starts_on,ends_on\nCUST-1,DRILL-1,27/12/2027,29/12/2027\n",
            filename="bookings.csv",
            date_format="%d/%m/%Y",
        )
    )
    applied, _fields = screen.apply("bookings", preview)
    assert_ok(applied)
    reservation_id = rows(screen.db_path, "SELECT id FROM reservations")[0][0]
    assert rows(screen.db_path, "SELECT deposit_cents FROM reservations") == [(10000,)]
    with Store.open(screen.db_path) as store:
        deposit_instalments.create_plan(
            store,
            "operator",
            reservation_id,
            1,
            datetime(2027, 12, 20, 9, 0, tzinfo=ZoneInfo("Africa/Cairo")),
            total_cents=8000,
        )
        deposit_instalments.record_payment(store, "operator", reservation_id, 8000, method="cash")
    base = f"/reservations/{reservation_id}"
    reply = assert_ok(
        screen.post(f"{base}/checkout", {"deposit_held": "0.00", "at": "2027-12-27T09:00"})
    )
    assert "deposit held 80.00" in reply.text
    assert "short" not in reply.text
    home = screen.get()
    assert "Deposit held 80.00" in home.text
    assert "Deposit shortfall" not in home.text
    assert "chase the difference" not in home.text
