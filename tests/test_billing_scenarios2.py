"""More billing scenarios end to end through the CLI, exact cents.

Three stories the first billing suite does not cover: a kit bundle
preview that stays a preview while the booking, extension and invoice
bill standard rates; cash, revenue and lifetime views agreeing on one
hire settled partly by writeoff; and a customer group whose balances,
credit exposure and reminder levels follow the debt that remains.
"""

from __future__ import annotations

from conftest import (
    Capsys,
    add_customer_cli,
    assign_customer_group_cli,
    checkout_cli,
    cli_ok,
    confirm_reservation_cli,
    create_kit_cli,
    create_reservation_cli,
    customer_balance_cli,
    extend_rental_cli,
    group_balances_cli,
    hire_cli,
    pay_rental_cli,
    refund_deposit_cli,
    report_cli,
    return_rental_cli,
    run_cli_json,
    seed_cli,
    show_invoice_cli,
    show_rental_cli,
    turnaround_ready_cli,
)


def test_kit_bundle_preview_extension_and_invoice(db: str, capsys: Capsys) -> None:
    seed_cli(
        db,
        capsys,
        assets=(
            ("DRILL-1", "Rotary drill", "25.00", "100.00", "450.00"),
            ("SAW-1", "Circular saw", "15.00", "60.00", "300.00"),
        ),
    )
    create_kit_cli(db, capsys, "KIT-1", "Drill and saw", "DRILL-1", "SAW-1")

    # Two days at 40.00 of components; a 10% bundle would bill 72.00
    # and save 8.00, with the 160.00 deposit untouched either way.
    preview = cli_ok(
        db,
        capsys,
        "kit",
        "price-preview",
        "KIT-1",
        "--from",
        "2026-02-02T09:00:00Z",
        "--to",
        "2026-02-04T09:00:00Z",
        "--bundle-percent",
        "10",
    )
    assert preview["days"] == 2
    assert preview["components"]["daily_rate_cents"] == 4_000
    assert preview["components"]["rental_cents"] == 8_000
    assert preview["components"]["deposit_cents"] == 16_000
    assert preview["bundle_side"]["rental_cents"] == 7_200
    assert preview["bundle_side"]["deposit_cents"] == 16_000
    assert preview["saving_cents"] == 800
    assert preview["complete"] is True

    # The preview rewrites nothing: the booking quotes standard rates.
    reservation = create_reservation_cli(
        db, capsys, "CUST-1", "2026-02-02T09:00:00Z", "2026-02-04T09:00:00Z", kit_codes=("KIT-1",)
    )
    assert reservation["quoted_cents"] == 8_000
    confirm_reservation_cli(db, capsys, str(reservation["id"]))
    rental = checkout_cli(
        db, capsys, str(reservation["id"]), at="2026-02-02T09:00:00Z", deposit_held="160.00"
    )
    rental_id = str(rental["id"])

    # One extra day bills the summed snapshotted rates: 40.00 more.
    extension = extend_rental_cli(db, capsys, rental_id, ends_at="2026-02-05T09:00:00Z")
    assert extension["extension"]["extra_days"] == 1
    assert extension["extension"]["charge_cents"] == 4_000
    assert extension["due_at"] == "2026-02-05T09:00:00Z"
    returned = return_rental_cli(db, capsys, rental_id, at="2026-02-05T09:00:00Z")
    assert returned["late_days"] == 0

    pay_rental_cli(db, capsys, "CUST-1", rental_id, "120.00", "card")
    refund_deposit_cli(db, capsys, rental_id, "160.00")
    statement = show_rental_cli(db, capsys, rental_id)
    assert statement["charges_cents"] == 12_000
    assert statement["payments_cents"] == 12_000
    assert statement["balance_cents"] == 0
    assert statement["deposit_refunded_cents"] == 16_000

    invoice = show_invoice_cli(db, capsys, rental_id, tax_percent="10", at="2026-02-06T09:00:00Z")
    assert invoice["subtotal_cents"] == 12_000
    assert invoice["tax_cents"] == 1_200
    assert invoice["total_cents"] == 13_200
    assert invoice["payments_applied_cents"] == 12_000
    assert invoice["balance_due_cents"] == 1_200


def test_cash_revenue_and_lifetime_agree_after_writeoff(db: str, capsys: Capsys) -> None:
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
    # Rental 50.00 plus 10.00 damage; 45.00 cash and a 15.00 writeoff
    # settle it, and the deposit goes back whole.
    return_rental_cli(db, capsys, str(rental_id), at="2026-02-04T09:00:00Z", damage="10.00")
    pay_rental_cli(db, capsys, "CUST-1", str(rental_id), "45.00", "card")
    pay_rental_cli(
        db,
        capsys,
        "CUST-1",
        str(rental_id),
        "15.00",
        kind="writeoff",
        note="Uncollectable balance agreed",
    )
    refund_deposit_cli(db, capsys, str(rental_id), "100.00")
    assert customer_balance_cli(db, capsys, "CUST-1")["balance_cents"] == 0

    # Charges and payments stamp at recording time, so the window is
    # the whole of 2026; every total below is still exact.
    window = ("--from", "2026-01-01T00:00:00Z", "--to", "2027-01-01T00:00:00Z")
    cash = report_cli(db, capsys, "cash-flow", *window)
    totals = cash["totals"]
    assert totals["payments_in_cents"] == 4_500
    assert totals["deposits_in_cents"] == 10_000
    assert totals["cash_in_cents"] == 14_500
    assert totals["deposit_refunds_out_cents"] == 10_000
    assert totals["net_cash_cents"] == 4_500
    assert totals["writeoff_cents"] == 1_500
    assert totals["billed_gross_cents"] == 6_000
    assert totals["billed_credits_cents"] == 0
    assert totals["billed_net_cents"] == 6_000
    assert totals["receivables_change_cents"] == 0
    assert totals["custody_change_cents"] == 0
    assert totals["collection_percent"] == 75.0
    assert totals["charge_count"] == 2

    breakdown = report_cli(db, capsys, "revenue-by-category", *window)
    assert breakdown["totals"]["total_cents"] == 6_000
    assert breakdown["totals"]["gross_cents"] == 6_000
    assert breakdown["totals"]["credits_cents"] == 0
    by_category = {row["category_code"]: row for row in breakdown["by_category"]}
    assert by_category["TOOLS"]["total_cents"] == 6_000
    by_kind = {row["kind"]: row for row in breakdown["by_kind"]}
    assert by_kind["rental"]["total_cents"] == 5_000
    assert by_kind["damage"]["total_cents"] == 1_000

    lifetime = report_cli(db, capsys, "customer-lifetime")
    (customer,) = lifetime["customers"]
    assert customer["customer_code"] == "CUST-1"
    assert customer["historical_value_cents"] == 6_000
    assert customer["cash_collected_cents"] == 4_500
    assert customer["writeoff_cents"] == 1_500
    assert customer["settlement_cents"] == 6_000
    assert customer["balance_cents"] == 0
    assert customer["collection_percent"] == 75.0
    assert customer["settlement_percent"] == 100.0
    assert customer["deposit_custody_cents"] == 0


def test_group_balances_exposure_and_reminders(db: str, capsys: Capsys) -> None:
    seed_cli(db, capsys, credit_limit="100.00")
    add_customer_cli(db, capsys, "CUST-2", "Second Customer", credit_limit="40.00")

    # Each customer hires the drill for two days (50.00). CUST-1 pays
    # nothing; CUST-2 pays 20.00 and still owes 30.00.
    _, first_rental = hire_cli(
        db,
        capsys,
        "CUST-1",
        "2026-02-02T09:00:00Z",
        "2026-02-04T09:00:00Z",
        "DRILL-1",
        deposit="100.00",
    )
    return_rental_cli(db, capsys, str(first_rental), at="2026-02-04T09:00:00Z")
    # Returned kit sits in turnaround until marked ready; the next
    # hire cannot confirm or check out before that (README depot control).
    turnaround_ready_cli(db, capsys, "DRILL-1", at="2026-02-04T10:00:00Z")
    _, second_rental = hire_cli(
        db,
        capsys,
        "CUST-2",
        "2026-02-09T09:00:00Z",
        "2026-02-11T09:00:00Z",
        "DRILL-1",
        deposit="100.00",
    )
    return_rental_cli(db, capsys, str(second_rental), at="2026-02-11T09:00:00Z")
    pay_rental_cli(db, capsys, "CUST-2", str(second_rental), "20.00", "card")

    assign_customer_group_cli(db, capsys, "CUST-1", "CREW")
    assign_customer_group_cli(db, capsys, "CUST-2", "CREW")
    balances = group_balances_cli(db, capsys, "CREW")
    assert balances["member_count"] == 2
    assert balances["total_balance_cents"] == 8_000
    assert balances["total_owed_cents"] == 8_000
    assert balances["total_in_credit_cents"] == 0
    assert balances["total_charges_cents"] == 10_000
    assert balances["total_payments_cents"] == 2_000
    assert balances["total_deposit_held_cents"] == 20_000

    # Neither member is over their own limit (50.00 of 100.00, 30.00
    # of 40.00), but the group owes 80.00 against a 70.00 group cap.
    code, exposure = run_cli_json(
        db, capsys, "customer-group", "exposure", "CREW", "--group-limit", "70.00"
    )
    assert code == 1
    assert exposure["exposure_cents"] == 8_000
    assert exposure["member_credit_limit_cents"] == 14_000
    assert exposure["over_group_limit"] is True
    assert exposure["headroom_cents"] == -1_000
    assert exposure["members_over_limit"] == []

    # On 2026-03-20 the oldest debts are 44 and 37 days past due:
    # both final-level (30+ days) first reminders, exit 1 while due.
    code, schedule = run_cli_json(
        db, capsys, "payment-reminder", "schedule", "--at", "2026-03-20T09:00:00Z"
    )
    assert code == 1
    assert schedule["totals"]["due_count"] == 2
    assert schedule["totals"]["due_balance_cents"] == 8_000
    due = {row["customer_code"]: row for row in schedule["due"]}
    assert due["CUST-1"]["level_name"] == "final"
    assert due["CUST-1"]["balance_cents"] == 5_000
    assert due["CUST-2"]["level_name"] == "final"
    assert due["CUST-2"]["balance_cents"] == 3_000

    # Recording CUST-1's reminder clears only that customer's due row.
    cli_ok(
        db,
        capsys,
        "payment-reminder",
        "record",
        "CUST-1",
        "--at",
        "2026-03-20T09:00:00Z",
        "--channel",
        "email",
    )
    code, schedule = run_cli_json(
        db, capsys, "payment-reminder", "schedule", "--at", "2026-03-20T09:00:00Z"
    )
    assert code == 1
    assert schedule["totals"]["due_count"] == 1
    assert schedule["due"][0]["customer_code"] == "CUST-2"
