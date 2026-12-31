"""Billing edge cases through the CLI: grace boundaries and ledger caps.

Every figure is exact cents. The grace tests pin the two-hour boundary
to the second on both the quote side and the late-return side; the cap
tests prove refusals write nothing and that exact-cap movements settle
to precisely zero.
"""

from __future__ import annotations

from pathlib import Path

from conftest import (
    Capsys,
    charge_rental_cli,
    checkout_cli,
    confirm_reservation_cli,
    create_payment_plan_cli,
    create_reservation_cli,
    customer_balance_cli,
    pay_rental_cli,
    quote_reservation_cli,
    refund_deposit_cli,
    return_rental_cli,
    run_cli_json,
    seed_cli,
    show_invoice_cli,
    show_rental_cli,
    turnaround_ready_cli,
    write_json_file,
)


def test_grace_boundary_to_the_second(db: str, capsys: Capsys) -> None:
    seed_cli(db, capsys)

    # 26 hours bills one day; one second more bills two.
    quote = quote_reservation_cli(
        db,
        capsys,
        "CUST-1",
        "2026-02-02T09:00:00Z",
        "2026-02-03T11:00:00Z",
        "DRILL-1",
        ok_only=True,
    )
    assert quote["quoted_cents"] == 2_500
    quote = quote_reservation_cli(
        db,
        capsys,
        "CUST-1",
        "2026-02-02T09:00:00Z",
        "2026-02-03T11:00:01Z",
        "DRILL-1",
        ok_only=True,
    )
    assert quote["quoted_cents"] == 5_000

    # Returned exactly at due + 2h: no late charge.
    reservation = create_reservation_cli(
        db, capsys, "CUST-1", "2026-02-02T09:00:00Z", "2026-02-03T09:00:00Z", "DRILL-1"
    )
    confirm_reservation_cli(db, capsys, str(reservation["id"]))
    rental = checkout_cli(
        db, capsys, str(reservation["id"]), at="2026-02-02T09:00:00Z", deposit_held="100.00"
    )
    returned = return_rental_cli(db, capsys, str(rental["id"]), at="2026-02-03T11:00:00Z")
    assert returned["late_days"] == 0
    statement = show_rental_cli(db, capsys, str(rental["id"]))
    assert statement["charges_cents"] == 2_500
    # Returned kit sits in turnaround until marked ready; the next
    # hire cannot confirm or check out before that (README depot control).
    turnaround_ready_cli(db, capsys, "DRILL-1", at="2026-02-03T12:00:00Z")

    # One second past the grace on the next hire: one late day.
    reservation = create_reservation_cli(
        db, capsys, "CUST-1", "2026-02-09T09:00:00Z", "2026-02-10T09:00:00Z", "DRILL-1"
    )
    confirm_reservation_cli(db, capsys, str(reservation["id"]))
    rental = checkout_cli(
        db, capsys, str(reservation["id"]), at="2026-02-09T09:00:00Z", deposit_held="100.00"
    )
    returned = return_rental_cli(db, capsys, str(rental["id"]), at="2026-02-10T11:00:01Z")
    assert returned["late_days"] == 1
    statement = show_rental_cli(db, capsys, str(rental["id"]))
    assert statement["charges_cents"] == 5_000


def test_ledger_caps_refuse_and_exact_caps_settle(db: str, capsys: Capsys) -> None:
    seed_cli(db, capsys)
    reservation = create_reservation_cli(
        db, capsys, "CUST-1", "2026-02-02T09:00:00Z", "2026-02-03T09:00:00Z", "DRILL-1"
    )
    confirm_reservation_cli(db, capsys, str(reservation["id"]))
    rental = checkout_cli(
        db, capsys, str(reservation["id"]), at="2026-02-02T09:00:00Z", deposit_held="100.00"
    )
    return_rental_cli(db, capsys, str(rental["id"]), at="2026-02-03T09:00:00Z")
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
    balance = customer_balance_cli(db, capsys, "CUST-1")
    assert balance["balance_cents"] == 2_500

    # Pay in full, then a refund above net cash received is refused.
    pay_rental_cli(db, capsys, "CUST-1", rental_id, "25.00", "card")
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
    refund_deposit_cli(db, capsys, rental_id, "100.00")
    statement = show_rental_cli(db, capsys, rental_id)
    assert statement["balance_cents"] == 0
    assert statement["deposit_refunded_cents"] == 10_000


def test_plan_remainder_and_negative_invoice(tmp_path: Path, capsys: Capsys) -> None:
    db = str(tmp_path / "kitward.db")
    seed_cli(db, capsys)
    reservation = create_reservation_cli(
        db, capsys, "CUST-1", "2026-02-02T09:00:00Z", "2026-02-03T09:00:00Z", "DRILL-1"
    )
    confirm_reservation_cli(db, capsys, str(reservation["id"]))
    rental = checkout_cli(
        db, capsys, str(reservation["id"]), at="2026-02-02T09:00:00Z", deposit_held="0"
    )
    return_rental_cli(db, capsys, str(rental["id"]), at="2026-02-03T09:00:00Z")
    rental_id = str(rental["id"])
    charge_rental_cli(db, capsys, rental_id, "other", "75.01", note="Agreed extra")

    # 100.01 over three instalments: remainder cents to the earliest.
    plan = create_payment_plan_cli(
        db, capsys, "CUST-1", instalments="3", first_due="2026-03-01T09:00:00Z", interval_days="30"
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

    # A goodwill adjustment outweighing charges, entered untaxed: the
    # 25.00 rent stays in the tax base, so tax is 2.50 on it.
    charge_rental_cli(db, capsys, rental_id, "other", "-200.00", note="Goodwill")
    invoice = show_invoice_cli(db, capsys, rental_id, tax_percent="10")
    assert invoice["subtotal_cents"] == -9_999
    assert invoice["tax_cents"] == 250
    assert invoice["total_cents"] == -9_749

    # The same goodwill re-entered taxed carries its tax with it:
    # the base goes negative and invoice tax floors at 0.
    charge_rental_cli(db, capsys, rental_id, "other", "200.00", note="Goodwill re-entered")
    charge_rental_cli(db, capsys, rental_id, "other", "-200.00", note="Goodwill", taxed="yes")
    invoice = show_invoice_cli(db, capsys, rental_id, tax_percent="10")
    assert invoice["subtotal_cents"] == -9_999
    assert invoice["tax_cents"] == 0
    assert invoice["total_cents"] == -9_999
