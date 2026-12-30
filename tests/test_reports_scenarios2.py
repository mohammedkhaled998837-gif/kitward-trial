"""Newer analytical reports end to end through the CLI, exact figures.

Three stories over the reports added after the first scenario suite:
a profit waterfall, revenue concentration and working capital that
must agree with revenue and balances to the cent; demand patterns,
fleet mix and service compliance over one booked fortnight; and a
January cohort read back as retention and RFM segments.

Charges and payments are stamped when they are recorded, so money
windows are deliberately wide and instants that judge recorded money
sit just after the run; hire windows themselves are exact.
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
    create_service_plan_cli,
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


def test_waterfall_concentration_and_capital_agree(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")
    seed_cli(db, capsys, assets=FLEET)
    add_customer_cli(db, capsys, "CUST-2", "Beta Sites")

    # CUST-1: charges 325.00, pays 125.00, 300.00 of deposit still
    # held. CUST-2: charges 50.00, settled in full, deposit back.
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
        at="2026-02-05T10:00:00Z",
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
    ok(
        db,
        capsys,
        "rental",
        "charge",
        str(rental_two),
        "--kind",
        "other",
        "--amount",
        "10.00",
        "--note",
        "Fuel top-up",
    )
    pay_rental_cli(db, capsys, "CUST-2", str(rental_two), "50.00", "card")
    refund_deposit_cli(db, capsys, str(rental_two), "200.00")

    # Completed maintenance starting in the window costs 75.00.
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

    revenue = report_cli(db, capsys, "revenue", *WIDE_REPORT_WINDOW)
    assert revenue["total_cents"] == 37_500
    assert revenue["charge_count"] == 6

    # The waterfall walks the same 375.00 down to 300.00 operating
    # profit; no credits and no write-offs disturb the walk.
    waterfall = report_cli(db, capsys, "profit-waterfall", *WIDE_REPORT_WINDOW)
    assert waterfall["band"] == "profitable"
    assert waterfall["flags"] == []
    totals = waterfall["totals"]
    assert totals["gross_billed_revenue_cents"] == 37_500
    assert totals["credits_cents"] == 0
    assert totals["net_revenue_cents"] == revenue["total_cents"]
    assert totals["maintenance_cost_cents"] == 7_500
    assert totals["gross_profit_cents"] == 30_000
    assert totals["writeoff_cents"] == 0
    assert totals["operating_profit_cents"] == 30_000
    assert totals["credit_rate_percent"] == 0.0
    assert totals["gross_margin_percent"] == 80.0
    assert totals["operating_margin_percent"] == 80.0
    assert totals["charge_count"] == revenue["charge_count"]
    assert [step["amount_cents"] for step in waterfall["steps"]] == [
        37_500,
        0,
        37_500,
        -7_500,
        30_000,
        0,
        30_000,
    ]
    assert [step["cumulative_cents"] for step in waterfall["steps"]] == [
        37_500,
        37_500,
        37_500,
        30_000,
        30_000,
        30_000,
        30_000,
    ]
    depot = waterfall["by_depot"][0]
    assert depot["depot_code"] == "MAIN"
    assert depot["operating_profit_cents"] == 30_000
    assert depot["share_of_operating_profit_percent"] == 100.0

    # One customer is 86.67% of gross billed: highly concentrated,
    # HHI the sum of the two squared shares.
    concentration = report_cli(db, capsys, "revenue-concentration", *WIDE_REPORT_WINDOW)
    assert concentration["totals"]["gross_cents"] == 37_500
    assert concentration["totals"]["net_cents"] == revenue["total_cents"]
    customer = concentration["dimensions"]["customer"]
    assert customer["hhi"] == 7688.89
    assert customer["band"] == "highly_concentrated"
    assert customer["top"]["top_1"] == {
        "entity_count": 1,
        "codes": ["CUST-1"],
        "gross_cents": 32_500,
        "gross_share_percent": 86.67,
    }
    assert customer["pareto"] == {
        "entities_to_50_percent": 1,
        "entities_to_80_percent": 1,
        "entities_to_90_percent": 2,
    }

    # Working capital just after recording: 200.00 receivable against
    # 300.00 of deposit custody owed back — strained, and custody is
    # a liability here, never netted against the receivable.
    as_of = stamp(datetime.now(timezone.utc) + timedelta(days=1))
    capital = report_cli(db, capsys, "working-capital", "--at", as_of)
    totals = capital["totals"]
    assert totals["receivables_cents"] == 20_000
    assert totals["customer_credit_cents"] == 0
    assert totals["net_receivables_cents"] == 20_000
    assert totals["deposit_custody_held_cents"] == 30_000
    assert totals["current_assets_cents"] == 20_000
    assert totals["current_liabilities_cents"] == 30_000
    assert totals["net_working_capital_cents"] == -10_000
    assert totals["current_ratio"] == 0.67
    assert totals["band"] == "strained"
    assert totals["custody_coverage_ratio"] == 0.67
    assert totals["trailing_billed_gross_cents"] == 37_500
    assert totals["trailing_billed_net_cents"] == 37_500
    assert totals["trailing_charge_count"] == 6
    # 200.00 owed on 375.00 billed over 365 days.
    assert totals["days_sales_outstanding"] == 194.67
    assert totals["receivables_percent_of_trailing_billed"] == 53.33
    assert totals["net_working_capital_percent_of_trailing_billed"] == -26.67
    assert capital["purchase_obligations"]["total_cents"] == 0


def test_demand_fleet_mix_and_service_compliance(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")
    seed_cli(db, capsys, assets=FLEET)

    # The next Monday at least a week out, so the fleet is registered
    # before the window and capacity is the whole fortnight.
    today = datetime.now(timezone.utc).date()
    monday = today + timedelta(days=(7 - today.weekday()) % 7 + 7)
    start = datetime.combine(monday, time.min, tzinfo=timezone.utc)
    nine = start + timedelta(hours=9)
    window = window_cli_args(stamp(start), stamp(start + timedelta(days=14)))

    # Four asset-days of Monday 09:00 demand, quoted 340.00 in all:
    # the generator twice, the drill once, overlapping on day one.
    for asset, begins, ends in (
        ("GEN-1", nine, nine + timedelta(days=2)),
        ("DRILL-1", nine, nine + timedelta(days=1)),
        ("GEN-1", nine + timedelta(days=7), nine + timedelta(days=8)),
    ):
        reservation = create_reservation_cli(
            db, capsys, "CUST-1", stamp(begins), stamp(ends), asset
        )
        confirm_reservation_cli(db, capsys, str(reservation["id"]))

    demand = report_cli(db, capsys, "demand-patterns", *window)
    assert demand["peak_hour"] == 9
    assert demand["peak_weekday"] == "Monday"
    assert demand["modal_duration_band"] == "1_to_3d"
    totals = demand["totals"]
    assert totals["reservations"] == 3
    assert totals["lines"] == 3
    assert totals["distinct_assets"] == 2
    assert totals["distinct_customers"] == 1
    assert totals["asset_seconds"] == 4 * 86_400
    assert totals["asset_days"] == 4.0
    assert totals["quoted_cents"] == 34_000
    assert totals["average_duration_seconds"] == 115_200.0
    assert totals["median_duration_seconds"] == 86_400.0
    assert totals["quoted_cents_per_asset_day"] == 8_500.0
    assert totals["weekend_starts"] == 0
    assert totals["business_hours_starts"] == 3
    assert totals["business_hours_start_share_percent"] == 100.0
    hour_nine = next(row for row in demand["hours"] if row["hour"] == 9)
    assert hour_nine["reservations"] == 3
    assert hour_nine["quoted_cents"] == 34_000
    assert hour_nine["quoted_share_percent"] == 100.0

    # Four asset-days over a two-asset fortnight is 14.29%
    # utilisation, but the Monday overlap peaks at both assets, so
    # the recommended fleet holds at two despite the quiet average.
    mix = report_cli(db, capsys, "fleet-mix", *window)
    entry = mix["categories"][0]
    assert entry["category_code"] == "TOOLS"
    assert entry["rentable_fleet"] == 2
    assert entry["capacity_seconds"] == 28 * 86_400
    assert entry["booked_seconds"] == 4 * 86_400
    assert entry["demand_asset_days"] == 4.0
    assert entry["average_concurrent_demand"] == 0.29
    assert entry["peak_concurrent_demand"] == 2
    assert entry["utilisation_percent"] == 14.29
    assert entry["required_for_target"] == 1
    assert entry["required_for_peak"] == 2
    assert entry["recommended_fleet"] == 2
    assert entry["action"] == "hold"
    assert entry["projected_utilisation_percent"] == 14.29
    assert entry["revenue_cents"] == 0
    assert entry["capital_delta_cents"] == 0
    assert mix["totals"]["rentable_fleet"] == 2
    assert mix["totals"]["recommended_fleet"] == 2
    assert mix["totals"]["utilisation_percent"] == 14.29

    # Service plans judged tomorrow: the generator is ten days past
    # its thirty-day interval, the drill has twenty days in hand.
    as_of = datetime.now(timezone.utc) + timedelta(days=1)
    for asset, last_done in (
        ("GEN-1", as_of - timedelta(days=40)),
        ("DRILL-1", as_of - timedelta(days=10)),
    ):
        create_service_plan_cli(
            db,
            capsys,
            asset,
            name="Monthly service",
            interval_days="30",
            last_done_at=stamp(last_done),
        )
    compliance = report_cli(db, capsys, "service-compliance", "--at", stamp(as_of))
    totals = compliance["totals"]
    assert totals["judged_plan_count"] == 2
    assert totals["overdue_count"] == 1
    assert totals["compliant_count"] == 1
    assert totals["compliance_percent"] == 50.0
    assert totals["on_schedule_percent"] == 50.0
    assert totals["plan_coverage_percent"] == 100.0
    assert totals["action_required_count"] == 1
    assert totals["most_overdue_asset_code"] == "GEN-1"
    assert totals["next_due_at"] == stamp(as_of + timedelta(days=20))
    assert [row["asset_code"] for row in compliance["action_required"]] == ["GEN-1"]


def test_january_cohort_retention_and_segments(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")
    seed_cli(db, capsys, assets=FLEET)
    add_customer_cli(db, capsys, "CUST-2", "Beta Sites")

    # Both customers first hire in January; only CUST-1 returns in
    # February. Every hire is paid and its deposit refunded in full.
    for customer, asset, begins, ends, deposit, charge in (
        (
            "CUST-1",
            "GEN-1",
            "2026-01-05T09:00:00Z",
            "2026-01-06T09:00:00Z",
            "500.00",
            "100.00",
        ),
        (
            "CUST-2",
            "DRILL-1",
            "2026-01-12T09:00:00Z",
            "2026-01-13T09:00:00Z",
            "200.00",
            "40.00",
        ),
        (
            "CUST-1",
            "GEN-1",
            "2026-02-05T09:00:00Z",
            "2026-02-06T09:00:00Z",
            "500.00",
            "100.00",
        ),
    ):
        _, rental = hire_cli(db, capsys, customer, begins, ends, asset, deposit=deposit)
        return_rental_cli(db, capsys, str(rental), at=ends)
        # Returned assets sit in turnaround until marked ready.
        ok(db, capsys, "turnaround", "ready", asset, "--at", ends)
        settle_rental_cli(db, capsys, customer, str(rental), charge, "card", deposit)

    # Judged at New Year, when every 2026 month is complete and the
    # recorded charges are all inside the judged past.
    retention = report_cli(db, capsys, "customer-retention", "--at", "2027-01-01T00:00:00Z")
    assert [row["cohort"] for row in retention["cohorts"]] == ["2026-01"]
    january = retention["cohorts"][0]
    assert january["cohort_size"] == 2
    assert january["customer_codes"] == ["CUST-1", "CUST-2"]
    assert january["repeat_customers"] == 1
    assert january["repeat_rate_percent"] == 50.0
    assert january["rentals"] == 3
    assert january["spend_cents"] == 24_000
    cells = january["cells"]
    assert cells[0]["period"] == "2026-01"
    assert cells[0]["complete"] is True
    assert cells[0]["retained_customers"] == 2
    assert cells[0]["retention_percent"] == 100.0
    assert cells[0]["rentals"] == 2
    assert cells[0]["spend_cents"] == 14_000
    assert cells[1]["period"] == "2026-02"
    assert cells[1]["retained_customers"] == 1
    assert cells[1]["retention_percent"] == 50.0
    assert cells[1]["rentals"] == 1
    assert cells[1]["spend_cents"] == 10_000
    assert all(cell["retained_customers"] == 0 for cell in cells[2:12])
    # The partial current month is shown but never enters by_offset.
    assert cells[12]["period"] == "2027-01"
    assert cells[12]["complete"] is False
    assert [row["offset"] for row in retention["by_offset"]] == list(range(12))
    assert retention["by_offset"][0]["retention_percent"] == 100.0
    assert retention["by_offset"][1]["retention_percent"] == 50.0
    assert retention["by_offset"][1]["spend_cents"] == 10_000
    totals = retention["totals"]
    assert totals["customer_count"] == 2
    assert totals["cohort_customer_count"] == 2
    assert totals["never_rented_count"] == 0
    assert totals["completed_rentals"] == 3
    assert totals["spend_cents"] == 24_000
    assert totals["repeat_rate_percent"] == 50.0
    assert totals["average_active_months"] == 1.5
    assert totals["spend_per_cohort_customer_cents"] == 12_000.0

    # The same history as RFM: CUST-1 leads on recency, frequency
    # and money, so with two rated customers the scores are the
    # ladder's ends — champions against lost.
    segments = report_cli(db, capsys, "customer-segments", "--at", "2027-01-01T00:00:00Z")
    first, second = segments["customers"]
    assert first["customer_code"] == "CUST-1"
    assert first["rank"] == 1
    assert first["recency_days"] == 328
    assert first["completed_rentals"] == 2
    assert first["monetary_cents"] == 20_000
    assert first["rfm_cell"] == "555"
    assert first["segment"] == "champions"
    assert second["customer_code"] == "CUST-2"
    assert second["rank"] == 2
    assert second["recency_days"] == 352
    assert second["completed_rentals"] == 1
    assert second["monetary_cents"] == 4_000
    assert second["rfm_cell"] == "111"
    assert second["segment"] == "lost"
    totals = segments["totals"]
    assert totals["customer_count"] == 2
    assert totals["rated_customer_count"] == 2
    assert totals["never_rented_count"] == 0
    assert totals["completed_rentals"] == 3
    assert totals["monetary_cents"] == retention["totals"]["spend_cents"]
    assert totals["champions_count"] == 1
    assert totals["segment_counts"]["lost"] == 1
