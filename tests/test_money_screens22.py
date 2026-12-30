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

from kitward.ledger_reports import customer_statement
from kitward.store import Store
from test_webui import Screen, add_registry, assert_ok, assert_refused, form_fields, rows


@pytest.fixture(autouse=True)
def pinned_today(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("kitward.store.shop_today", lambda store: date(2026, 12, 30))


def make_shop(tmp_path: Path) -> Screen:
    screen = Screen(tmp_path / "kitward.db")
    assert_ok(
        screen.post(
            "/setup",
            {
                "name": "Harbor Hire",
                "timezone": "Africa/Cairo",
                "currency": "EGP",
                "tax_percent": "0",
                "terms_days": "14",
            },
        )
    )
    add_registry(screen)
    assert_ok(
        screen.post(
            "/asset",
            {
                "code": "SAW-1",
                "name": "Circular saw",
                "category_code": "TOOLS",
                "depot_code": "MAIN",
                "daily_rate": "40.00",
                "deposit": "60.00",
                "replacement": "300.00",
            },
        )
    )
    assert_ok(
        screen.post(
            "/customer",
            {"code": "CUST-1", "name": "Harbor Build", "contact": "", "credit_limit": "300.00"},
        )
    )
    return screen


def book(screen: Screen, asset: str, starts: str, ends: str) -> str:
    assert_ok(
        screen.post(
            "/booking",
            {
                "customer_code": "CUST-1",
                "asset_codes": asset,
                "starts_on": starts,
                "ends_on": ends,
            },
        )
    )
    reservation_id = rows(screen.db_path, "SELECT MAX(id) FROM reservations")[0][0]
    return f"/reservations/{reservation_id}"


def balance(screen: Screen) -> int:
    with Store.open(screen.db_path) as store:
        statement = customer_statement(store, "CUST-1")
    return int(statement["closing_balance_cents"])


def test_case1_correction_by_deposit_cannot_invent_custody(tmp_path: Path) -> None:
    screen = make_shop(tmp_path)
    base = book(screen, "DRILL-1", "2026-12-27", "2026-12-29")
    assert_ok(screen.post(f"{base}/checkout", {"deposit_held": "100.00", "at": "2026-12-27T09:00"}))
    assert_ok(
        screen.post(
            f"{base}/return", {"at": "2026-12-29T09:00", "damage": "0.00", "cleaning": "0.00"}
        )
    )
    assert_ok(screen.post(f"{base}/pay", {"amount": "50.00", "method": "cash"}))

    # No deposit was kept against this balance, so a correction by
    # method "deposit" has nothing to release and must refuse whole.
    refused = assert_refused(
        screen.post(f"{base}/correct-payment", {"amount": "50.00", "method": "deposit"})
    )
    assert "deposit" in refused.text.lower()
    assert rows(screen.db_path, "SELECT kind, method, amount_cents FROM payments ORDER BY id") == [
        ("deposit", "", 10000),
        ("payment", "cash", 5000),
    ]
    invoice = screen.get(f"{base}/invoice").text
    assert "Paid 50.00 EGP" in invoice
    assert "Balance due 0.00 EGP" in invoice

    # The honest correction hands the cash back; the deposit then
    # refunds exactly once, never 150.00 out of 100.00 held.
    assert_ok(screen.post(f"{base}/correct-payment", {"amount": "50.00", "method": "cash"}))
    assert balance(screen) == 5000
    stale = form_fields(screen.get().text, f"{base}/refund-deposit")
    assert_ok(screen.post(f"{base}/refund-deposit", {"amount": "100.00", "method": "cash"}))
    assert_refused(screen.submit(f"{base}/refund-deposit", stale))
    assert rows(
        screen.db_path,
        "SELECT kind, method, amount_cents FROM payments WHERE kind = 'refund' ORDER BY id",
    ) == [("refund", "cash", 5000), ("refund", "cash", 10000)]

    # Correcting an actually applied deposit by method "deposit"
    # stays allowed: it releases the kept 40.00 back to custody.
    saw = book(screen, "SAW-1", "2026-12-28", "2026-12-29")
    assert_ok(screen.post(f"{saw}/checkout", {"deposit_held": "60.00", "at": "2026-12-28T09:00"}))
    assert_ok(
        screen.post(
            f"{saw}/return", {"at": "2026-12-29T09:00", "damage": "0.00", "cleaning": "0.00"}
        )
    )
    assert_ok(screen.post(f"{saw}/pay", {"amount": "40.00", "method": "deposit"}))
    assert_ok(screen.post(f"{saw}/correct-payment", {"amount": "40.00", "method": "deposit"}))
    invoice = screen.get(f"{saw}/invoice").text
    assert "Paid 0.00 EGP" in invoice
    assert "Balance due 40.00 EGP" in invoice
    assert_ok(screen.post(f"{saw}/refund-deposit", {"amount": "60.00", "method": "cash"}))
    assert balance(screen) == 9000


def test_case3_return_before_checkout_refused_whole(tmp_path: Path) -> None:
    screen = make_shop(tmp_path)
    base = book(screen, "DRILL-1", "2026-12-27", "2026-12-29")
    assert_ok(screen.post(f"{base}/checkout", {"deposit_held": "100.00", "at": "2026-12-27T09:00"}))

    assert_refused(
        screen.post(
            f"{base}/return", {"at": "2026-12-26T09:00", "damage": "10.00", "cleaning": "0.00"}
        )
    )
    assert rows(screen.db_path, "SELECT status FROM rentals") == [("out",)]
    assert rows(screen.db_path, "SELECT kind, amount_cents FROM charges ORDER BY id") == [
        ("rental", 5000)
    ]
    assert f'action="{base}/return"' in screen.get().text

    assert_ok(
        screen.post(
            f"{base}/return", {"at": "2026-12-29T09:00", "damage": "10.00", "cleaning": "0.00"}
        )
    )
    invoice = screen.get(f"{base}/invoice").text
    assert "Total 60.00 EGP" in invoice
    assert "Balance due 60.00 EGP" in invoice
    assert balance(screen) == 6000


def test_case7_multi_asset_late_backup_restore_exact(tmp_path: Path) -> None:
    screen = make_shop(tmp_path)
    base = book(screen, "DRILL-1,SAW-1", "2026-12-27", "2026-12-29")
    assert rows(screen.db_path, "SELECT quoted_cents, deposit_cents FROM reservations") == [
        (13000, 16000)
    ]
    assert_ok(screen.post(f"{base}/checkout", {"deposit_held": "160.00", "at": "2026-12-27T09:00"}))
    assert_ok(
        screen.post(
            f"{base}/return", {"at": "2026-12-30T09:00", "damage": "0.00", "cleaning": "0.00"}
        )
    )
    assert rows(screen.db_path, "SELECT kind, amount_cents FROM charges ORDER BY id") == [
        ("rental", 13000),
        ("late", 6500),
    ]
    invoice = screen.get(f"{base}/invoice").text
    assert "Total 195.00 EGP" in invoice
    assert "Balance due 195.00 EGP" in invoice

    backup = tmp_path / "backup.db"
    restored = tmp_path / "restored.db"
    assert_ok(screen.post("/backup", {"destination": str(backup)}))
    assert_ok(screen.post("/restore", {"source": str(backup), "destination": str(restored)}))
    screen = Screen(restored)
    invoice = screen.get(f"{base}/invoice").text
    assert "Total 195.00 EGP" in invoice
    assert "Balance due 195.00 EGP" in invoice
    assert balance(screen) == 19500

    assert_ok(screen.post(f"{base}/pay", {"amount": "195.00", "method": "cash"}))
    stale = form_fields(screen.get().text, f"{base}/refund-deposit")
    assert_ok(screen.post(f"{base}/refund-deposit", {"amount": "160.00", "method": "cash"}))
    assert_refused(screen.submit(f"{base}/refund-deposit", stale))
    invoice = screen.get(f"{base}/invoice").text
    assert "Paid 195.00 EGP" in invoice
    assert "Balance due 0.00 EGP" in invoice
    assert balance(screen) == 0
    assert rows(
        screen.db_path,
        "SELECT kind, amount_cents FROM payments WHERE kind = 'refund' ORDER BY id",
    ) == [("refund", 16000)]
