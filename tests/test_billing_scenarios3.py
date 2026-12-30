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

from conftest import (
    Capsys,
    charge_rental_cli,
    checkout_cli,
    cli_ok,
    complete_maintenance_cli,
    confirm_reservation_cli,
    create_payment_plan_cli,
    create_reservation_cli,
    customer_balance_cli,
    hire_cli,
    pay_payment_plan_cli,
    pay_rental_cli,
    refund_deposit_cli,
    report_cli,
    return_rental_cli,
    run_cli_json,
    schedule_maintenance_cli,
    seed_cli,
    show_rental_cli,
    start_maintenance_cli,
    window_cli_args,
    write_json_file,
)


def test_pricing_stack_discount_code_and_plain_late_rate(tmp_path: Path, capsys: Capsys) -> None:
    db = str(tmp_path / "kitward.db")
    seed_cli(db, capsys, assets=(("GEN-1", "Generator", "100.00", "500.00", "5000.00"),))

    # Friday 6 February to Monday 9 February: three billable days
    # whose blocks start Friday, Saturday and Sunday. Base 300.00,
    # weekend uplift 25% on two days = 50.00, subtotal 350.00; the
    # 10% long-rental discount takes 35.00, then the 10% customer
    # discount takes 31.50 of what remains: 283.50, not 280.00.
    reservation = create_reservation_cli(
        db,
        capsys,
        "CUST-1",
        "2026-02-06T09:00:00Z",
        "2026-02-09T09:00:00Z",
        "GEN-1",
        weekend_uplift_percent="25",
        long_rental_threshold_days="3",
        long_rental_discount_percent="10",
        customer_discount_percent="10",
    )
    assert reservation["quoted_cents"] == 28_350
    assert reservation["deposit_cents"] == 50_000

    # A 10% code previews 28.35 off the ruled total. Applying it
    # records one use; it does not rewrite the reservation, so the
    # checkout below still charges the ruled 283.50.
    codes = write_json_file(
        tmp_path / "codes.json", {"SAVE10": {"percent": 10, "min_spend_cents": 5000, "max_uses": 5}}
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

    confirm_reservation_cli(db, capsys, str(reservation["id"]))
    rental = checkout_cli(
        db, capsys, str(reservation["id"]), at="2026-02-06T09:00:00Z", deposit_held="500.00"
    )
    rental_id = str(rental["id"])
    statement = show_rental_cli(db, capsys, rental_id)
    assert statement["charges_cents"] == 28_350

    # Back Tuesday 10:00, 25 hours past due: one late day at the
    # plain snapshotted 100.00 rate, with no uplift or discount.
    returned = return_rental_cli(db, capsys, rental_id, at="2026-02-10T10:00:00Z")
    assert returned["late_days"] == 1
    statement = show_rental_cli(db, capsys, rental_id)
    assert statement["charges_cents"] == 38_350
    by_kind = {}
    for charge in statement["charges"]:
        by_kind[charge["kind"]] = by_kind.get(charge["kind"], 0) + charge["amount_cents"]
    assert by_kind == {"rental": 28_350, "late": 10_000}

    pay_rental_cli(db, capsys, "CUST-1", rental_id, "383.50", "card")
    refund_deposit_cli(db, capsys, rental_id, "500.00")
    assert customer_balance_cli(db, capsys, "CUST-1")["balance_cents"] == 0


def test_payment_plan_arrears_catch_up_and_complete(tmp_path: Path, capsys: Capsys) -> None:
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

    plan = create_payment_plan_cli(
        db, capsys, "CUST-1", instalments="4", first_due="2027-01-01T09:00:00Z", interval_days="30"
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
    pay_payment_plan_cli(db, capsys, "CUST-1", "30.00", "card")
    code, document = status("2027-01-15T09:00:00Z")
    assert code == 0
    assert document["status"] == "on_track"
    assert document["paid_cents"] == 3_000
    assert document["arrears_cents"] == 0
    assert document["balance_cents"] == 9_000
    assert document["next_due"]["number"] == 2

    # Settling the rest early completes the plan; the deposit refund
    # is custody and never counted as an instalment.
    pay_payment_plan_cli(db, capsys, "CUST-1", "90.00", "card")
    refund_deposit_cli(db, capsys, str(rental_id), "100.00")
    code, document = status("2027-01-15T09:00:00Z")
    assert code == 0
    assert document["status"] == "complete"
    assert document["paid_cents"] == 12_000
    assert document["remaining_cents"] == 0
    assert document["overpaid_cents"] == 0
    assert document["balance_cents"] == 0
    assert document["next_due"] is None


def test_profit_waterfall_and_rental_profitability_agree(db: str, capsys: Capsys) -> None:
    # Replacement 3650.00 over a ten-year life is exactly 1.00 of
    # depreciation per hire day.
    seed_cli(db, capsys, assets=(("GEN-1", "Generator", "50.00", "100.00", "3650.00"),))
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
    charge_rental_cli(
        db, capsys, str(rental_id), "other", "-10.00", note="Goodwill: late delivery by us"
    )
    pay_rental_cli(db, capsys, "CUST-1", str(rental_id), "100.00", "card")
    pay_rental_cli(
        db,
        capsys,
        "CUST-1",
        str(rental_id),
        "10.00",
        kind="writeoff",
        note="Uncollectable balance agreed",
    )
    refund_deposit_cli(db, capsys, str(rental_id), "100.00")
    assert customer_balance_cli(db, capsys, "CUST-1")["balance_cents"] == 0

    # A completed 30.00 service order starting after the hire.
    order = schedule_maintenance_cli(
        db,
        capsys,
        "GEN-1",
        kind="service",
        starts_at="2026-02-05T09:00:00Z",
        ends_at="2026-02-06T09:00:00Z",
        ok_only=True,
    )
    start_maintenance_cli(db, capsys, str(order["id"]))
    complete_maintenance_cli(db, capsys, str(order["id"]), cost="30.00")

    # Charges stamp at recording time, so the waterfall window is
    # the whole of 2026; the maintenance order starts inside it too.
    waterfall = report_cli(
        db,
        capsys,
        "profit-waterfall",
        *window_cli_args("2026-01-01T00:00:00Z", "2027-01-01T00:00:00Z"),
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
    profitability = report_cli(
        db,
        capsys,
        "rental-profitability",
        *window_cli_args("2026-02-01T00:00:00Z", "2026-03-01T00:00:00Z"),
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
