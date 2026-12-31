"""Whole workday on the screen: return, mark ready, rent again.

Hand numbers: drill 25.00/day, deposit 100.00. First rental
27-29 Dec = 2 days = 50.00, paid, deposit refunded. The return
queues the drill in turnaround; the second checkout is refused
until the screen's ready form is posted. Second rental 30 Dec-1 Jan
= 2 days = 50.00 again. Charges total 100.00, no CLI anywhere.
"""

from __future__ import annotations

from pathlib import Path

from test_webui import (
    GOOD_CUSTOMER,
    Screen,
    add_registry,
    assert_ok,
    assert_refused,
    import_customers,
    post_setup,
    rows,
)


def _book(screen: Screen, starts: str, ends: str) -> str:
    assert_ok(
        screen.post(
            "/booking",
            {
                "customer_code": "CUST-1",
                "asset_codes": "DRILL-1",
                "starts_on": starts,
                "ends_on": ends,
            },
        )
    )
    reservation_id = rows(screen.db_path, "SELECT MAX(id) FROM reservations")[0][0]
    return f"/reservations/{reservation_id}"


def test_return_ready_rent_again_all_on_screen(tmp_path: Path) -> None:
    screen = Screen(tmp_path / "kitward.db")
    assert_ok(post_setup(screen))
    add_registry(screen)
    import_customers(screen, GOOD_CUSTOMER)

    base = _book(screen, "2026-12-27", "2026-12-29")
    assert_ok(screen.post(f"{base}/checkout", {"deposit_held": "100.00", "at": "2026-12-27T09:00"}))
    assert_ok(
        screen.post(
            f"{base}/return", {"at": "2026-12-29T09:00", "damage": "0.00", "cleaning": "0.00"}
        )
    )
    assert rows(screen.db_path, "SELECT SUM(amount_cents) FROM charges") == [(5000,)]
    assert_ok(screen.post(f"{base}/pay", {"amount": "50.00", "method": "cash"}))
    assert_ok(screen.post(f"{base}/refund-deposit", {"amount": "100.00", "method": "cash"}))

    # Second rental: even booking is refused while in turnaround.
    refused = assert_refused(
        screen.post(
            "/booking",
            {
                "customer_code": "CUST-1",
                "asset_codes": "DRILL-1",
                "starts_on": "2026-12-30",
                "ends_on": "2027-01-01",
            },
        )
    )
    assert "turnaround" in refused.text.lower()

    # The day page carries the ready form; posting it clears the queue.
    home = screen.get()
    assert 'action="/assets/DRILL-1/ready"' in home.text
    assert "Mark ready" in home.text
    ready = assert_ok(screen.post("/assets/DRILL-1/ready", {"at": "2026-12-29T10:00"}))
    assert "ready" in ready.text.lower()
    assert 'action="/assets/DRILL-1/ready"' not in screen.get().text

    # Rent again, return again: another 2 days at 25.00.
    base2 = _book(screen, "2026-12-30", "2027-01-01")
    assert_ok(
        screen.post(f"{base2}/checkout", {"deposit_held": "100.00", "at": "2026-12-30T09:00"})
    )
    assert_ok(
        screen.post(
            f"{base2}/return", {"at": "2027-01-01T09:00", "damage": "0.00", "cleaning": "0.00"}
        )
    )
    assert rows(screen.db_path, "SELECT SUM(amount_cents) FROM charges") == [(10000,)]
    assert_ok(screen.post(f"{base2}/pay", {"amount": "50.00", "method": "cash"}))
    assert_ok(screen.post(f"{base2}/refund-deposit", {"amount": "100.00", "method": "cash"}))
    home = screen.get()
    assert "0.00 EGP" in home.text
