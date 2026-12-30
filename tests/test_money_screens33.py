"""Money cases 6, 5 and 7 through the screen forms (pass 33).

Hand figures, worked before running (EGP, tax 0, Africa/Cairo).
DRILL-1 hires at 25.00 a day with a 100.00 deposit, so a booking
2026-03-10 to 2026-03-12 is two charged days = 50.00, deposit 100.00.

Case 6 (one customer, case-variant code): CUST-1 hires, returns
unpaid (50.00 due, 100.00 held) and is then blocked. Registering
"cust-1" with a fresh 10000.00 credit limit must refuse by name --
the import path already says codes differing only by letter case
are the same code -- so no second account opens, no booking under
the variant spelling is taken, and the one invoice still reads
50.00 due for CUST-1 alone. The same refusal covers an asset coded
"drill-1". Unblocking and paying the 50.00 closes the one account.

Case 5 (move onto occupied days): CUST-1 holds 2026-03-10 to
03-12 quoted 50.00 and CUST-2 holds the same drill 2026-03-20 to
03-22 quoted 50.00. Moving CUST-1's booking onto 03-20..03-22 must
refuse whole: the original stays confirmed at 50.00, no third
reservation exists, and no charge is recorded for either. Moving
it instead to the free 03-24..03-26 confirms quoted 50.00, and
checkout plus return charge that 50.00 exactly once.

Case 7 (restore must not rewind live money silently): after the
return, 50.00 is due and 100.00 held; a screen backup is taken,
then the 50.00 is paid and the 100.00 refunded live (0.00 / 0.00).
Restoring the backup over the live file without ticking overwrite
must refuse and leave the live 0.00 / 0.00 standing. Restoring it
to a new file brings back exactly 50.00 due and 100.00 held, which
then settle and refund once there, never twice.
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


def _book(screen: Screen, customer: str, starts_on: str, ends_on: str) -> str:
    assert_ok(
        screen.post(
            "/booking",
            {
                "customer_code": customer,
                "asset_codes": "DRILL-1",
                "starts_on": starts_on,
                "ends_on": ends_on,
            },
        )
    )
    reservation_id = int(rows(screen.db_path, "SELECT MAX(id) FROM reservations")[0][0])
    return f"/reservations/{reservation_id}"


def _due(screen: Screen, base: str) -> str:
    match = re.search(r"Balance due ([^<]+)", screen.get(f"{base}/invoice").text)
    assert match is not None
    return match.group(1)


def _hire_and_return(screen: Screen, base: str) -> None:
    assert_ok(screen.post(f"{base}/checkout", {"deposit_held": "100.00", "at": "2026-03-10T09:00"}))
    assert_ok(screen.post(f"{base}/return", {"at": "2026-03-12T09:00", "damage": "0.00"}))


def test_case6_case_variant_code_opens_no_second_account(tmp_path: Path) -> None:
    screen = _shop(tmp_path)
    base = _book(screen, "CUST-1", "2026-03-10", "2026-03-12")
    _hire_and_return(screen, base)
    assert _due(screen, base) == "50.00 EGP"
    assert_ok(screen.post("/customers/CUST-1/block", {}))

    refused = assert_refused(
        screen.post(
            "/customer",
            {
                "code": "cust-1",
                "name": "Harbor Build Ltd",
                "contact": "",
                "credit_limit": "10000.00",
            },
        )
    )
    assert "CUST-1" in refused.text
    assert rows(screen.db_path, "SELECT code, blocked FROM customers") == [("CUST-1", 1)]

    refused_asset = assert_refused(
        screen.post(
            "/asset",
            {
                "code": "drill-1",
                "name": "Rotary drill",
                "category_code": "TOOLS",
                "depot_code": "MAIN",
                "daily_rate": "25.00",
                "deposit": "100.00",
                "replacement": "450.00",
            },
        )
    )
    assert "DRILL-1" in refused_asset.text
    assert rows(screen.db_path, "SELECT code FROM assets") == [("DRILL-1",)]

    # No booking is taken under the variant spelling either.
    assert_refused(
        screen.post(
            "/booking",
            {
                "customer_code": "cust-1",
                "asset_codes": "DRILL-1",
                "starts_on": "2026-03-20",
                "ends_on": "2026-03-22",
            },
        )
    )
    assert rows(screen.db_path, "SELECT COUNT(*) FROM reservations") == [(1,)]
    assert _due(screen, base) == "50.00 EGP"

    assert_ok(screen.post("/customers/CUST-1/unblock", {}))
    assert_ok(screen.post(f"{base}/pay", {"amount": "50.00", "method": "cash"}))
    assert_ok(screen.post(f"{base}/refund-deposit", {"amount": "100.00", "method": "cash"}))
    assert _due(screen, base) == "0.00 EGP"


def test_case5_move_onto_occupied_days_refuses_whole(tmp_path: Path) -> None:
    screen = _shop(tmp_path)
    assert_ok(
        screen.post(
            "/customer",
            {"code": "CUST-2", "name": "Second Hire", "contact": "", "credit_limit": "300.00"},
        )
    )
    first = _book(screen, "CUST-1", "2026-03-10", "2026-03-12")
    _book(screen, "CUST-2", "2026-03-20", "2026-03-22")

    assert_refused(
        screen.post(f"{first}/modify", {"starts_on": "2026-03-20", "ends_on": "2026-03-22"})
    )
    assert rows(
        screen.db_path, "SELECT id, status, quoted_cents FROM reservations ORDER BY id"
    ) == [(1, "confirmed", 5000), (2, "confirmed", 5000)]
    assert rows(screen.db_path, "SELECT COUNT(*) FROM charges") == [(0,)]

    assert_ok(screen.post(f"{first}/modify", {"starts_on": "2026-03-24", "ends_on": "2026-03-26"}))
    assert rows(
        screen.db_path, "SELECT id, status, quoted_cents FROM reservations ORDER BY id"
    ) == [(1, "cancelled", 5000), (2, "confirmed", 5000), (3, "confirmed", 5000)]
    moved = "/reservations/3"
    assert_ok(
        screen.post(f"{moved}/checkout", {"deposit_held": "100.00", "at": "2026-03-24T09:00"})
    )
    assert_ok(screen.post(f"{moved}/return", {"at": "2026-03-26T09:00", "damage": "0.00"}))
    assert rows(screen.db_path, "SELECT kind, amount_cents FROM charges") == [("rental", 5000)]
    assert _due(screen, moved) == "50.00 EGP"


def test_case7_restore_over_live_refuses_without_overwrite(tmp_path: Path) -> None:
    screen = _shop(tmp_path)
    base = _book(screen, "CUST-1", "2026-03-10", "2026-03-12")
    _hire_and_return(screen, base)
    assert _due(screen, base) == "50.00 EGP"

    backup = tmp_path / "backup.db"
    assert_ok(screen.post("/backup", {"destination": str(backup)}))
    assert_ok(screen.post(f"{base}/pay", {"amount": "50.00", "method": "cash"}))
    assert_ok(screen.post(f"{base}/refund-deposit", {"amount": "100.00", "method": "cash"}))
    assert _due(screen, base) == "0.00 EGP"

    assert_refused(
        screen.post("/restore", {"source": str(backup), "destination": str(screen.db_path)})
    )
    assert _due(screen, base) == "0.00 EGP"
    assert rows(
        screen.db_path,
        "SELECT kind, SUM(amount_cents) FROM payments GROUP BY kind ORDER BY kind",
    ) == [("deposit", 10000), ("payment", 5000), ("refund", 10000)]

    restored_path = tmp_path / "restored.db"
    assert_ok(
        screen.post(
            "/restore",
            {"source": str(backup), "destination": str(restored_path), "overwrite": "true"},
        )
    )
    restored = Screen(restored_path)
    assert _due(restored, base) == "50.00 EGP"
    assert_ok(restored.post(f"{base}/pay", {"amount": "50.00", "method": "cash"}))
    refund_fields = form_fields(restored.get().text, f"{base}/refund-deposit")
    refund_fields.update({"amount": "100.00", "method": "cash"})
    assert_ok(restored.submit(f"{base}/refund-deposit", refund_fields))
    assert_refused(restored.submit(f"{base}/refund-deposit", refund_fields))
    assert _due(restored, base) == "0.00 EGP"
    assert rows(
        restored_path,
        "SELECT kind, SUM(amount_cents) FROM payments GROUP BY kind ORDER BY kind",
    ) == [("deposit", 10000), ("payment", 5000), ("refund", 10000)]
