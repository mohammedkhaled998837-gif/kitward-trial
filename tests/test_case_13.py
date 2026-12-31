"""Case 13: quantity correction after the invoice was sent and paid.

Hand numbers (cents): March hire is 2 days at 500.00 = 100000, invoiced
2026-03-12 and paid in full 2026-03-20, so March closes at 0. On
2026-04-05 the quantity turns out to be 1.6 days at the workday's own
500.00 rate: 80000, a difference of -20000 dated in April, refunded
20000. A second correction on 2026-04-10 puts the quantity at 1.5
days: 75000, only the new difference -5000 dated in April, refunded
5000. The closed March month never changes; April shows only
-20000, +20000, -5000, +5000 and closes at 0. There is no paid party
in Kitward (no worker/supplier/owner payout ledger), so that half is
na and the invoice half is what is exercised.
"""

from __future__ import annotations

from conftest import Capsys, cli_ok, run_cli_json


def test_quantity_correction_after_paid_invoice(db: str, capsys: Capsys) -> None:
    def ok(*args: str) -> object:
        return cli_ok(db, capsys, *args)

    ok("init")
    ok("depot", "add", "--code", "MAIN", "--name", "Main")
    ok("category", "add", "--code", "TOOLS", "--name", "Tools")
    ok(
        "asset",
        "add",
        "--code",
        "A1",
        "--name",
        "A1",
        "--category",
        "TOOLS",
        "--depot",
        "MAIN",
        "--daily-rate",
        "500.00",
        "--deposit",
        "0",
        "--replacement",
        "1000.00",
    )
    ok("customer", "add", "--code", "CUST-1", "--name", "Case Thirteen")
    ok(
        "reservation",
        "create",
        "--customer",
        "CUST-1",
        "--from",
        "2026-03-10T09:00:00Z",
        "--to",
        "2026-03-12T09:00:00Z",
        "--asset",
        "A1",
    )
    ok("reservation", "confirm", "1")
    ok("rental", "checkout", "1", "--at", "2026-03-10T09:00:00Z", "--deposit-held", "0")
    ok("rental", "return", "1", "--at", "2026-03-12T09:00:00Z")

    invoice = ok("invoice", "show", "1", "--at", "2026-03-12T10:00:00Z")
    assert invoice["invoice_number"] == "INV-2026-000001"
    assert invoice["total_cents"] == 100000
    assert invoice["balance_due_cents"] == 100000
    ok(
        "rental",
        "pay",
        "--customer",
        "CUST-1",
        "--amount",
        "1000.00",
        "--rental",
        "1",
        "--method",
        "cash",
        "--at",
        "2026-03-20T09:00:00Z",
    )

    def statement(month: str, next_month: str) -> object:
        return ok(
            "report",
            "statement",
            "CUST-1",
            "--from",
            f"2026-{month}-01T00:00:00Z",
            "--to",
            f"2026-{next_month}-01T00:00:00Z",
        )

    march = statement("03", "04")
    assert [line["amount_cents"] for line in march["lines"]] == [100000, -100000]
    assert march["closing_balance_cents"] == 0

    # Refunding the difference before recording it is refused, and the
    # refusal names the blocker and the command that resolves it.
    code, refused = run_cli_json(
        db,
        capsys,
        "rental",
        "pay",
        "--customer",
        "CUST-1",
        "--amount",
        "200.00",
        "--kind",
        "refund",
        "--rental",
        "1",
        "--method",
        "cash",
        "--at",
        "2026-04-05T09:00:00Z",
    )
    assert code != 0
    assert "rental charge" in str(refused)

    # First correction: 2 days -> 1.6 days at 500.00, difference -200.00.
    ok(
        "rental",
        "charge",
        "1",
        "--kind",
        "rental",
        "--taxed",
        "yes",
        "--amount",
        "-200.00",
        "--at",
        "2026-04-05T09:00:00Z",
        "--note",
        "quantity correction: 2 days to 1.6 days at 500.00",
    )
    ok(
        "rental",
        "pay",
        "--customer",
        "CUST-1",
        "--amount",
        "200.00",
        "--kind",
        "refund",
        "--rental",
        "1",
        "--method",
        "cash",
        "--at",
        "2026-04-05T10:00:00Z",
    )
    # Second correction: 1.6 days -> 1.5 days, only the new -50.00.
    ok(
        "rental",
        "charge",
        "1",
        "--kind",
        "rental",
        "--taxed",
        "yes",
        "--amount",
        "-50.00",
        "--at",
        "2026-04-10T09:00:00Z",
        "--note",
        "quantity correction: 1.6 days to 1.5 days at 500.00",
    )
    ok(
        "rental",
        "pay",
        "--customer",
        "CUST-1",
        "--amount",
        "50.00",
        "--kind",
        "refund",
        "--rental",
        "1",
        "--method",
        "cash",
        "--at",
        "2026-04-10T10:00:00Z",
    )

    march_after = statement("03", "04")
    assert march_after == march
    april = statement("04", "05")
    assert april["opening_balance_cents"] == 0
    assert [line["balance_effect_cents"] for line in april["lines"]] == [
        -20000,
        20000,
        -5000,
        5000,
    ]
    assert april["closing_balance_cents"] == 0

    # A fresh April invoice reads the corrected quantity: 75000 total,
    # 100000 paid less 25000 refunded applied, nothing due. The March
    # statement above is the closed month and did not move.
    april_invoice = ok("invoice", "show", "1", "--at", "2026-04-10T11:00:00Z")
    assert april_invoice["total_cents"] == 75000
    assert april_invoice["payments_applied_cents"] == 75000
    assert april_invoice["balance_due_cents"] == 0
