"""Fourth billing scenario suite, end to end through the CLI.

Three stories the earlier suites do not cover: price realization,
margin analysis and cost structure agreeing on one discounted hire
settled partly by writeoff; an extension that still ends late, with
the invoice and tax report reading the same charges; and a customer
group whose members are each inside their own limit while the group
as a whole is over its cap.
"""

from __future__ import annotations

from conftest import (
    Capsys,
    add_customer_cli,
    assign_customer_group_cli,
    charge_rental_cli,
    checkout_cli,
    complete_maintenance_cli,
    confirm_reservation_cli,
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
    schedule_maintenance_cli,
    seed_cli,
    show_invoice_cli,
    show_rental_cli,
    start_maintenance_cli,
    window_cli_args,
)


def test_realization_margin_and_cost_structure_agree(db: str, capsys: Capsys) -> None:
    seed_cli(db, capsys, assets=(("GEN-1", "Generator", "100.00", "500.00", "5000.00"),))

    # Two days at 100.00 list is 200.00; a 10% customer discount
    # quotes 180.00. The deposit is the plain 500.00 either way.
    reservation = create_reservation_cli(
        db,
        capsys,
        "CUST-1",
        "2026-02-02T09:00:00Z",
        "2026-02-04T09:00:00Z",
        "GEN-1",
        customer_discount_percent="10",
    )
    assert reservation["quoted_cents"] == 18_000
    assert reservation["deposit_cents"] == 50_000
    confirm_reservation_cli(db, capsys, str(reservation["id"]))
    rental = checkout_cli(
        db, capsys, str(reservation["id"]), at="2026-02-02T09:00:00Z", deposit_held="500.00"
    )
    rental_id = str(rental["id"])

    # Back on time with 20.00 of damage, then a 20.00 goodwill
    # credit against the rental charge itself. Charges total
    # 180.00 + 20.00 - 20.00 = 180.00.
    return_rental_cli(db, capsys, rental_id, at="2026-02-04T09:00:00Z", damage="20.00")
    charge_rental_cli(
        db, capsys, rental_id, "rental", "-20.00", note="Goodwill: meter fault on day one"
    )
    assert customer_balance_cli(db, capsys, "CUST-1")["balance_cents"] == 18_000

    # Settled with 170.00 of cash and a 10.00 writeoff; the deposit
    # comes back whole and never settles anything.
    pay_rental_cli(db, capsys, "CUST-1", rental_id, "170.00", "card")
    pay_rental_cli(
        db,
        capsys,
        "CUST-1",
        rental_id,
        "10.00",
        kind="writeoff",
        note="Uncollectable balance agreed",
    )
    refund_deposit_cli(db, capsys, rental_id, "500.00")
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

    # Price realization is a February checkout cohort: list 200.00,
    # quoted 180.00, realized rental charges 160.00 after the
    # credit, so leakage against list is 40.00 (80% realization,
    # the discounted band) and the 20.00 damage sits beside it.
    realization = report_cli(
        db,
        capsys,
        "price-realization",
        *window_cli_args("2026-02-01T00:00:00Z", "2026-03-01T00:00:00Z"),
    )
    totals = realization["totals"]
    assert totals["rentals"] == 1
    assert totals["list_cents"] == 20_000
    assert totals["quoted_cents"] == 18_000
    assert totals["quote_discount_cents"] == 2_000
    assert totals["quote_discount_percent"] == 10.0
    assert totals["realized_cents"] == 16_000
    assert totals["leakage_cents"] == 4_000
    assert totals["realization_percent"] == 80.0
    assert totals["quote_realization_percent"] == 88.89
    assert totals["other_charges_cents"] == 2_000
    assert totals["band_counts"]["discounted"] == 1

    # Margin and cost structure read charges by recording instant,
    # so their window is the whole of 2026: gross 200.00, credits
    # 20.00, net 180.00, maintenance 30.00, writeoff 10.00,
    # operating profit 140.00 at a 77.78% margin.
    margin = report_cli(
        db,
        capsys,
        "margin-analysis",
        *window_cli_args("2026-01-01T00:00:00Z", "2027-01-01T00:00:00Z"),
        "--target-margin-percent",
        "50",
    )
    totals = margin["totals"]
    assert margin["band"] == "exceeds_target"
    assert totals["gross_billed_revenue_cents"] == 20_000
    assert totals["credits_cents"] == 2_000
    assert totals["net_revenue_cents"] == 18_000
    assert totals["maintenance_cost_cents"] == 3_000
    assert totals["gross_profit_cents"] == 15_000
    assert totals["writeoff_cents"] == 1_000
    assert totals["operating_profit_cents"] == 14_000
    assert totals["operating_margin_percent"] == 77.78
    assert totals["credit_rate_percent"] == 10.0
    assert totals["target_met"] is True
    assert totals["required_operating_profit_cents"] == 9_000
    assert totals["margin_gap_cents"] == -5_000

    # The same three costs from the cost side: credits 20.00,
    # maintenance 30.00 and writeoffs 10.00 total 60.00, exactly a
    # third of net revenue, with maintenance half of all cost.
    costs = report_cli(
        db,
        capsys,
        "cost-structure",
        *window_cli_args("2026-01-01T00:00:00Z", "2027-01-01T00:00:00Z"),
    )
    totals = costs["totals"]
    assert costs["band"] == "moderate"
    assert totals["gross_billed_revenue_cents"] == 20_000
    assert totals["credits_cents"] == 2_000
    assert totals["net_revenue_cents"] == 18_000
    assert totals["maintenance_cents"] == 3_000
    assert totals["writeoff_cents"] == 1_000
    assert totals["total_cost_cents"] == 6_000
    assert totals["operating_profit_cents"] == 14_000
    assert totals["cost_percent_of_net_revenue"] == 33.33
    assert totals["largest_component"] == "maintenance"
    assert totals["largest_component_share_percent"] == 50.0
    assert totals["component_hhi"] == 3888.89


def test_extension_late_return_invoice_and_tax_agree(db: str, capsys: Capsys) -> None:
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

    # Extending by one whole day posts one more 25.00 rental charge
    # and moves the due instant to 5 February 09:00.
    extension = extend_rental_cli(db, capsys, str(rental_id), ends_at="2026-02-05T09:00:00Z")
    assert extension["extension"]["extra_days"] == 1
    assert extension["extension"]["charge_cents"] == 2_500
    assert extension["due_at"] == "2026-02-05T09:00:00Z"

    # Back 25 hours after the new due instant: one late day at the
    # plain rate, plus 15.00 damage and 5.00 cleaning. Charges are
    # rental 75.00, late 25.00, damage 15.00, cleaning 5.00.
    returned = return_rental_cli(
        db, capsys, str(rental_id), at="2026-02-06T10:00:00Z", damage="15.00", cleaning="5.00"
    )
    assert returned["late_days"] == 1
    statement = show_rental_cli(db, capsys, str(rental_id))
    assert statement["charges_cents"] == 12_000
    by_kind = {}
    for charge in statement["charges"]:
        by_kind[charge["kind"]] = by_kind.get(charge["kind"], 0) + charge["amount_cents"]
    assert by_kind == {"rental": 7_500, "late": 2_500, "damage": 1_500, "cleaning": 500}

    pay_rental_cli(db, capsys, "CUST-1", str(rental_id), "60.00", "card")
    refund_deposit_cli(db, capsys, str(rental_id), "100.00")
    assert customer_balance_cli(db, capsys, "CUST-1")["balance_cents"] == 6_000

    # The invoice models 10% tax on the 120.00 subtotal: 12.00 of
    # tax, 132.00 total, 60.00 applied, 72.00 due on the document
    # while the ledger balance stays 60.00. Custody is separate.
    invoice = show_invoice_cli(
        db, capsys, str(rental_id), tax_percent="10", at="2026-02-06T12:00:00Z"
    )
    assert invoice["subtotal_cents"] == 12_000
    assert invoice["adjustments_cents"] == 0
    assert invoice["tax_cents"] == 1_200
    assert invoice["total_cents"] == 13_200
    assert invoice["payments_applied_cents"] == 6_000
    assert invoice["balance_due_cents"] == 7_200
    assert invoice["ledger_balance_cents"] == 6_000
    # Custody also names the applied part explicitly (invoices.py):
    # none of this deposit was taken against the balance, it was all
    # refunded, so deposit_applied_cents is 0, not absent.
    assert invoice["custody"] == {
        "deposit_held_cents": 10_000,
        "deposit_refunded_cents": 10_000,
        "deposit_applied_cents": 0,
        "deposit_remaining_cents": 0,
        "deposit_over_refunded_cents": 0,
    }

    # The tax report over the recording year reads the same
    # charges: every kind here is taxable, so the base is the full
    # 120.00 and the modelled tax is the same 12.00. Payments are
    # the 60.00 card payment; the deposit refund is custody.
    tax = report_cli(
        db,
        capsys,
        "tax",
        *window_cli_args("2026-01-01T00:00:00Z", "2027-01-01T00:00:00Z"),
        "--tax-percent",
        "10",
    )
    assert tax["gross_taxable_cents"] == 12_000
    assert tax["net_taxable_cents"] == 12_000
    assert tax["taxable_base_cents"] == 12_000
    assert tax["tax_cents"] == 1_200
    assert tax["non_taxable_cents"] == 0
    assert tax["total_with_tax_cents"] == 13_200
    assert tax["payments_received_cents"] == 6_000
    assert tax["net_cash_received_cents"] == 6_000


def test_group_exposure_caps_members_together(db: str, capsys: Capsys) -> None:
    seed_cli(
        db,
        capsys,
        assets=(
            ("DRILL-1", "Rotary drill", "25.00", "100.00", "450.00"),
            ("SAW-1", "Circular saw", "15.00", "60.00", "300.00"),
        ),
        credit_limit="100.00",
    )
    add_customer_cli(db, capsys, "CUST-2", "Second Customer", credit_limit="100.00")

    # CUST-1 hires the drill for two days and owes 50.00; CUST-2
    # hires the saw for two days and owes 30.00. Each is inside
    # their own 100.00 limit.
    _, drill_rental = hire_cli(
        db,
        capsys,
        "CUST-1",
        "2026-02-02T09:00:00Z",
        "2026-02-04T09:00:00Z",
        "DRILL-1",
        deposit="100.00",
    )
    return_rental_cli(db, capsys, str(drill_rental), at="2026-02-04T09:00:00Z")
    refund_deposit_cli(db, capsys, str(drill_rental), "100.00")
    _, saw_rental = hire_cli(
        db,
        capsys,
        "CUST-2",
        "2026-02-02T09:00:00Z",
        "2026-02-04T09:00:00Z",
        "SAW-1",
        deposit="60.00",
    )
    return_rental_cli(db, capsys, str(saw_rental), at="2026-02-04T09:00:00Z")
    refund_deposit_cli(db, capsys, str(saw_rental), "60.00")
    assert customer_balance_cli(db, capsys, "CUST-1")["balance_cents"] == 5_000
    assert customer_balance_cli(db, capsys, "CUST-2")["balance_cents"] == 3_000

    assign_customer_group_cli(db, capsys, "CUST-1", "CREW")
    assign_customer_group_cli(db, capsys, "CUST-2", "CREW")

    # Group balances sum the members exactly, custody included.
    balances = group_balances_cli(db, capsys, "CREW")
    assert balances["total_balance_cents"] == 8_000
    assert balances["total_owed_cents"] == 8_000
    assert balances["total_in_credit_cents"] == 0
    assert balances["total_deposit_held_cents"] == 0

    # Against the summed member limits there is room to spare, but
    # a 70.00 group cap is exceeded by exactly 10.00 and the
    # command exits 1.
    code, exposure = run_cli_json(db, capsys, "customer-group", "exposure", "CREW")
    assert code == 0
    assert exposure["exposure_cents"] == 8_000
    assert exposure["limited_exposure_cents"] == 8_000
    assert exposure["unlimited_exposure_cents"] == 0
    assert exposure["over_group_limit"] is False
    assert exposure["headroom_cents"] is None

    code, exposure = run_cli_json(
        db, capsys, "customer-group", "exposure", "CREW", "--group-limit", "70.00"
    )
    assert code == 1
    assert exposure["exposure_cents"] == 8_000
    assert exposure["group_limit_cents"] == 7_000
    assert exposure["over_group_limit"] is True
    assert exposure["headroom_cents"] == -1_000

    # Paying 10.00 brings the group exactly to its cap: headroom
    # zero is not over the limit.
    pay_rental_cli(db, capsys, "CUST-1", str(drill_rental), "10.00", "card")
    code, exposure = run_cli_json(
        db, capsys, "customer-group", "exposure", "CREW", "--group-limit", "70.00"
    )
    assert code == 0
    assert exposure["exposure_cents"] == 7_000
    assert exposure["over_group_limit"] is False
    assert exposure["headroom_cents"] == 0
