"""Clock-change written shop times, hand-checked for Africa/Cairo.

Cairo springs forward at midnight ending 2026-04-23: 2026-04-24
00:30 never occurs. It falls back at the end of 2026-10-29:
23:30 occurs twice, once at +03:00 and once at +02:00. Either
written time must refuse by name and record nothing; the same
instant written with an explicit offset is exact and accepted.
"""

from __future__ import annotations

from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from kitward.errors import ValidationError
from kitward.webui import _moment
from test_webui import (
    GOOD_CUSTOMER,
    add_registry,
    assert_ok,
    assert_refused,
    import_customers,
    make_screen,
    rows,
)

CAIRO = ZoneInfo("Africa/Cairo")


@pytest.mark.parametrize("written", ["2026-04-24T00:30", "2026-10-29T23:30"])
def test_clock_change_written_time_refused_by_name(written: str) -> None:
    with pytest.raises(ValidationError) as caught:
        _moment({"at": written}, "checkout time", CAIRO)
    assert caught.value.code == "bad_time"
    assert written in str(caught.value)
    assert "does not occur once" in str(caught.value)


def test_explicit_offset_names_the_instant_exactly() -> None:
    moment = _moment({"at": "2026-10-29T23:30+02:00"}, "checkout time", CAIRO)
    assert moment.isoformat() == "2026-10-29T23:30:00+02:00"
    ordinary = _moment({"at": "2026-04-24T01:30"}, "checkout time", CAIRO)
    assert ordinary.isoformat() == "2026-04-24T01:30:00+03:00"


def test_screen_checkout_at_nonexistent_hour_records_nothing(tmp_path: Path) -> None:
    screen = make_screen(tmp_path)
    add_registry(screen)
    import_customers(screen, GOOD_CUSTOMER)
    assert_ok(
        screen.post(
            "/booking",
            {
                "customer_code": "CUST-1",
                "asset_codes": "DRILL-1",
                "starts_on": "2026-04-23",
                "ends_on": "2026-04-25",
            },
        )
    )
    reservation_id = int(rows(screen.db_path, "SELECT MAX(id) FROM reservations")[0][0])
    refused = assert_refused(
        screen.post(
            f"/reservations/{reservation_id}/checkout",
            {"deposit_held": "100.00", "at": "2026-04-24T00:30"},
        )
    )
    assert "2026-04-24T00:30" in refused.text
    assert rows(screen.db_path, "SELECT COUNT(*) FROM rentals") == [(0,)]
    assert rows(screen.db_path, "SELECT COUNT(*) FROM charges") == [(0,)]
    assert rows(screen.db_path, "SELECT COUNT(*) FROM payments") == [(0,)]
