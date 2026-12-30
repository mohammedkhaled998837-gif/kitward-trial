"""Billing edge cases through the CLI: grace boundaries and ledger caps.

Every figure is exact cents. The grace tests pin the two-hour boundary
to the second on both the quote side and the late-return side; the cap
tests prove refusals write nothing and that exact-cap movements settle
to precisely zero.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import cli_ok, create_reservation_cli, run_cli_json, seed_cli, write_json_file


def test_grace_boundary_to_the_second(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "kitward.db")
    seed_cli(db, capsys)

    # 26 hours bills one day; one second more bills two.
    quote = cli_ok(
        db,
        capsys,
        "reservation",
        "quote",
        "--customer",
        "CUST-1",
        "--from",
        "2026-02-02T09:00:00Z",
        "--to",
        "2026-02-03T11:00:00Z",
        "--asset",
        "DRILL-1",
    )
    assert quote["quoted_cents"] == 2_500
    quote = cli_ok(
        db,
        capsys,
        "reservation",
        "quote",
        "--customer",
        "CUST-1",
        "--from",
        "2026-02-02T09:00:00Z",
        "--to",
        "2026-02-03T11:00:01Z",
        "--asset",
        "DRILL-1",
    )
    assert quote["quoted_cents"] == 5_000

    # Returned exactly at due + 2h: no late charge.
    reservation = create_reservation_cli(
        db, capsys, "CUST-1", "2026-02-02T09:00:00Z", "2026-02-03T09:00:00Z", "DRILL-1"
    )
    cli_ok(db, capsys, "reservation", "confirm", str(reservation["id"]))
    rental = cli_ok(
        db,
        capsys,
        "rental",
        "checkout",
        str(reservation["id"]),
        "--at",
        "2026-02-02T09:00:00Z",
        "--deposit-held",
        "100.00",
    )
    returned = cli_ok(
        db, capsys, "rental", "return", str(rental["id"]), "--at", "2026-02-03T11:00:00Z"
    )
    assert returned["late_days"] == 0
    statement = cli_ok(db, capsys, "rental", "show", str(rental["id"]))
    assert statement["charges_cents"] == 2_500
    # Returned kit sits in turnaround until marked ready; the next
    # hire cannot confirm or check out before that (README depot control).
    cli_ok(db, capsys, "turnaround", "ready", "DRILL-1", "--at", "2026-02-03T12:00:00Z")

    # One second past the grace on the next hire: one late day.
    reservation = create_reservation_cli(
        db, capsys, "CUST-1", "2026-02-09T09:00:00Z", "2026-02-10T09:00:00Z", "DRILL-1"
    )
    cli_ok(db, capsys, "reservation", "confirm", str(reservation["id"]))
    rental = cli_ok(
        db,
        capsys,
        "rental",
        "checkout",
        str(reservation["id"]),
        "--at",
        "2026-02-09T09:00:00Z",
        "--deposit-held",
        "100.00",
    )
    returned = cli_ok(
        db, capsys, "rental", "return", str(rental["id"]), "--at", "2026-02-10T11:00:01Z"
    )
    assert returned["late_days"] == 1
    statement = cli_ok(db, capsys, "rental", "show", str(rental["id"]))
    assert statement["charges_cents"] == 5_000


def test_ledger_caps_refuse_and_exact_caps_settle(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")
    seed_cli(db, capsys)
    reservation = create_reservation_cli(
        db, capsys, "CUST-1", "2026-02-02T09:00:00Z", "2026-02-03T09:00:00Z", "DRILL-1"
    )
    cli_ok(db, capsys, "reservation", "confirm", str(reservation["id"]))
    rental = cli_ok(
        db,
        capsys,
        "rental",
        "checkout",
        str(reservation["id"]),
        "--at",
        "2026-02-02T09:00:00Z",
        "--deposit-held",
        "100.00",
    )
    cli_ok(db, capsys, "rental", "return", str(rental["id"]), "--at", "2026-02-03T09:00:00Z")
    rental_id = str(rental["id"])

    # Writeoff above the 25.00 owed is refused and writes nothing.
    code, document = run_cli_json(
        db,
        capsys,
        "rental",
        "pay",
        "--customer",
        "CUST-1",
        "--amount",
        "25.01",
        "--kind",
        "writeoff",
        "--rental",
        rental_id,
    )
    assert code == 1
    assert document["error"] == "writeoff_exceeds_balance"
    balance = cli_ok(db, capsys, "customer", "balance", "CUST-1")
    assert balance["balance_cents"] == 2_500

    # Pay in full, then a refund above net cash received is refused.
    cli_ok(
        db,
        capsys,
        "rental",
        "pay",
        "--customer",
        "CUST-1",
        "--amount",
        "25.00",
        "--rental",
        rental_id,
        "--method",
        "card",
    )
    code, document = run_cli_json(
        db,
        capsys,
        "rental",
        "pay",
        "--customer",
        "CUST-1",
        "--amount",
        "25.01",
        "--kind",
        "refund",
        "--rental",
        rental_id,
    )
    assert code == 1
    assert document["error"] == "refund_exceeds_payments"

    # Deposit refund above the 100.00 held is refused; exact refund works
    # and custody movement leaves the settled balance at exactly zero.
    code, document = run_cli_json(
        db, capsys, "rental", "refund-deposit", rental_id, "--amount", "100.01"
    )
    assert code == 1
    assert document["error"] == "deposit_exceeded"
    cli_ok(db, capsys, "rental", "refund-deposit", rental_id, "--amount", "100.00")
    statement = cli_ok(db, capsys, "rental", "show", rental_id)
    assert statement["balance_cents"] == 0
    assert statement["deposit_refunded_cents"] == 10_000


def test_plan_remainder_and_negative_invoice(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")
    seed_cli(db, capsys)
    reservation = create_reservation_cli(
        db, capsys, "CUST-1", "2026-02-02T09:00:00Z", "2026-02-03T09:00:00Z", "DRILL-1"
    )
    cli_ok(db, capsys, "reservation", "confirm", str(reservation["id"]))
    rental = cli_ok(
        db,
        capsys,
        "rental",
        "checkout",
        str(reservation["id"]),
        "--at",
        "2026-02-02T09:00:00Z",
        "--deposit-held",
        "0",
    )
    cli_ok(db, capsys, "rental", "return", str(rental["id"]), "--at", "2026-02-03T09:00:00Z")
    rental_id = str(rental["id"])
    cli_ok(
        db,
        capsys,
        "rental",
        "charge",
        rental_id,
        "--kind",
        "other",
        "--amount",
        "75.01",
        "--note",
        "Agreed extra",
    )

    # 100.01 over three instalments: remainder cents to the earliest.
    plan = cli_ok(
        db,
        capsys,
        "payment-plan",
        "create",
        "--customer",
        "CUST-1",
        "--instalments",
        "3",
        "--first-due",
        "2026-03-01T09:00:00Z",
        "--interval-days",
        "30",
    )
    amounts = [entry["amount_cents"] for entry in plan["schedule"]]
    assert amounts == [3_334, 3_334, 3_333]
    assert sum(amounts) == 10_001

    schedule_file = write_json_file(tmp_path / "plan.json", plan["schedule"])
    code, status = run_cli_json(
        db,
        capsys,
        "payment-plan",
        "status",
        "--customer",
        "CUST-1",
        "--schedule",
        schedule_file,
        "--as-of",
        "2026-03-02T09:00:00Z",
    )
    assert code == 1
    assert status["arrears_cents"] == 3_334

    # A goodwill adjustment outweighing charges: invoice tax floors at 0.
    cli_ok(
        db,
        capsys,
        "rental",
        "charge",
        rental_id,
        "--kind",
        "other",
        "--amount",
        "-200.00",
        "--note",
        "Goodwill",
    )
    invoice = cli_ok(db, capsys, "invoice", "show", rental_id, "--tax-percent", "10")
    assert invoice["subtotal_cents"] == -9_999
    assert invoice["tax_cents"] == 0
    assert invoice["total_cents"] == -9_999
