"""A month in the life of a depot, end to end through the CLI.

February 2026, driven only through ``kitward.cli.main`` with ``--json``
exactly as a script would: a purchase order is placed and received in
two partial deliveries, the new generator is insured, booked, delivered,
extended, returned late and damaged, the damage claim settles against
the insurance, a second hire runs clean, the retired asset is disposed
of with a separate approver, and shift handovers bracket the month.
The closing reports must reconcile to the cent with the statements:
revenue and tax by kind, utilization by asset, disposal gain, claim
and purchase-order summaries, and a zero balance with no deposit held.

Charge and payment rows carry their real creation instant, so revenue
and tax are read over a wide window (as in the week scenario); the
February windows are used where the product windows on the business
instant itself -- utilization and completed disposals.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import (
    charges_by_kind,
    checkout_cli,
    claim_summary_cli,
    confirm_reservation_cli,
    create_reservation_cli,
    customer_balance_cli,
    deliver_rental_cli,
    doctor_report_cli,
    handover_cli,
    outstanding_balances_cli,
    receive_one_asset_cli,
    return_rental_cli,
    revenue_report_cli,
    rows_by_code,
    seed_cli,
    settle_damage_claim_cli,
    settle_rental_cli,
    show_rental_cli,
    totals_by_kind,
    utilization_report_cli,
)
from conftest import cli_ok as ok
from conftest import run_cli_json as run_json
from conftest import write_json_file as write_json

FEB_2 = "2026-02-02T09:00:00Z"  # a Monday


def test_month_in_the_life(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "kitward.db")
    seed_cli(
        db,
        capsys,
        category=("PLANT", "Plant"),
        assets=(),
        customer=("ACME", "Acme Builders"),
        credit_limit="10000.00",
    )
    # The retired generator the month will dispose of, imported with its
    # real in-service date: bought 2021-02-01 for 1,200.00, so over a
    # five-year life at 10% salvage it is fully depreciated by
    # 2026-02-01 and its book value is the 120.00 salvage floor.
    old_asset = write_json(
        tmp_path / "old-asset.json",
        [
            {
                "category_code": "PLANT",
                "code": "OLD-1",
                "daily_rate_cents": 1_000,
                "deposit_cents": 5_000,
                "depot_code": "MAIN",
                "last_service_meter": 0,
                "meter_hours": 9_400,
                "name": "Retired generator",
                "replacement_cents": 120_000,
                "serial": "OLD-0042",
                "service_interval_hours": None,
                "status": "retired",
                "created_at": "2021-02-01T09:00:00Z",
            }
        ],
    )
    imported = ok(db, capsys, "import", "assets", old_asset)
    assert imported["imported"] == 1
    assert imported["errors"] == []

    # --- Week 1: buy two generators, receive them in two deliveries.
    ok(
        db,
        capsys,
        "vendor",
        "create",
        "--code",
        "ACME-PLANT",
        "--name",
        "Acme Plant",
        "--lead-time-days",
        "7",
    )
    lines = write_json(
        tmp_path / "lines.json",
        [
            {
                "category_code": "PLANT",
                "description": "Generator 6 kVA",
                "quantity": 2,
                "unit_cost_cents": 300_000,
            }
        ],
    )
    order = ok(
        db,
        capsys,
        "purchase-order",
        "create",
        "--vendor",
        "ACME-PLANT",
        "--file",
        lines,
        "--note",
        "February fleet top-up",
    )
    assert order["status"] == "draft"
    assert order["total_cents"] == 600_000
    assert order["received_cents"] == 0
    assert order["outstanding_cents"] == 0  # a draft commits nothing
    order_id = str(order["id"])
    line_id = order["lines"][0]["id"]
    placed = ok(db, capsys, "purchase-order", "place", order_id, "--ordered-at", FEB_2)
    assert placed["status"] == "placed"
    assert placed["expected_at"] == "2026-02-09T09:00:00Z"  # +7 days lead
    assert placed["outstanding_cents"] == 600_000

    received = receive_one_asset_cli(
        db,
        capsys,
        tmp_path / "receipt-1.json",
        order_id,
        "MAIN",
        line_id,
        "GEN-1",
        daily_rate_cents=10_000,
        deposit_cents=50_000,
    )
    assert received["status"] == "partially_received"
    assert received["received_asset_codes"] == ["GEN-1"]
    assert received["received_cents"] == 300_000
    assert received["outstanding_cents"] == 300_000
    asset = ok(db, capsys, "asset", "show", "GEN-1")
    assert asset["status"] == "available"
    assert asset["replacement_cents"] == 300_000  # defaults to unit cost

    # --- Insure the new generator before it earns anything.
    policy = ok(
        db,
        capsys,
        "insurance",
        "record",
        "GEN-1",
        "--insurer",
        "Acme Mutual",
        "--policy-number",
        "POL-2026-1",
        "--premium",
        "600.00",
        "--from",
        "2026-02-09T09:00:00Z",
        "--to",
        "2027-02-09T09:00:00Z",
        "--excess",
        "250.00",
    )
    assert policy["premium_cents"] == 60_000
    assert policy["excess_cents"] == 25_000
    coverage = ok(db, capsys, "insurance", "coverage", "GEN-1", "--at", "2026-02-10T09:00:00Z")
    assert coverage["covered"] is True
    assert coverage["policy"]["policy_number"] == "POL-2026-1"
    # The retired asset carries no cover, and the CLI says so with exit 1.
    code, uncovered = run_json(
        db, capsys, "insurance", "coverage", "OLD-1", "--at", "2026-02-10T09:00:00Z"
    )
    assert code == 1
    assert uncovered["covered"] is False
    assert uncovered["next_policy_starts_at"] is None
    expiring = ok(
        db,
        capsys,
        "insurance",
        "expiring",
        "--as-of",
        "2026-02-10T09:00:00Z",
        "--within-days",
        "30",
    )
    assert expiring["policies"] == []

    # --- Week 2: book GEN-1 for two days, deliver it, extend by a day.
    reservation = create_reservation_cli(
        db, capsys, "ACME", "2026-02-10T09:00:00Z", "2026-02-12T09:00:00Z", "GEN-1"
    )
    assert reservation["quoted_cents"] == 20_000  # 2 days at 100.00
    assert reservation["deposit_cents"] == 50_000
    reservation_id = str(reservation["id"])
    confirm_reservation_cli(db, capsys, reservation_id)
    rental = checkout_cli(
        db, capsys, reservation_id, at="2026-02-10T09:00:00Z", deposit_held="500.00"
    )
    assert rental["status"] == "out"
    assert rental["due_at"] == "2026-02-12T09:00:00Z"
    rental_id = str(rental["id"])

    _job, _dispatched, completed = deliver_rental_cli(
        db,
        capsys,
        rental_id,
        address="14 Quarry Road",
        at="2026-02-10T10:00:00Z",
        fee="25.00",
        completed_at="2026-02-10T11:30:00Z",
    )
    assert completed["status"] == "done"

    quote = ok(db, capsys, "rental", "extend-quote", rental_id, "--to", "2026-02-13T09:00:00Z")
    assert quote["available"] is True
    assert quote["extra_days"] == 1
    assert quote["charge_cents"] == 10_000
    extended = ok(db, capsys, "rental", "extend", rental_id, "--to", "2026-02-13T09:00:00Z")
    assert extended["due_at"] == "2026-02-13T09:00:00Z"
    assert extended["extension"]["extra_days"] == 1
    assert extended["extension"]["charge_cents"] == 10_000

    # Mid-hire handover: one rental out, nothing overdue or due today,
    # the deposit held is the 500.00 in hand.
    handover = handover_cli(db, capsys, at="2026-02-12T12:00:00Z")
    assert handover["summary"]["out_rentals"] == 1
    assert handover["summary"]["overdue_rentals"] == 0
    assert handover["summary"]["due_today"] == 0
    assert handover["summary"]["pending_deliveries"] == 0
    assert handover["summary"]["deposits_held_cents"] == 50_000
    assert handover["out_rentals"]["ids"] == [int(rental_id)]
    recorded = ok(
        db,
        capsys,
        "handover",
        "record",
        "--at",
        "2026-02-12T12:00:00Z",
        "--note",
        "Keys in office",
    )
    assert recorded["recorded"] is True
    assert recorded["actor"] == "tester"

    # --- Return three hours past the extended due instant: one late
    # day after the two-hour grace, plus damage and cleaning.
    returned = return_rental_cli(
        db, capsys, rental_id, at="2026-02-13T12:00:00Z", damage="120.00", cleaning="15.00"
    )
    assert returned["status"] == "returned"
    statement = show_rental_cli(db, capsys, rental_id)
    assert charges_by_kind(statement["charges"]) == {
        "rental": 30_000,  # two booked days plus the extension day
        "delivery": 2_500,
        "late": 10_000,
        "damage": 12_000,
        "cleaning": 1_500,
    }
    assert statement["charges_cents"] == 56_000
    assert statement["balance_cents"] == 56_000

    # --- The damage claim settles against the policy recorded above.
    _claim, _assessed, _approved, settled = settle_damage_claim_cli(
        db,
        capsys,
        rental_id,
        "GEN-1",
        claimed="120.00",
        insurer="Acme Mutual",
        policy_ref="POL-2026-1",
        assessed="90.00",
        settled_at="2026-02-16T09:00:00Z",
    )
    assert settled["status"] == "settled"
    assert settled["settlement_charge"]["amount_cents"] == -9_000
    statement = show_rental_cli(db, capsys, rental_id)
    assert statement["charges_cents"] == 47_000
    assert statement["balance_cents"] == 47_000
    settle_rental_cli(db, capsys, "ACME", rental_id, "470.00", "transfer", "500.00")
    assert customer_balance_cli(db, capsys, "ACME")["balance_cents"] == 0

    # --- Week 3: the second generator lands, completing the order.
    received = receive_one_asset_cli(
        db,
        capsys,
        tmp_path / "receipt-2.json",
        order_id,
        "MAIN",
        line_id,
        "GEN-2",
        daily_rate_cents=10_000,
        deposit_cents=50_000,
    )
    assert received["status"] == "received"
    assert received["received_cents"] == 600_000
    assert received["outstanding_cents"] == 0

    # --- Dispose of the retired generator. The proposer cannot approve
    # their own proposal; a second operator does, and it sells above
    # its salvage book value.
    proposal = ok(
        db,
        capsys,
        "disposal",
        "propose",
        "OLD-1",
        "--reason",
        "End of life, replaced by GEN-1 and GEN-2",
        "--expected-proceeds",
        "150.00",
        "--at",
        "2026-02-20T09:00:00Z",
    )
    assert proposal["state"] == "proposed"
    assert proposal["book_value_cents"] == 12_000
    assert proposal["expected_gain_loss_cents"] == 3_000
    code, refusal = run_json(
        db, capsys, "disposal", "approve", "OLD-1", "--at", "2026-02-20T10:00:00Z"
    )
    assert code == 1
    assert refusal["error"] == "disposal_same_actor"
    approved = ok(
        db,
        capsys,
        "disposal",
        "approve",
        "OLD-1",
        "--at",
        "2026-02-20T10:00:00Z",
        actor="manager",
    )
    assert approved["state"] == "approved"
    sold = ok(
        db,
        capsys,
        "disposal",
        "sell",
        "OLD-1",
        "--proceeds",
        "150.00",
        "--buyer",
        "Scrap yard",
        "--at",
        "2026-02-21T09:00:00Z",
    )
    assert sold["state"] == "completed"
    assert sold["proceeds_cents"] == 15_000
    assert sold["book_value_cents"] == 12_000
    assert sold["gain_loss_cents"] == 3_000

    # --- Week 4: a clean two-day hire of GEN-2, back on time.
    reservation = create_reservation_cli(
        db, capsys, "ACME", "2026-02-23T09:00:00Z", "2026-02-25T09:00:00Z", "GEN-2"
    )
    reservation_id = str(reservation["id"])
    confirm_reservation_cli(db, capsys, reservation_id)
    rental = checkout_cli(
        db, capsys, reservation_id, at="2026-02-23T09:00:00Z", deposit_held="500.00"
    )
    rental_id = str(rental["id"])
    returned = return_rental_cli(db, capsys, rental_id, at="2026-02-25T09:00:00Z")
    assert returned["status"] == "returned"
    statement = show_rental_cli(db, capsys, rental_id)
    assert statement["charges_cents"] == 20_000
    settle_rental_cli(db, capsys, "ACME", rental_id, "200.00", "card", "500.00")

    # --- Month-end handover: the yard is quiet and no money is held.
    handover = handover_cli(db, capsys, at="2026-02-27T17:00:00Z")
    assert handover["summary"] == {
        "out_rentals": 0,
        "overdue_rentals": 0,
        "due_today": 0,
        "maintenance_in_progress": 0,
        "pending_deliveries": 0,
        "overdue_deliveries": 0,
        "unread_notifications": 0,
        "open_claims": 0,
        "deposits_held_cents": 0,
        "open_claims_claimed_cents": 0,
        "open_claims_assessed_cents": 0,
    }

    # --- Reports reconcile. Revenue by kind is the two statements
    # added together: 470.00 net on GEN-1 plus 200.00 on GEN-2.
    revenue = revenue_report_cli(db, capsys, "2020-01-01T00:00:00Z", "2030-01-01T00:00:00Z")
    assert revenue["total_cents"] == 67_000
    assert revenue["charge_count"] == 8
    assert totals_by_kind(revenue["by_kind"]) == {
        "rental": 50_000,
        "delivery": 2_500,
        "late": 10_000,
        "damage": 3_000,  # 120.00 charged, 90.00 credited by the claim
        "cleaning": 1_500,
    }
    assert sum(row["total_cents"] for row in revenue["by_depot"]) == 67_000

    # Tax at 10% on the same base: every kind here is taxable, the
    # claim credit reduces the base, and payments match the ledger.
    tax = ok(
        db,
        capsys,
        "report",
        "tax",
        "--from",
        "2020-01-01T00:00:00Z",
        "--to",
        "2030-01-01T00:00:00Z",
        "--tax-percent",
        "10",
    )
    assert tax["net_taxable_cents"] == 67_000
    assert tax["tax_cents"] == 6_700
    assert tax["total_with_tax_cents"] == 73_700
    assert tax["payments_received_cents"] == 67_000
    assert tax["deposits_received_cents"] == 100_000
    assert tax["deposit_refunds_cents"] == 100_000

    # Utilization over the four weeks from 2 February: GEN-1 was booked
    # for the extended three days, GEN-2 for two, OLD-1 never.
    utilization = utilization_report_cli(db, capsys, FEB_2, "2026-03-02T09:00:00Z")
    by_code = rows_by_code(utilization)
    assert by_code["GEN-1"]["booked_seconds"] == 3 * 24 * 3600
    assert by_code["GEN-1"]["utilization_percent"] == 10.71
    assert by_code["GEN-2"]["booked_seconds"] == 2 * 24 * 3600
    assert by_code["GEN-2"]["utilization_percent"] == 7.14
    assert by_code["OLD-1"]["booked_seconds"] == 0

    disposals = ok(
        db,
        capsys,
        "report",
        "disposals",
        "--from",
        "2026-02-01T00:00:00Z",
        "--to",
        "2026-03-01T00:00:00Z",
    )
    assert disposals["totals"] == {
        "count": 1,
        "proceeds_cents": 15_000,
        "book_value_cents": 12_000,
        "gain_loss_cents": 3_000,
    }
    assert disposals["by_kind"]["sold"]["count"] == 1
    assert disposals["pending"] == []

    claims = claim_summary_cli(db, capsys)
    assert claims["by_status"]["settled"]["count"] == 1
    assert claims["settled_cents"] == 9_000

    orders = ok(db, capsys, "purchase-order", "summary")
    assert orders["total_orders"] == 1
    assert orders["committed_cents"] == 600_000
    assert orders["received_cents"] == 600_000
    assert orders["outstanding_cents"] == 0

    balances = ok(db, capsys, "report", "balances")
    assert balances[0]["customer_code"] == "ACME"
    assert balances[0]["balance_cents"] == 0
    assert balances[0]["deposit_held_cents"] == 0
    assert outstanding_balances_cli(db, capsys) == []
    doctor = doctor_report_cli(db, capsys, at="2026-02-27T17:00:00Z")
    assert doctor["status"] == "ok"
    assert all(check["count"] == 0 for check in doctor["checks"])
