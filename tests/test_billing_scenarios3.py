"""Third billing scenario suite, end to end through the CLI.

Three stories the earlier suites do not cover: the full pricing-rule
stack (weekend uplift, long-rental and customer discounts) with a
discount code previewed and applied beside it while late days still
bill the plain snapshotted rate; a payment plan that falls into
arrears, catches up and completes; and the profit waterfall agreeing
with rental profitability on one hire settled partly by writeoff.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import (
    cli_ok,
    customer_balance_cli,
    hire_cli,
    pay_rental_cli,
    refund_deposit_cli,
    return_rental_cli,
    run_cli_json,
    seed_cli,
    write_json_file,
)


def test_pricing_stack_discount_code_and_plain_late_rate(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")
    seed_cli(
        db,
        capsys,
        assets=(("GEN-1", "Generator", "100.00", "500.00", "5000.00"),),
    )

    # Friday 6 February to Monday 9 February: three billable days
    # whose blocks start Friday, Saturday and Sunday. Base 300.00,
    # weekend uplift 25% on two days = 50.00, subtotal 350.00; the
    # 10% long-rental discount takes 35.00, then the 10% customer
    # discount takes 31.50 of what remains: 283.50, not 280.00.
    reservation = cli_ok(
        db,
        capsys,
        "reservation",
        "create",
        "--customer",
        "CUST-1",
        "--from",
        "2026-02-06T09:00:00Z",
        "--to",
        "2026-02-09T09:00:00Z",
        "--asset",
        "GEN-1",
        "--weekend-uplift-percent",
        "25",
        "--long-rental-threshold-days",
        "3",
        "--long-rental-discount-percent",
        "10",
        "--customer-discount-percent",
        "10",
    )
    assert reservation["quoted_cents"] == 28_350
    assert reservation["deposit_cents"] == 50_000

    # A 10% code previews 28.35 off the ruled total. Applying it
    # records one use; it does not rewrite the reservation, so the
    # checkout below still charges the ruled 283.50.
    codes = write_json_file(
        tmp_path / "codes.json",
        {"SAVE10": {"percent": 10, "min_spend_cents": 5000, "max_uses": 5}},
    )
    preview = cli_ok(
        db,
        capsys,
        "discount-code",
        "preview",
        "SAVE10",
        "--codes-file",
        codes,
        "--quoted",
        "283.50",
    )
    assert preview["discount_cents"] == 2_835
    assert preview["total_cents"] == 25_515
    applied = cli_ok(
        db,
        capsys,
        "discount-code",
        "apply",
        "SAVE10",
        "--customer",
        "CUST-1",
        "--codes-file",
        codes,
        "--quoted",
        "283.50",
    )
    assert applied["discount_cents"] == 2_835
    usage = cli_ok(db, capsys, "discount-code", "usage", "--code", "SAVE10")
    assert len(usage) == 1
    assert usage[0]["customer_code"] == "CUST-1"
    assert usage[0]["quoted_cents"] == 28_350
    assert usage[0]["discount_cents"] == 2_835
    assert usage[0]["total_cents"] == 25_515

    cli_ok(db, capsys, "reservation", "confirm", str(reservation["id"]))
    rental = cli_ok(
        db,
        capsys,
        "rental",
        "checkout",
        str(reservation["id"]),
        "--at",
        "2026-02-06T09:00:00Z",
        "--deposit-held",
        "500.00",
    )
    rental_id = str(rental["id"])
    statement = cli_ok(db, capsys, "rental", "show", rental_id)
    assert statement["charges_cents"] == 28_350

    # Back Tuesday 10:00, 25 hours past due: one late day at the
    # plain snapshotted 100.00 rate, with no uplift or discount.
    returned = return_rental_cli(db, capsys, rental_id, at="2026-02-10T10:00:00Z")
    assert returned["late_days"] == 1
    statement = cli_ok(db, capsys, "rental", "show", rental_id)
    assert statement["charges_cents"] == 38_350
    by_kind = {}
    for charge in statement["charges"]:
        by_kind[charge["kind"]] = by_kind.get(charge["kind"], 0) + charge["amount_cents"]
    assert by_kind == {"rental": 28_350, "late": 10_000}

    pay_rental_cli(db, capsys, "CUST-1", rental_id, "383.50", "card")
    refund_deposit_cli(db, capsys, rental_id, "500.00")
    assert customer_balance_cli(db, capsys, "CUST-1")["balance_cents"] == 0


def test_payment_plan_arrears_catch_up_and_complete(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")
    seed_cli(db, capsys)
    _, rental_id = hire_cli(
        db,
        capsys,
        "CUST-1",
        "2026-02-02T09:00:00Z",
        "2026-02-04T09:00:00Z",
        "DRILL-1",
        deposit="100.00",
    )
    # Rental 50.00 plus 70.00 damage: a 120.00 balance to spread.
    return_rental_cli(db, capsys, str(rental_id), at="2026-02-04T09:00:00Z", damage="70.00")
    assert customer_balance_cli(db, capsys, "CUST-1")["balance_cents"] == 12_000

    plan = cli_ok(
        db,
        capsys,
        "payment-plan",
        "create",
        "--customer",
        "CUST-1",
        "--instalments",
        "4",
        "--first-due",
        "2027-01-01T09:00:00Z",
        "--interval-days",
        "30",
    )
    assert plan["total_cents"] == 12_000
    assert [entry["amount_cents"] for entry in plan["schedule"]] == [3_000] * 4
    schedule_file = write_json_file(tmp_path / "plan.json", plan["schedule"])

    def status(as_of: str) -> tuple[int, dict]:
        return run_cli_json(
            db,
            capsys,
            "payment-plan",
            "status",
            "--customer",
            "CUST-1",
            "--schedule",
            schedule_file,
            "--as-of",
            as_of,
        )

    # Two weeks after the first due date nothing is paid: in arrears
    # by exactly the first instalment, exit 1.
    code, document = status("2027-01-15T09:00:00Z")
    assert code == 1
    assert document["status"] == "in_arrears"
    assert document["due_cents"] == 3_000
    assert document["paid_cents"] == 0
    assert document["arrears_cents"] == 3_000
    assert document["remaining_cents"] == 12_000
    assert document["next_due"]["number"] == 1

    # Paying the first instalment catches the plan up at the same
    # instant; the balance falls by the same 30.00.
    cli_ok(
        db,
        capsys,
        "payment-plan",
        "pay",
        "--customer",
        "CUST-1",
        "--amount",
        "30.00",
        "--method",
        "card",
    )
    code, document = status("2027-01-15T09:00:00Z")
    assert code == 0
    assert document["status"] == "on_track"
    assert document["paid_cents"] == 3_000
    assert document["arrears_cents"] == 0
    assert document["balance_cents"] == 9_000
    assert document["next_due"]["number"] == 2

    # Settling the rest early completes the plan; the deposit refund
    # is custody and never counted as an instalment.
    cli_ok(
        db,
        capsys,
        "payment-plan",
        "pay",
        "--customer",
        "CUST-1",
        "--amount",
        "90.00",
        "--method",
        "card",
    )
    refund_deposit_cli(db, capsys, str(rental_id), "100.00")
    code, document = status("2027-01-15T09:00:00Z")
    assert code == 0
    assert document["status"] == "complete"
    assert document["paid_cents"] == 12_000
    assert document["remaining_cents"] == 0
    assert document["overpaid_cents"] == 0
    assert document["balance_cents"] == 0
    assert document["next_due"] is None


def test_profit_waterfall_and_rental_profitability_agree(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")
    # Replacement 3650.00 over a ten-year life is exactly 1.00 of
    # depreciation per hire day.
    seed_cli(
        db,
        capsys,
        assets=(("GEN-1", "Generator", "50.00", "100.00", "3650.00"),),
    )
    _, rental_id = hire_cli(
        db,
        capsys,
        "CUST-1",
        "2026-02-02T09:00:00Z",
        "2026-02-04T09:00:00Z",
        "GEN-1",
        deposit="100.00",
    )
    # Rental 100.00 plus 20.00 damage, less a 10.00 goodwill credit:
    # gross billed 120.00, credits 10.00, net revenue 110.00.
    return_rental_cli(db, capsys, str(rental_id), at="2026-02-04T09:00:00Z", damage="20.00")
    cli_ok(
        db,
        capsys,
        "rental",
        "charge",
        str(rental_id),
        "--kind",
        "other",
        "--amount",
        "-10.00",
        "--note",
        "Goodwill: late delivery by us",
    )
    pay_rental_cli(db, capsys, "CUST-1", str(rental_id), "100.00", "card")
    cli_ok(
        db,
        capsys,
        "rental",
        "pay",
        "--customer",
        "CUST-1",
        "--amount",
        "10.00",
        "--kind",
        "writeoff",
        "--rental",
        str(rental_id),
        "--note",
        "Uncollectable balance agreed",
    )
    refund_deposit_cli(db, capsys, str(rental_id), "100.00")
    assert customer_balance_cli(db, capsys, "CUST-1")["balance_cents"] == 0

    # A completed 30.00 service order starting after the hire.
    order = cli_ok(
        db,
        capsys,
        "maintenance",
        "schedule",
        "--asset",
        "GEN-1",
        "--kind",
        "service",
        "--from",
        "2026-02-05T09:00:00Z",
        "--to",
        "2026-02-06T09:00:00Z",
    )
    cli_ok(db, capsys, "maintenance", "start", str(order["id"]))
    cli_ok(db, capsys, "maintenance", "complete", str(order["id"]), "--cost", "30.00")

    # Charges stamp at recording time, so the waterfall window is
    # the whole of 2026; the maintenance order starts inside it too.
    waterfall = cli_ok(
        db,
        capsys,
        "report",
        "profit-waterfall",
        "--from",
        "2026-01-01T00:00:00Z",
        "--to",
        "2027-01-01T00:00:00Z",
    )
    totals = waterfall["totals"]
    assert waterfall["band"] == "profitable"
    assert totals["gross_billed_revenue_cents"] == 12_000
    assert totals["credits_cents"] == 1_000
    assert totals["net_revenue_cents"] == 11_000
    assert totals["maintenance_cost_cents"] == 3_000
    assert totals["gross_profit_cents"] == 8_000
    assert totals["writeoff_cents"] == 1_000
    assert totals["operating_profit_cents"] == 7_000
    assert totals["gross_margin_percent"] == 72.73
    assert totals["operating_margin_percent"] == 63.64
    steps = {step["step"]: step for step in waterfall["steps"]}
    assert steps["credits"]["amount_cents"] == -1_000
    assert steps["credits"]["cumulative_cents"] == 11_000
    assert steps["operating_profit"]["cumulative_cents"] == 7_000

    # The same hire as a February cohort: net 110.00 less 2.00 of
    # depreciation and the 10.00 writeoff is 98.00 of profit. The
    # 30.00 maintenance order hangs off the asset, not the hire, so
    # it is in the waterfall above and deliberately not here.
    profitability = cli_ok(
        db,
        capsys,
        "report",
        "rental-profitability",
        "--from",
        "2026-02-01T00:00:00Z",
        "--to",
        "2026-03-01T00:00:00Z",
    )
    totals = profitability["totals"]
    assert totals["rental_count"] == 1
    assert totals["gross_revenue_cents"] == 12_000
    assert totals["credits_cents"] == 1_000
    assert totals["net_revenue_cents"] == 11_000
    assert totals["depreciation_cents"] == 200
    assert totals["writeoff_cents"] == 1_000
    assert totals["direct_costs_cents"] == 1_200
    assert totals["profit_cents"] == 9_800
    assert totals["margin_percent"] == 89.09
    assert totals["collection_percent"] == 90.91
    assert totals["outstanding_cents"] == 0
    assert totals["deposit_outstanding_cents"] == 0
