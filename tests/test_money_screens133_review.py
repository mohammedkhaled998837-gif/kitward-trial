"""Review of money-screens133: mixed cash and deposit settlement.

Hand figures, worked before running. Drill 25.00 a day, 100.00
deposit, booking 2026-03-10 to 03-12 charges 50.00 hire.

Mixed settlement: pay 20.00 cash and 30.00 from the deposit, due
0.00, custody refundable 70.00. Correcting 20.00 by card hands
20.00 back over the counter, so it undoes the cash part only: the
30.00 kept from the deposit stays kept, custody stays 70.00, and
the balance reopens at 20.00. Refunding the 70.00 deposit once
(a further 0.01 refuses) and paying the 20.00 in cash closes at
0.00 due and 0.00 custody; in 140.00, out 90.00, the shop keeps
the 50.00 hire exactly once. If the card correction also released
kept deposit, 90.00 would be refundable and the same 20.00 would
leave twice.

Correction after a partial deposit refund: settle 50.00 from the
deposit, refund 30.00 of the remaining custody, so 20.00 of
custody is still refundable. Correcting 20.00 by bank hands
20.00 back and reopens 20.00 due; the kept 50.00 stays spent,
so refunding the remaining 20.00 once and paying the reopened
20.00 in cash closes at 0.00 due and 0.00 custody; in 120.00,
out 70.00, the shop keeps the 50.00 hire exactly once. (This
test first pinned refusing a real-method correction past the
net real money received; the chosen account lets it pass and
keeps the applied deposit spent instead.)
"""

from __future__ import annotations

import re
from pathlib import Path

from kitward.ledger_reports import customer_statement
from kitward.store import Store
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


def _shop(tmp_path: Path) -> tuple[Screen, str]:
    screen = make_screen(tmp_path)
    add_registry(screen)
    import_customers(screen, GOOD_CUSTOMER)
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
    base = f"/reservations/{reservation_id}"
    assert_ok(screen.post(f"{base}/checkout", {"deposit_held": "100.00", "at": "2026-03-10T09:00"}))
    assert_ok(screen.post(f"{base}/return", {"at": "2026-03-12T09:00"}))
    return screen, base


def _due(screen: Screen, base: str) -> str:
    match = re.search(r"Balance due ([^<]+)", screen.get(f"{base}/invoice").text)
    assert match is not None
    return match.group(1)


def _statement(screen: Screen) -> tuple[int, int]:
    with Store.open(screen.db_path) as store:
        statement = customer_statement(store, "CUST-1")
    return int(statement["closing_balance_cents"]), int(statement["closing_custody_held_cents"])


def test_card_correction_of_mixed_settlement_keeps_deposit_kept(tmp_path: Path) -> None:
    screen, base = _shop(tmp_path)
    assert_ok(screen.post(f"{base}/pay", {"amount": "20.00", "method": "cash"}))
    assert_ok(screen.post(f"{base}/pay", {"amount": "30.00", "method": "deposit"}))
    assert _due(screen, base) == "0.00 EGP"

    assert_ok(screen.post(f"{base}/correct-payment", {"amount": "20.00", "method": "card"}))
    assert _due(screen, base) == "20.00 EGP"

    # The 30.00 kept from the deposit is still kept: exactly 70.00
    # of custody comes back, not 90.00.
    stale = form_fields(screen.get().text, f"{base}/refund-deposit")
    stale.update({"amount": "0.01", "method": "cash"})
    assert_ok(screen.post(f"{base}/refund-deposit", {"amount": "70.00", "method": "cash"}))
    assert_refused(screen.submit(f"{base}/refund-deposit", stale))
    assert_ok(screen.post(f"{base}/pay", {"amount": "20.00", "method": "cash"}))
    assert _due(screen, base) == "0.00 EGP"
    assert _statement(screen) == (0, 0)
    assert rows(screen.db_path, "SELECT kind, method, amount_cents FROM payments ORDER BY id") == [
        ("deposit", "", 10000),
        ("payment", "cash", 2000),
        ("payment", "deposit", 3000),
        ("refund", "card", 2000),
        ("refund", "cash", 7000),
        ("payment", "cash", 2000),
    ]


def test_correction_after_partial_deposit_refund(tmp_path: Path) -> None:
    screen, base = _shop(tmp_path)
    assert_ok(screen.post(f"{base}/pay", {"amount": "50.00", "method": "deposit"}))
    assert_ok(screen.post(f"{base}/refund-deposit", {"amount": "30.00", "method": "cash"}))
    assert _due(screen, base) == "0.00 EGP"

    # Bank money handed back reopens the balance and releases
    # nothing: the kept 50.00 stays spent and only the remaining
    # 20.00 of custody is refundable.
    assert_ok(screen.post(f"{base}/correct-payment", {"amount": "20.00", "method": "bank"}))
    assert _due(screen, base) == "20.00 EGP"
    assert_refused(screen.post(f"{base}/refund-deposit", {"amount": "70.00", "method": "cash"}))
    stale = form_fields(screen.get().text, f"{base}/refund-deposit")
    stale.update({"amount": "0.01", "method": "cash"})
    assert_ok(screen.post(f"{base}/refund-deposit", {"amount": "20.00", "method": "cash"}))
    assert_refused(screen.submit(f"{base}/refund-deposit", stale))
    assert_ok(screen.post(f"{base}/pay", {"amount": "20.00", "method": "cash"}))
    assert _due(screen, base) == "0.00 EGP"
    assert _statement(screen) == (0, 0)
    assert rows(screen.db_path, "SELECT kind, method, amount_cents FROM payments ORDER BY id") == [
        ("deposit", "", 10000),
        ("payment", "deposit", 5000),
        ("refund", "cash", 3000),
        ("refund", "bank", 2000),
        ("refund", "cash", 2000),
        ("payment", "cash", 2000),
    ]
