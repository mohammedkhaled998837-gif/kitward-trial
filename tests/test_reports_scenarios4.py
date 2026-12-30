"""Newest analytical reports end to end through the CLI, exact figures.

Three stories over the reports added after the third scenario
suite: price realization, cost structure and booking quality on one
February ledger; payment risk, customer concentration and service
quality over the same two customers; and fleet availability, depot
inventory and fleet renewal over one future booking.

Charges and payments are stamped when they are recorded, so money
windows are deliberately wide and instants that judge recorded money
sit after the run; hire windows themselves are exact.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
from pathlib import Path

import pytest

from conftest import (
    DRILL_CLI_ASSET,
    GENERATOR_CLI_ASSET,
    WIDE_REPORT_WINDOW,
    add_customer_cli,
    confirm_reservation_cli,
    create_reservation_cli,
    hire_cli,
    pay_rental_cli,
    refund_deposit_cli,
    report_cli,
    return_rental_cli,
    schedule_maintenance_cli,
    seed_cli,
    settle_rental_cli,
    stamp,
    window_cli_args,
)
from conftest import cli_ok as ok

FLEET = (GENERATOR_CLI_ASSET, DRILL_CLI_ASSET)
FEBRUARY = window_cli_args("2026-02-01T00:00:00Z", "2026-03-01T00:00:00Z")


def _february_ledger(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    """Two February hires and one completed maintenance order.

    CUST-1 hires the generator for two days at 100.00 a day, returns
    it with 20.00 damage and 5.00 cleaning, pays 125.00 of the
    225.00 billed and gets 200.00 of the 500.00 deposit back, so
    100.00 is still owed and 300.00 of custody is still held.
    CUST-2 hires the drill for one day at 40.00 and settles in full.
    Completed maintenance starting in February costs 75.00.
    """
    seed_cli(db, capsys, assets=FLEET)
    add_customer_cli(db, capsys, "CUST-2", "Beta Sites")

    _, rental_one = hire_cli(
        db,
        capsys,
        "CUST-1",
        "2026-02-02T09:00:00Z",
        "2026-02-04T09:00:00Z",
        "GEN-1",
        deposit="500.00",
    )
    return_rental_cli(
        db,
        capsys,
        str(rental_one),
        at="2026-02-04T09:00:00Z",
        damage="20.00",
        cleaning="5.00",
    )
    pay_rental_cli(db, capsys, "CUST-1", str(rental_one), "125.00", "card")
    refund_deposit_cli(db, capsys, str(rental_one), "200.00")

    _, rental_two = hire_cli(
        db,
        capsys,
        "CUST-2",
        "2026-02-02T09:00:00Z",
        "2026-02-03T09:00:00Z",
        "DRILL-1",
        deposit="200.00",
    )
    return_rental_cli(db, capsys, str(rental_two), at="2026-02-03T09:00:00Z")
    settle_rental_cli(db, capsys, "CUST-2", str(rental_two), "40.00", "card", "200.00")

    code, order = schedule_maintenance_cli(
        db,
        capsys,
        "GEN-1",
        kind="service",
        starts_at="2026-02-10T09:00:00Z",
        ends_at="2026-02-11T09:00:00Z",
    )
    assert code == 0, order
    ok(db, capsys, "maintenance", "start", str(order["id"]))
    ok(db, capsys, "maintenance", "complete", str(order["id"]), "--cost", "75.00")


def test_realization_cost_structure_and_booking_quality_agree(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")
    _february_ledger(db, capsys)

    revenue = report_cli(db, capsys, "revenue", *WIDE_REPORT_WINDOW)
    assert revenue["total_cents"] == 26_500
    assert revenue["charge_count"] == 4

    # Both hires realized their full list price: 240.00 of rental
    # charges, with the 25.00 of damage and cleaning beside the
    # realization figures, never inside them.
    realization = report_cli(db, capsys, "price-realization", *FEBRUARY)
    totals = realization["totals"]
    assert totals["rentals"] == 2
    assert totals["lines"] == 2
    assert totals["line_days"] == 3
    assert totals["list_cents"] == 24_000
    assert totals["quoted_cents"] == 24_000
    assert totals["gross_rental_cents"] == 24_000
    assert totals["rental_credits_cents"] == 0
    assert totals["realized_cents"] == 24_000
    assert totals["leakage_cents"] == 0
    assert totals["realization_percent"] == 100.0
    assert totals["quote_discount_cents"] == 0
    assert totals["median_realization_percent"] == 100.0
    assert totals["other_charges_cents"] == 2_500
    assert totals["provisional_rentals"] == 0
    assert totals["band_counts"]["full"] == 2
    assert totals["realized_cents"] + totals["other_charges_cents"] == revenue["total_cents"]

    # Recorded cost is the 75.00 of completed maintenance alone:
    # no credits, no write-offs, and deposits appear nowhere.
    cost = report_cli(db, capsys, "cost-structure", *WIDE_REPORT_WINDOW)
    totals = cost["totals"]
    assert totals["gross_billed_revenue_cents"] == revenue["total_cents"]
    assert totals["credits_cents"] == 0
    assert totals["net_revenue_cents"] == revenue["total_cents"]
    assert totals["maintenance_cents"] == 7_500
    assert totals["writeoff_cents"] == 0
    assert totals["total_cost_cents"] == 7_500
    assert totals["operating_profit_cents"] == 19_000
    assert totals["cost_percent_of_net_revenue"] == 28.3
    assert totals["component_hhi"] == 10_000.0
    assert totals["largest_component"] == "maintenance"
    assert totals["largest_component_share_percent"] == 100.0
    assert cost["band"] == "moderate"
    assert cost["flags"] == ["maintenance_dominant"]

    # Booking quality cohorts by creation, so the window is wide.
    # The drill booking ran perfectly; the generator booking lost
    # condition points for its 25.00 of friction against a 200.00
    # quote and settlement points for paying 125.00 of 225.00.
    quality = report_cli(db, capsys, "booking-quality", *WIDE_REPORT_WINDOW)
    totals = quality["totals"]
    assert totals["booking_count"] == 2
    assert totals["mean_score"] == 94.31
    assert totals["median_score"] == 94.31
    assert totals["quoted_weighted_mean_score"] == 90.51
    assert totals["band_counts"] == {
        "excellent": 1,
        "good": 1,
        "fair": 0,
        "poor": 0,
        "critical": 0,
    }
    assert totals["perfect_count"] == 1
    assert totals["provisional_count"] == 0
    assert totals["quoted_cents"] == 24_000
    assert totals["billed_cents"] == revenue["total_cents"]
    assert totals["cash_cents"] == 16_500
    assert totals["writeoff_cents"] == 0
    assert totals["outstanding_cents"] == 10_000
    assert totals["damage_cents"] == 2_000
    assert totals["cleaning_cents"] == 500
    assert totals["returned_deposit_outstanding_cents"] == 30_000
    assert totals["at_risk_count"] == 0


def test_payment_risk_concentration_and_service_quality(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")
    _february_ledger(db, capsys)

    # Judged 91 days after the run, CUST-1's unpaid 100.00 is a lot
    # over ninety days old: full arrears points, exposure and
    # overdue shares of 100.00 against 225.00 billed, and the same
    # share not paid in cash within thirty days. CUST-2 paid in
    # full at once and scores nothing.
    as_of = stamp(datetime.now(timezone.utc) + timedelta(days=91))
    risk = report_cli(db, capsys, "customer-payment-risk", "--at", as_of)
    rows = {row["customer_code"]: row for row in risk["customers"]}
    slow = rows["CUST-1"]
    assert slow["rank"] == 1
    assert slow["band"] == "high"
    assert slow["risk_score"] == 58.89
    assert slow["components"] == {
        "arrears_age": 30.0,
        "exposure": 11.11,
        "settlement_speed": 8.89,
        "writeoff_history": 0.0,
        "overdue_share": 8.89,
    }
    assert slow["balance_cents"] == 10_000
    assert slow["open_cents"] == 10_000
    assert slow["unallocated_cents"] == 0
    assert slow["overdue_cents"] == 10_000
    assert slow["paid_within_30_cents"] == 12_500
    assert slow["paid_within_30_percent"] == 55.56
    assert slow["deposit_custody_cents"] == 30_000
    assert slow["expected_loss_cents"] == 5_889
    prompt = rows["CUST-2"]
    assert prompt["band"] == "low"
    assert prompt["risk_score"] == 0.0
    assert prompt["balance_cents"] == 0
    assert prompt["expected_loss_cents"] == 0
    totals = risk["totals"]
    assert totals["customer_count"] == 2
    assert totals["rated_count"] == 2
    assert totals["average_score"] == 29.44
    assert totals["median_score"] == 29.44
    assert totals["gross_billed_cents"] == 26_500
    assert totals["balance_owed_cents"] == 10_000
    assert totals["overdue_cents"] == 10_000
    assert totals["writeoff_cents"] == 0
    assert totals["expected_loss_cents"] == 5_889
    assert totals["watchlist_count"] == 1
    assert [entry["customer_code"] for entry in risk["watchlist"]] == ["CUST-1"]

    # Dependency: CUST-1 is 225.00 of the 265.00 net revenue and
    # all of the receivables, with no forward pipeline, so the
    # score renormalises over revenue and receivables alone.
    # Custody is reported beside the score, never inside it.
    concentration = report_cli(db, capsys, "customer-concentration", *WIDE_REPORT_WINDOW)
    totals = concentration["totals"]
    assert totals["customer_count"] == 2
    assert totals["net_cents"] == 26_500
    assert totals["positive_net_cents"] == 26_500
    assert totals["receivables_cents"] == 10_000
    assert totals["credit_balances_cents"] == 0
    assert totals["custody_cents"] == 30_000
    assert totals["pipeline_cents"] == 0
    assert concentration["watchlist"] == ["CUST-1"]
    first, second = concentration["customers"]
    assert first["customer_code"] == "CUST-1"
    assert first["net_cents"] == 22_500
    assert first["positive_net_share_percent"] == 84.91
    assert first["receivables_share_percent"] == 100.0
    assert first["custody_cents"] == 30_000
    assert first["dependency_percent"] == 89.94
    assert first["band"] == "dominant"
    assert second["customer_code"] == "CUST-2"
    assert second["dependency_percent"] == 10.06
    assert second["band"] == "moderate"
    lose_one = concentration["scenarios"]["lose_top_1"]
    assert lose_one["customer_codes"] == ["CUST-1"]
    assert lose_one["lost_net_cents"] == 22_500
    assert lose_one["remaining_net_cents"] == 4_000
    assert lose_one["lost_receivables_cents"] == 10_000

    # Service quality cohorts by return. Neither customer answered
    # a survey and no delivery ran, so those components renormalise
    # out instead of punishing silence: CUST-1 loses only condition
    # points for its friction, CUST-2 is perfect on the evidence.
    service = report_cli(db, capsys, "customer-service-quality", *FEBRUARY)
    rows = {row["customer_code"]: row for row in service["customers"]}
    assert rows["CUST-1"]["score"] == 94.44
    assert rows["CUST-1"]["band"] == "excellent"
    assert rows["CUST-1"]["components"]["satisfaction"] is None
    assert rows["CUST-1"]["components"]["condition_friction"] == 17.5
    assert rows["CUST-1"]["components"]["billing_fairness"] == 15.0
    assert rows["CUST-1"]["components"]["delivery_reliability"] is None
    assert rows["CUST-1"]["components"]["dispute_free"] == 10.0
    assert rows["CUST-1"]["reasons"] == ["no_surveys"]
    assert rows["CUST-2"]["score"] == 100.0
    assert rows["CUST-2"]["band"] == "excellent"
    totals = service["totals"]
    assert totals["customers"] == 2
    assert totals["rated_customers"] == 2
    assert totals["completed_rentals"] == 2
    assert totals["surveys"] == 0
    assert totals["survey_coverage_percent"] == 0.0
    assert totals["average_score"] == 97.22
    assert totals["worst_customer"] == "CUST-1"
    assert totals["quoted_cents"] == 24_000
    assert totals["friction_cents"] == 2_500
    assert totals["watchlist_count"] == 0


def test_availability_inventory_and_renewal_over_one_booking(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")
    seed_cli(db, capsys, assets=FLEET)

    # The generator is confirmed out for the first two days of a
    # future week; the drill has nothing booked.
    today = datetime.now(timezone.utc).date()
    monday = today + timedelta(days=(7 - today.weekday()) % 7 + 7)
    start = datetime.combine(monday, time(9), tzinfo=timezone.utc)
    reservation = create_reservation_cli(
        db, capsys, "CUST-1", stamp(start), stamp(start + timedelta(days=2)), "GEN-1"
    )
    confirm_reservation_cli(db, capsys, str(reservation["id"]))

    # At the booking's first instant the generator is reserved, not
    # available; over the default fourteen-day horizon it is free
    # for twelve of the fourteen days and the drill for all of them.
    availability = report_cli(db, capsys, "fleet-availability", "--at", stamp(start))
    totals = availability["totals"]
    assert totals["asset_count"] == 2
    assert totals["state_counts"] == {
        "available": 1,
        "reserved": 1,
        "transfer_planned": 0,
        "in_transit": 0,
        "in_maintenance": 0,
        "out_on_hire": 0,
    }
    assert totals["available_now_count"] == 1
    assert totals["available_now_percent"] == 50.0
    assert totals["overdue_count"] == 0
    assert totals["available_asset_days"] == 26.0
    assert totals["capacity_asset_days"] == 28.0
    assert totals["availability_percent"] == 92.86
    assert totals["replacement_cents"] == 545_000
    assert totals["available_replacement_cents"] == 45_000
    by_code = {row["asset_code"]: row for row in availability["assets"]}
    assert by_code["GEN-1"]["state"] == "reserved"
    assert by_code["GEN-1"]["available_now"] is False
    assert by_code["GEN-1"]["available_days"] == 12.0
    assert by_code["GEN-1"]["available_from"] == stamp(start + timedelta(days=2))
    assert by_code["DRILL-1"]["state"] == "available"
    assert by_code["DRILL-1"]["available_days"] == 14.0
    assert by_code["DRILL-1"]["availability_percent"] == 100.0

    # Inventory is physical position, not bookability: a reserved
    # asset that has not gone out is still on hand, so both piles
    # sit in the one depot and partition its fleet exactly.
    inventory = report_cli(db, capsys, "depot-inventory", "--at", stamp(start))
    totals = inventory["totals"]
    assert totals["homed"] == {
        "count": 2,
        "replacement_cents": 545_000,
        "daily_rate_cents": 14_000,
    }
    assert totals["on_hand"]["count"] == 2
    assert totals["on_hand"]["replacement_cents"] == 545_000
    assert totals["out_on_hire"]["count"] == 0
    assert totals["in_transit_out"]["count"] == 0
    assert totals["on_hand_share_percent"] == 100.0
    assert totals["overdue_out_count"] == 0
    depot = inventory["depots"][0]
    assert depot["code"] == "MAIN"
    assert depot["on_hand_available"]["daily_rate_cents"] == 14_000
    piles = sum(depot[name]["count"] for name in ("on_hand", "out_on_hire", "in_transit_out"))
    assert piles == depot["homed"]["count"]

    # Both assets entered service at registration, so against a
    # ten-year planning life nothing falls due inside a five-year
    # horizon and the whole replacement value sits beyond it.
    renewal = report_cli(
        db,
        capsys,
        "fleet-renewal",
        "--at",
        stamp(start),
        "--life-years",
        "10",
        "--horizon-years",
        "5",
    )
    totals = renewal["totals"]
    assert totals["asset_count"] == 2
    assert totals["replacement_cents"] == 545_000
    assert totals["overdue_count"] == 0
    assert totals["due_within_horizon_count"] == 0
    assert totals["due_within_horizon_cents"] == 0
    assert totals["beyond_horizon_cents"] == 545_000
    assert totals["due_total_cents"] == 0
    assert totals["due_share_percent"] == 0.0
    assert totals["annualised_budget_cents"] == 0.0
    schedule = {row["bucket"]: row for row in renewal["schedule"]}
    assert schedule["beyond_horizon"]["asset_count"] == 2
    assert schedule["beyond_horizon"]["replacement_cents"] == 545_000
    assert schedule["beyond_horizon"]["share_percent"] == 100.0
    assert schedule["beyond_horizon"]["cumulative_cents"] == 545_000
    assert schedule["beyond_horizon"]["cumulative_share_percent"] == 100.0
    assert sum(row["asset_count"] for row in renewal["schedule"]) == 2
    assert {row["bucket"] for row in renewal["assets"]} == {"beyond_horizon"}
