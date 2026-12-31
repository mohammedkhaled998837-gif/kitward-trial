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

from pathlib import Path

from money_screen_helpers import (
    assert_settled_payments,
    correct_expect_due,
    pay,
    pay_and_refund,
    pay_expect_due,
    refund_once,
    returned_shop,
)
from test_webui import Screen, assert_refused


def _shop(tmp_path: Path) -> tuple[Screen, str]:
    return returned_shop(tmp_path, "2026-03-10", "2026-03-12")


def test_card_correction_of_mixed_settlement_keeps_deposit_kept(tmp_path: Path) -> None:
    screen, base = _shop(tmp_path)
    pay(screen, base, "20.00", "cash")
    pay_expect_due(screen, base, "30.00", "deposit", "0.00 EGP")

    correct_expect_due(screen, base, "20.00", "card", "20.00 EGP")

    # The 30.00 kept from the deposit is still kept: exactly 70.00
    # of custody comes back, not 90.00.
    refund_once(screen, base, "70.00")
    pay_expect_due(screen, base, "20.00", "cash", "0.00 EGP")
    assert_settled_payments(
        screen,
        ("deposit", "", 10000),
        ("payment", "cash", 2000),
        ("payment", "deposit", 3000),
        ("refund", "card", 2000),
        ("refund", "cash", 7000),
        ("payment", "cash", 2000),
    )


def test_correction_after_partial_deposit_refund(tmp_path: Path) -> None:
    screen, base = _shop(tmp_path)
    pay_and_refund(screen, base, refund_amount="30.00", method="deposit")

    # Bank money handed back reopens the balance and releases
    # nothing: the kept 50.00 stays spent and only the remaining
    # 20.00 of custody is refundable.
    correct_expect_due(screen, base, "20.00", "bank", "20.00 EGP")
    assert_refused(screen.post(f"{base}/refund-deposit", {"amount": "70.00", "method": "cash"}))
    refund_once(screen, base, "20.00")
    pay_expect_due(screen, base, "20.00", "cash", "0.00 EGP")
    assert_settled_payments(
        screen,
        ("deposit", "", 10000),
        ("payment", "deposit", 5000),
        ("refund", "cash", 3000),
        ("refund", "bank", 2000),
        ("refund", "cash", 2000),
        ("payment", "cash", 2000),
    )
