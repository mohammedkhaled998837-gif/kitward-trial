"""Money cases 1, 4 and 5 through the counter screens (pass 136).

Hand figures, worked before running. Drill 25.00 a day, 100.00
deposit; tax 0.

Case 1 (deposit payment corrected in cash after the rest refunded):
hire 50.00, deposit 100.00 held. Paying 50.00 by deposit settles
the hire from custody, so 50.00 stays refundable; refunding that
50.00 cash empties custody. Correcting the 50.00 payment in cash
hands 50.00 back across the counter and reopens 50.00 due; the
deposit was already spent and returned, so nothing is refundable
again -- a further 50.00 deposit refund must refuse. Out so far is
50.00 + 50.00 = 100.00, exactly the deposit taken; paying the
reopened 50.00 cash closes at 0.00 due and the shop keeps the
50.00 hire: in 150.00, out 100.00. Never 150.00 out of 100.00 held.

Case 4 (mixed cash and deposit payment, cash part corrected by
card): hire 50.00 + damage 50.00 = 100.00 due, deposit 100.00.
Paying 50.00 cash and 50.00 by deposit closes the balance and
leaves 50.00 of custody refundable. Correcting 50.00 by card hands
the cash part back and reopens 50.00 due; the deposit part stays
applied, so the refundable remainder is still 50.00, never 100.00.
Refunding 50.00 and paying the reopened 50.00 cash closes at 0.00:
in 200.00 (100.00 deposit, 50.00 + 50.00 cash), out 100.00
(50.00 card correction, 50.00 deposit refund), shop keeps 100.00.

Case 5 (move form submitted with the same days): booking
2026-03-10 to 03-12 quoted 50.00, deposit 100.00. Submitting the
move form unchanged cancels booking 1 and confirms booking 2 at
the same 50.00 / 100.00. Stale checkout and cancel forms for
booking 1 both refuse whole: no rental, no payment, booking 2
still confirmed. Booking 2 then checks out, returns on time,
pays 50.00 and refunds 100.00 exactly once, due 0.00.
"""

from __future__ import annotations

import re
from pathlib import Path

from test_webui import (
    GOOD_CUSTOMER,
    Screen,
    add_registry,
    assert_ok,
    assert_refused,
    form_fields,
    import_customers,
    make_screen,
    rows,
)


def _shop(tmp_path: Path) -> Screen:
    screen = make_screen(tmp_path)
    add_registry(screen)
    import_customers(screen, GOOD_CUSTOMER)
    return screen


def _book(screen: Screen) -> str:
    assert_ok(
        screen.post(
            "/booking",
            {
                "customer_code": "CUST-1",
                "asset_codes": "DRILL-1",
                "starts_on": "2026-03-10",
                "ends_on": "2026-03-12",
            },
        )
    )
    reservation_id = int(rows(screen.db_path, "SELECT MAX(id) FROM reservations")[0][0])
    return f"/reservations/{reservation_id}"


def _due(screen: Screen, base: str) -> str:
    match = re.search(r"Balance due ([^<]+)", screen.get(f"{base}/invoice").text)
    assert match is not None
    return match.group(1)


def _payments(screen: Screen) -> list[tuple[object, ...]]:
    return rows(screen.db_path, "SELECT kind, method, amount_cents FROM payments ORDER BY id")


def test_case1_cash_correction_of_deposit_payment_cannot_refund_twice(
    tmp_path: Path,
) -> None:
    screen = _shop(tmp_path)
    base = _book(screen)
    assert_ok(screen.post(f"{base}/checkout", {"deposit_held": "100.00", "at": "2026-03-10T09:00"}))
    assert_ok(screen.post(f"{base}/return", {"at": "2026-03-12T09:00"}))
    assert_ok(screen.post(f"{base}/pay", {"amount": "50.00", "method": "deposit"}))
    assert _due(screen, base) == "0.00 EGP"
    assert_ok(screen.post(f"{base}/refund-deposit", {"amount": "50.00", "method": "cash"}))

    # The correction hands cash back, so the spent deposit must not
    # become refundable a second time.
    assert_ok(screen.post(f"{base}/correct-payment", {"amount": "50.00", "method": "cash"}))
    assert _due(screen, base) == "50.00 EGP"
    home = screen.get().text
    if f'action="{base}/refund-deposit"' in home:
        stale = form_fields(home, f"{base}/refund-deposit")
        stale.update({"amount": "50.00", "method": "cash"})
        assert_refused(screen.submit(f"{base}/refund-deposit", stale))

    assert_ok(screen.post(f"{base}/pay", {"amount": "50.00", "method": "cash"}))
    assert _due(screen, base) == "0.00 EGP"
    assert _payments(screen) == [
        ("deposit", "", 10000),
        ("payment", "deposit", 5000),
        ("refund", "cash", 5000),
        ("refund", "cash", 5000),
        ("payment", "cash", 5000),
    ]


def test_case4_card_correction_leaves_deposit_part_applied(tmp_path: Path) -> None:
    screen = _shop(tmp_path)
    base = _book(screen)
    assert_ok(screen.post(f"{base}/checkout", {"deposit_held": "100.00", "at": "2026-03-10T09:00"}))
    assert_ok(screen.post(f"{base}/return", {"at": "2026-03-12T09:00", "damage": "50.00"}))
    assert _due(screen, base) == "100.00 EGP"
    assert_ok(screen.post(f"{base}/pay", {"amount": "50.00", "method": "cash"}))
    assert_ok(screen.post(f"{base}/pay", {"amount": "50.00", "method": "deposit"}))
    assert _due(screen, base) == "0.00 EGP"

    assert_ok(screen.post(f"{base}/correct-payment", {"amount": "50.00", "method": "card"}))
    assert _due(screen, base) == "50.00 EGP"
    # Only the never-applied half of the deposit is refundable.
    assert form_fields(screen.get().text, f"{base}/refund-deposit")["amount"] == "50.00"
    assert_ok(screen.post(f"{base}/refund-deposit", {"amount": "50.00", "method": "cash"}))
    assert_ok(screen.post(f"{base}/pay", {"amount": "50.00", "method": "cash"}))
    assert _due(screen, base) == "0.00 EGP"
    assert _payments(screen) == [
        ("deposit", "", 10000),
        ("payment", "cash", 5000),
        ("payment", "deposit", 5000),
        ("refund", "card", 5000),
        ("refund", "cash", 5000),
        ("payment", "cash", 5000),
    ]


def test_case5_move_form_with_same_days_settles_once(tmp_path: Path) -> None:
    screen = _shop(tmp_path)
    base = _book(screen)
    home = screen.get().text
    stale_checkout = form_fields(home, f"{base}/checkout")
    stale_cancel = form_fields(home, f"{base}/cancel")

    assert_ok(screen.post(f"{base}/modify", {"starts_on": "2026-03-10", "ends_on": "2026-03-12"}))
    assert rows(
        screen.db_path, "SELECT id, status, quoted_cents, deposit_cents FROM reservations"
    ) == [(1, "cancelled", 5000, 10000), (2, "confirmed", 5000, 10000)]

    stale_checkout.update({"deposit_held": "100.00", "at": "2026-03-10T09:00"})
    assert_refused(screen.submit(f"{base}/checkout", stale_checkout))
    assert_refused(screen.submit(f"{base}/cancel", stale_cancel))
    assert rows(screen.db_path, "SELECT COUNT(*) FROM rentals") == [(0,)]
    assert _payments(screen) == []
    assert rows(screen.db_path, "SELECT id, status FROM reservations") == [
        (1, "cancelled"),
        (2, "confirmed"),
    ]

    moved = "/reservations/2"
    assert_ok(
        screen.post(f"{moved}/checkout", {"deposit_held": "100.00", "at": "2026-03-10T09:00"})
    )
    assert_ok(screen.post(f"{moved}/return", {"at": "2026-03-12T09:00"}))
    assert_ok(screen.post(f"{moved}/pay", {"amount": "50.00", "method": "cash"}))
    assert_ok(screen.post(f"{moved}/refund-deposit", {"amount": "100.00", "method": "cash"}))
    assert _due(screen, moved) == "0.00 EGP"
    assert _payments(screen) == [
        ("deposit", "", 10000),
        ("payment", "cash", 5000),
        ("refund", "cash", 10000),
    ]
