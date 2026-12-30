"""End-to-end operator scenarios through the real CLI entry point.

Unlike the module tests, nothing here calls a domain function: every
step goes through ``kitward.cli.main`` with ``--json``, exactly as a
script driving the installed command would, and asserts on the exit
status and the JSON document. The week-in-the-life scenario pins the
money arithmetic across the whole flow -- quote, booking, checkout,
delivery, late return, damage claim, invoice, payment, deposit refund,
reports, doctor, backup and restore -- so a change in any one module
that breaks the composed behaviour fails here even if its own unit
tests still pass.

There is no rental-extension command, so the hire that runs long is
modelled the way the product models it: the equipment comes back late
and the late days bill at the daily rate after the two-hour grace.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import (
    balances_row_cli,
    charges_by_kind,
    checkout_cli,
    claim_summary_cli,
    confirm_reservation_cli,
    confirm_reservation_result_cli,
    create_reservation_cli,
    customer_balance_cli,
    deliver_rental_cli,
    doctor_report_cli,
    import_customers_cli,
    outstanding_balances_cli,
    pay_rental_cli,
    quote_reservation_cli,
    refund_deposit_cli,
    return_rental_cli,
    revenue_report_cli,
    rows_by_code,
    seed_cli,
    settle_damage_claim_cli,
    show_invoice_cli,
    show_rental_cli,
    totals_by_kind,
    utilization_report_cli,
    write_json_file,
)
from conftest import cli_ok as ok

# Monday 2026-02-02, the shared window anchor used across the suite.
MONDAY = "2026-02-02T09:00:00Z"
THURSDAY = "2026-02-05T09:00:00Z"  # three billable days after MONDAY


def seed(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    """One depot, two assets and a customer, created through the CLI.

    GEN-1 at 100.00/day with a 500.00 deposit, DRILL-1 at 40.00/day
    with a 200.00 deposit: together 140.00/day and 700.00 of deposit.
    """
    seed_cli(
        db,
        capsys,
        category=("PLANT", "Plant"),
        assets=(
            ("GEN-1", "Generator", "100.00", "500.00", "4000.00"),
            ("DRILL-1", "Rotary drill", "40.00", "200.00", "900.00"),
        ),
        customer=("ACME", "Acme Builders"),
        credit_limit="5000.00",
    )


def test_week_in_the_life(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "kitward.db")
    seed(db, capsys)

    # --- Quote: three days of both assets, priced but holding nothing.
    code, quote = quote_reservation_cli(
        db, capsys, "ACME", MONDAY, THURSDAY, "GEN-1", "DRILL-1", at="2026-01-30T09:00:00Z"
    )
    assert code == 0
    assert quote["days"] == 3
    assert quote["quoted_cents"] == 42_000  # 3 * (100.00 + 40.00)
    assert quote["deposit_cents"] == 70_000
    assert quote["upfront_cents"] == 112_000
    assert quote["bookable"] is True
    assert quote["available"] is True
    assert quote["valid_until"] is None  # no validity period entered
    # Quoting wrote nothing: there is still no reservation to list.
    assert ok(db, capsys, "reservation", "list") == []

    # --- Book the quoted window and confirm it.
    reservation = create_reservation_cli(db, capsys, "ACME", MONDAY, THURSDAY, "GEN-1", "DRILL-1")
    assert reservation["status"] == "draft"
    assert reservation["quoted_cents"] == quote["quoted_cents"]
    assert reservation["deposit_cents"] == quote["deposit_cents"]
    reservation_id = str(reservation["id"])
    confirmed = confirm_reservation_cli(db, capsys, reservation_id)
    assert confirmed["status"] == "confirmed"

    # --- Checkout on Monday morning, full deposit held.
    rental = checkout_cli(db, capsys, reservation_id, at=MONDAY, deposit_held="700.00")
    assert rental["status"] == "out"
    assert rental["due_at"] == THURSDAY
    assert rental["deposit_held_cents"] == 70_000
    rental_id = str(rental["id"])

    # --- Delivery to site the same morning, fee charged at scheduling.
    job, dispatched, completed = deliver_rental_cli(
        db,
        capsys,
        rental_id,
        address="14 Quarry Road",
        at="2026-02-02T10:00:00Z",
        fee="25.00",
        completed_at="2026-02-02T11:30:00Z",
    )
    assert job["status"] == "scheduled"
    assert job["fee_cents"] == 2_500
    assert job["charge"]["kind"] == "delivery"
    assert job["charge"]["amount_cents"] == 2_500
    assert dispatched["status"] == "en_route"
    assert completed["status"] == "done"
    assert completed["completed_at"] == "2026-02-02T11:30:00Z"
    manifest = ok(db, capsys, "delivery", "manifest", "2026-02-02")
    assert manifest["by_status"]["done"]["count"] == 1
    assert manifest["net_fee_cents"] == 2_500

    # --- Return Friday lunchtime: 27 hours past the Thursday due
    # instant is two late days after the two-hour grace, plus damage
    # and cleaning found at the counter.
    returned = return_rental_cli(
        db, capsys, rental_id, at="2026-02-06T12:00:00Z", damage="120.00", cleaning="15.00"
    )
    assert returned["status"] == "returned"
    statement = show_rental_cli(db, capsys, rental_id)
    assert charges_by_kind(statement["charges"]) == {
        "rental": 42_000,
        "delivery": 2_500,
        "late": 28_000,  # two late days at 140.00
        "damage": 12_000,
        "cleaning": 1_500,
    }
    assert statement["charges_cents"] == 86_000
    assert statement["balance_cents"] == 86_000
    assert statement["deposit_held_cents"] == 70_000

    # --- The damage goes to the insurer; settlement credits the rental.
    claim, assessed, approved, settled = settle_damage_claim_cli(
        db,
        capsys,
        rental_id,
        "GEN-1",
        claimed="150.00",
        insurer="Acme Mutual",
        policy_ref="POL-9",
        assessed="90.00",
        settled_at="2026-02-07T09:00:00Z",
    )
    assert claim["status"] == "open"
    assert claim["claimed_cents"] == 15_000
    assert assessed["status"] == "assessed"
    assert assessed["assessed_cents"] == 9_000
    assert approved["status"] == "approved"
    assert settled["status"] == "settled"
    assert settled["settlement_charge"]["kind"] == "damage"
    assert settled["settlement_charge"]["amount_cents"] == -9_000
    summary = claim_summary_cli(db, capsys)
    assert summary["by_status"]["settled"]["count"] == 1
    assert summary["settled_cents"] == 9_000

    # --- Invoice at 10% tax. The tax lives on the document only; the
    # ledger balance underneath it is the net charges.
    # Payment terms have no default (invoices.py): the shop enters
    # them, so this invoice states 14 days explicitly instead of
    # expecting a due date from nowhere.
    invoice = ok(
        db,
        capsys,
        "invoice",
        "show",
        rental_id,
        "--tax-percent",
        "10",
        "--terms-days",
        "14",
        "--at",
        "2026-02-07T10:00:00Z",
    )
    assert invoice["invoice_number"] == "INV-2026-000001"
    assert invoice["subtotal_cents"] == 77_000  # 860.00 less the 90.00 credit
    assert invoice["adjustments_cents"] == -9_000
    assert invoice["tax_cents"] == 7_700
    assert invoice["total_cents"] == 84_700
    assert invoice["payments_applied_cents"] == 0
    assert invoice["balance_due_cents"] == 84_700
    assert invoice["ledger_balance_cents"] == 77_000
    assert invoice["due_date"] == "2026-02-19T09:00:00Z"  # due + the entered 14 days
    # Custody names the applied part too (invoices.py): nothing was
    # taken against the balance yet, so it reads 0, not absent.
    assert invoice["custody"] == {
        "deposit_held_cents": 70_000,
        "deposit_refunded_cents": 0,
        "deposit_applied_cents": 0,
        "deposit_remaining_cents": 70_000,
        "deposit_over_refunded_cents": 0,
    }
    lines = {line["kind"]: line["amount_cents"] for line in invoice["lines"]}
    assert lines["damage"] == 3_000  # 120.00 charged, 90.00 credited back
    assert lines["late"] == 28_000

    # --- The customer settles the ledger in full and gets the deposit
    # back. Handing custody money back never moves the balance.
    pay_rental_cli(db, capsys, "ACME", rental_id, "770.00", "transfer")
    assert customer_balance_cli(db, capsys, "ACME")["balance_cents"] == 0
    assert balances_row_cli(db, capsys, "ACME")["deposit_held_cents"] == 70_000
    refund_deposit_cli(db, capsys, rental_id, "700.00")
    assert customer_balance_cli(db, capsys, "ACME")["balance_cents"] == 0
    assert balances_row_cli(db, capsys, "ACME")["deposit_held_cents"] == 0
    # Rebuilt, the invoice shows the payment applied; only the
    # document-only tax remains as its balance due.
    invoice = show_invoice_cli(db, capsys, rental_id, tax_percent="10", at="2026-02-07T10:00:00Z")
    assert invoice["payments_applied_cents"] == 77_000
    assert invoice["balance_due_cents"] == 7_700
    assert invoice["ledger_balance_cents"] == 0
    assert invoice["custody"]["deposit_remaining_cents"] == 0

    # --- Reports over the week. Utilization is window-based; revenue
    # is charge-creation-based, so it is read over a wide window and
    # must reconcile to the net charges exactly.
    utilization = utilization_report_cli(db, capsys, MONDAY, "2026-02-09T09:00:00Z")
    by_code = rows_by_code(utilization)
    for code in ("GEN-1", "DRILL-1"):
        assert by_code[code]["booked_seconds"] == 3 * 24 * 3600
        assert by_code[code]["window_seconds"] == 7 * 24 * 3600
        assert by_code[code]["utilization_percent"] == 42.86
    revenue = revenue_report_cli(db, capsys, "2020-01-01T00:00:00Z", "2030-01-01T00:00:00Z")
    assert revenue["total_cents"] == 77_000
    assert revenue["charge_count"] == 6
    assert totals_by_kind(revenue["by_kind"]) == {
        "rental": 42_000,
        "delivery": 2_500,
        "late": 28_000,
        "damage": 3_000,
        "cleaning": 1_500,
    }
    assert sum(row["total_cents"] for row in revenue["by_depot"]) == 77_000
    assert outstanding_balances_cli(db, capsys) == []

    # --- Monday again: nothing needs the operator's attention.
    doctor = doctor_report_cli(db, capsys, at="2026-02-09T09:00:00Z")
    assert doctor["status"] == "ok"
    assert all(check["count"] == 0 for check in doctor["checks"])
    health = ok(db, capsys, "health")
    assert health["status"] == "ok"

    # --- The audit trail tells the rental's story in order.
    audit = ok(db, capsys, "audit", "list", "--entity", "rental", "--id", rental_id)
    actions = [row["action"] for row in audit]
    assert actions[0] == "rental.checkout"
    assert "rental.return" in actions
    assert actions[-1] == "rental.deposit_refund"
    assert all(row["actor"] == "tester" for row in audit)

    # --- Backup, restore elsewhere, and the restored database answers
    # the same questions.
    backup_path = tmp_path / "backup.db"
    backup = ok(db, capsys, "backup", str(backup_path))
    assert backup["bytes"] > 0
    restored_path = tmp_path / "restored.db"
    restored = ok(db, capsys, "restore", str(backup_path), str(restored_path))
    assert restored["schema_version"] >= 6
    restored_db = str(restored_path)
    assert customer_balance_cli(restored_db, capsys, "ACME")["balance_cents"] == 0
    assert balances_row_cli(restored_db, capsys, "ACME")["deposit_held_cents"] == 0
    statement = show_rental_cli(restored_db, capsys, rental_id)
    assert statement["charges_cents"] == 77_000
    assert statement["status"] == "returned"


def test_double_booking_and_blocked_customer_are_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")
    seed(db, capsys)
    ok(db, capsys, "customer", "add", "--code", "BETA", "--name", "Beta Hire")

    first = create_reservation_cli(db, capsys, "ACME", MONDAY, THURSDAY, "GEN-1")
    confirm_reservation_cli(db, capsys, str(first["id"]))

    # A competing draft is allowed to exist -- drafts hold nothing --
    # but confirming it over the confirmed booking is a conflict.
    second = create_reservation_cli(
        db, capsys, "BETA", "2026-02-03T09:00:00Z", "2026-02-06T09:00:00Z", "GEN-1"
    )
    code, error = confirm_reservation_result_cli(db, capsys, str(second["id"]))
    assert code == 1
    assert error["error"] == "booking_conflict"
    assert error["exit_status"] == 1
    # The refused draft is untouched and still cancellable.
    shown = ok(db, capsys, "reservation", "show", str(second["id"]))
    assert shown["status"] == "draft"
    cancelled = ok(db, capsys, "reservation", "cancel", str(second["id"]))
    assert cancelled["status"] == "cancelled"

    # A quote over the held window prices it but reports it unbookable,
    # which is a negative answer (exit 1), not an error document.
    code, quote = quote_reservation_cli(
        db, capsys, "BETA", MONDAY, THURSDAY, "GEN-1", at="2026-01-30T09:00:00Z"
    )
    assert code == 1
    assert quote["bookable"] is False
    assert quote["unavailable_asset_codes"] == ["GEN-1"]
    assert quote["quoted_cents"] == 30_000

    # Blocking a customer after the draft was made still stops the
    # confirmation; unblocking lets the same draft through.
    third = create_reservation_cli(
        db, capsys, "BETA", "2026-02-09T09:00:00Z", "2026-02-11T09:00:00Z", "DRILL-1"
    )
    ok(db, capsys, "customer", "block", "BETA")
    code, error = confirm_reservation_result_cli(db, capsys, str(third["id"]))
    assert code == 1
    assert error["error"] == "customer_blocked"
    ok(db, capsys, "customer", "unblock", "BETA")
    confirmed = confirm_reservation_cli(db, capsys, str(third["id"]))
    assert confirmed["status"] == "confirmed"


def test_corrupt_and_partial_imports(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "kitward.db")
    seed(db, capsys)

    # A file that is not JSON at all is unusable input: exit 2, typed
    # code, and nothing imported.
    corrupt = tmp_path / "customers.json"
    corrupt.write_text("{not json", encoding="utf-8")
    code, error = import_customers_cli(db, capsys, str(corrupt))
    assert code == 2
    assert error["error"] == "bad_import"
    assert error["exit_status"] == 2

    # A missing file is likewise exit 2, with its own code.
    code, error = import_customers_cli(db, capsys, str(tmp_path / "nope.json"))
    assert code == 2
    assert error["error"] == "bad_file"

    # One good row, one duplicate of an existing code, one row with an
    # unknown field: the good row commits, the bad rows are reported by
    # number, and the partial answer exits 1.
    # credit_limit_cents is explicit on every row: a missing credit
    # limit is refused by row, never guessed (README.md:293), so the
    # good row carries it and the bad rows fail for their own reasons.
    mixed = write_json_file(
        tmp_path / "mixed.json",
        [
            {"code": "GAMMA", "name": "Gamma Plant", "credit_limit_cents": 0},
            {"code": "ACME", "name": "Duplicate of the seeded customer", "credit_limit_cents": 0},
            {"code": "DELTA", "name": "Delta Hire", "credit_limit_cents": 0, "surprise": True},
        ],
    )
    code, result = import_customers_cli(db, capsys, mixed)
    assert code == 1
    assert result["imported"] == 1
    errors = {row["row"]: row["code"] for row in result["errors"]}
    assert errors == {2: "duplicate_code", 3: "unknown_field"}

    customers = ok(db, capsys, "customer", "list")
    codes = {row["code"] for row in customers}
    assert codes == {"ACME", "GAMMA"}  # DELTA never landed
