"""Non-author review of the deposit-method payment cap (a8f157c5).

Hand arithmetic, worked before running anything. Tax is 0%.

CUST-1 rents DRILL-1 at 25.00 a day for 2 days (50.00) and returns it
with 30.00 of damage: charges 80.00, deposit held 100.00.

- Pay 50.00 by method " Deposit " (spelling and spaces must not dodge
  the cap or the applied count): due 30.00, custody remaining 50.00.
- Refund 51.00 of deposit is refused; refund 50.00 leaves remaining
  0.00, so applied 50.00 + refunded 50.00 = the 100.00 held, once.
- Correct the 50.00 payment: due is 80.00 again and the applied part
  returns to custody, so remaining is 100.00 - 50.00 refunded = 50.00.
- Pay 51.00 by deposit is refused naming the 50.00 still held; pay
  50.00 leaves due 30.00 and remaining 0.00, and refunding 1.00 more
  deposit is refused.
- From the CLI, a deposit payment with no rental named is refused,
  and one naming CUST-1's rental for CUST-2 is refused; zero rows.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from kitward.cli import main as cli_main
from test_webui import (
    add_registry,
    assert_ok,
    assert_refused,
    form_fields,
    import_customers,
    make_screen,
    rows,
)


def test_deposit_cap_review_correction_refund_and_other_customer(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    screen = make_screen(tmp_path)
    add_registry(screen)
    import_customers(
        screen,
        b"code,name,contact,credit_limit\n"
        b"CUST-1,Harbor Build Ltd,ops@harborbuild.example,500.00\n"
        b"CUST-2,Delta Fitout,crew@deltafitout.example,500.00\n",
    )
    assert_ok(
        screen.post(
            "/booking",
            {
                "customer_code": "CUST-1",
                "asset_codes": "DRILL-1",
                "starts_on": "2026-12-20",
                "ends_on": "2026-12-22",
            },
        )
    )
    first = rows(screen.db_path, "SELECT id FROM reservations ORDER BY id")[0][0]
    base = f"/reservations/{first}"
    assert_ok(screen.post(f"{base}/checkout", {"deposit_held": "100.00", "at": "2026-12-20T09:00"}))
    assert_ok(
        screen.post(
            f"{base}/return", {"at": "2026-12-22T09:00", "damage": "30.00", "cleaning": "0.00"}
        )
    )
    assert rows(screen.db_path, "SELECT SUM(amount_cents) FROM charges") == [(8000,)]

    # Partial settlement from custody, method spelled with case/spaces.
    assert_ok(screen.post(f"{base}/pay", {"amount": "50.00", "method": " Deposit "}))
    home = screen.get()
    assert "balance due including tax 30.00 EGP" in home.text
    assert (
        "Deposit held 100.00 EGP, refunded 0.00 EGP, "
        "applied to balance 50.00 EGP, remaining 50.00 EGP" in home.text
    )

    # Refund after applying: only the 50.00 still in custody may leave.
    refused = assert_refused(
        screen.post(f"{base}/refund-deposit", {"amount": "51.00", "method": "cash"})
    )
    assert "50.00" in refused.text
    assert_ok(screen.post(f"{base}/refund-deposit", {"amount": "50.00", "method": "cash"}))
    home = screen.get()
    assert "refunded 50.00 EGP" in home.text
    assert "remaining 0.00 EGP" in home.text

    # Correcting the deposit payment returns it to custody: due 80.00,
    # remaining 50.00 (100.00 held less the 50.00 already handed back).
    assert_ok(screen.post(f"{base}/correct-payment", {"amount": "50.00"}))
    home = screen.get()
    assert "balance due including tax 80.00 EGP" in home.text
    assert "remaining 50.00 EGP" in home.text

    # The cap reads the corrected position: 51.00 refused, 50.00 settles.
    refused = assert_refused(screen.post(f"{base}/pay", {"amount": "51.00", "method": "deposit"}))
    assert "51.00" in refused.text
    assert "50.00" in refused.text
    assert_ok(screen.post(f"{base}/pay", {"amount": "50.00", "method": "deposit"}))
    home = screen.get()
    assert "balance due including tax 30.00 EGP" in home.text
    assert "applied to balance 50.00 EGP, remaining 0.00 EGP" in home.text
    token = form_fields(home.text, f"{base}/pay")["token"]
    refused = assert_refused(
        screen.submit(
            f"{base}/refund-deposit", {"token": token, "amount": "1.00", "method": "cash"}
        )
    )
    assert "0.00" in refused.text

    # CLI: no rental named, and another customer's rental, both refused
    # with zero payment rows added.
    before = rows(screen.db_path, "SELECT COUNT(*) FROM payments")[0][0]
    db = str(screen.db_path)
    assert (
        cli_main(
            [
                "--db",
                db,
                "--actor",
                "reviewer",
                "rental",
                "pay",
                "--customer",
                "CUST-1",
                "--amount",
                "1.00",
                "--method",
                "deposit",
            ]
        )
        != 0
    )
    assert "deposit" in capsys.readouterr().err
    assert (
        cli_main(
            [
                "--db",
                db,
                "--actor",
                "reviewer",
                "rental",
                "pay",
                "--customer",
                "CUST-2",
                "--rental",
                "1",
                "--amount",
                "1.00",
                "--method",
                "deposit",
            ]
        )
        != 0
    )
    assert rows(screen.db_path, "SELECT COUNT(*) FROM payments")[0][0] == before
