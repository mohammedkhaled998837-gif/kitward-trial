"""Money cases 1, 3 and 7 through the screen forms (pass 22).

Hand figures, worked before running. Tax 0, Africa/Cairo, today
pinned by mock to 2026-12-30. The drill is 25.00 a day with a
100.00 deposit; the saw is 40.00 a day with a 60.00 deposit.

Case 1 (the same custody handed back twice): hire the drill for
2 days = 50.00, deposit held 100.00, pay the 50.00 in cash. A
payment correction of 50.00 by method "deposit" must refuse: no
deposit was kept against the balance, so there is no applied
deposit for it to release, and recording it would let the whole
100.00 deposit be refunded on top -- 150.00 out of 100.00 held.
Correcting the cash payment in cash instead leaves 50.00 due, the
100.00 deposit refunds once, and a stale second refund form
refuses. On the saw (1 day = 40.00, deposit 60.00) paying by
method "deposit" keeps 40.00 of the deposit against the balance;
correcting that 40.00 by method "deposit" is the honest release:
40.00 due again, the full 60.00 refundable, refunded once.

Case 3 (an event dated before it could happen): checked out
2026-12-27 09:00, a return typed 2026-12-26 09:00 with 10.00
damage is refused whole -- the rental stays out and no damage
charge exists. Returning 2026-12-29 with the same damage lands:
50.00 hire + 10.00 damage = 60.00 due, deposit still held 100.00.

Case 7 (backup and restore, multi-asset): drill and saw together
for 2 days quote 50.00 + 80.00 = 130.00 with 160.00 deposit.
Returned one late day, the late charge is one day of both assets,
25.00 + 40.00 = 65.00, total 195.00. A screen backup restored
into a new file carries exactly 195.00 due and 160.00 held;
paying 195.00 and refunding the 160.00 there leaves 0.00 due and
0.00 held, and the stale refund form refuses a second 160.00.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from money_screen_helpers import (
    assert_charges,
    assert_invoice,
    assert_payments,
    balance_of,
    checkout,
    correct_payment,
    december_counter_shop,
    hire_and_return,
    pay,
    quoted_of,
    refund,
    refund_once,
    return_asset,
)
from money_screen_helpers import book_reservation as book
from test_webui import Screen, assert_ok, assert_refused, rows


@pytest.fixture(autouse=True)
def pinned_today(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("kitward.store.shop_today", lambda store: date(2026, 12, 30))


def test_case1_correction_by_deposit_cannot_invent_custody(tmp_path: Path) -> None:
    screen = december_counter_shop(tmp_path)
    base = book(screen, "2026-12-27", "2026-12-29", asset_codes="DRILL-1")
    hire_and_return(screen, base, "2026-12-27T09:00", "2026-12-29T09:00", "0.00")
    pay(screen, base, "50.00", "cash")

    # No deposit was kept against this balance, so a correction by
    # method "deposit" has nothing to release and must refuse whole.
    refused = assert_refused(
        screen.post(f"{base}/correct-payment", {"amount": "50.00", "method": "deposit"})
    )
    assert "deposit" in refused.text.lower()
    assert_payments(screen, ("deposit", "", 10000), ("payment", "cash", 5000))
    # Sent invoice (issued on return) paid 0.00/due 50.00; the
    # payment since issue brings today's balance to 0.00.
    assert_invoice(
        screen,
        base,
        "Paid 0.00 EGP",
        "Balance due 50.00 EGP",
        "paid 50.00 EGP in all, balance due now 0.00 EGP",
    )

    # The honest correction hands the cash back; the deposit then
    # refunds exactly once, never 150.00 out of 100.00 held.
    correct_payment(screen, base, "50.00", "cash")
    assert balance_of(screen) == 5000
    refund_once(screen, base, "100.00", stale_amount=None)
    assert rows(
        screen.db_path,
        "SELECT kind, method, amount_cents FROM payments WHERE kind = 'refund' ORDER BY id",
    ) == [("refund", "cash", 5000), ("refund", "cash", 10000)]

    # Correcting an actually applied deposit by method "deposit"
    # stays allowed: it releases the kept 40.00 back to custody.
    saw = book(screen, "2026-12-28", "2026-12-29", asset_codes="SAW-1")
    hire_and_return(screen, saw, "2026-12-28T09:00", "2026-12-29T09:00", "0.00", deposit="60.00")
    pay(screen, saw, "40.00", "deposit")
    correct_payment(screen, saw, "40.00", "deposit")
    assert_invoice(screen, saw, "Paid 0.00 EGP", "Balance due 40.00 EGP")
    refund(screen, saw, "60.00")
    assert balance_of(screen) == 9000


def test_case3_return_before_checkout_refused_whole(tmp_path: Path) -> None:
    screen = december_counter_shop(tmp_path)
    base = book(screen, "2026-12-27", "2026-12-29", asset_codes="DRILL-1")
    checkout(screen, base, "2026-12-27T09:00")

    assert_refused(
        screen.post(
            f"{base}/return", {"at": "2026-12-26T09:00", "damage": "10.00", "cleaning": "0.00"}
        )
    )
    assert rows(screen.db_path, "SELECT status FROM rentals") == [("out",)]
    assert_charges(screen, ("rental", 5000))
    assert f'action="{base}/return"' in screen.get().text

    return_asset(screen, base, "2026-12-29T09:00", "10.00", cleaning="0.00")
    assert_invoice(screen, base, "Total 60.00 EGP", "Balance due 60.00 EGP")
    assert balance_of(screen) == 6000


def test_case7_multi_asset_late_backup_restore_exact(tmp_path: Path) -> None:
    screen = december_counter_shop(tmp_path)
    base = book(screen, "2026-12-27", "2026-12-29", asset_codes="DRILL-1,SAW-1")
    assert quoted_of(screen) == [(13000, 16000)]
    hire_and_return(screen, base, "2026-12-27T09:00", "2026-12-30T09:00", "0.00", deposit="160.00")
    assert_charges(screen, ("rental", 13000), ("late", 6500))
    assert_invoice(screen, base, "Total 195.00 EGP", "Balance due 195.00 EGP")

    backup = tmp_path / "backup.db"
    restored = tmp_path / "restored.db"
    assert_ok(screen.post("/backup", {"destination": str(backup)}))
    assert_ok(screen.post("/restore", {"source": str(backup), "destination": str(restored)}))
    screen = Screen(restored)
    assert_invoice(screen, base, "Total 195.00 EGP", "Balance due 195.00 EGP")
    assert balance_of(screen) == 19500

    pay(screen, base, "195.00", "cash")
    refund_once(screen, base, "160.00", stale_amount=None)
    # The sent invoice keeps its issued figures (paid 0.00, due
    # 195.00); the payment since issue is named separately and
    # today's balance is 0.00, as balance_of below confirms.
    assert_invoice(
        screen,
        base,
        "Paid 0.00 EGP",
        "Balance due 195.00 EGP",
        "paid 195.00 EGP in all, balance due now 0.00 EGP",
    )
    assert balance_of(screen) == 0
    assert rows(
        screen.db_path,
        "SELECT kind, amount_cents FROM payments WHERE kind = 'refund' ORDER BY id",
    ) == [("refund", 16000)]
