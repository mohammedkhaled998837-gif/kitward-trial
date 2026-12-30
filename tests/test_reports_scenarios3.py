"""Newest analytical reports end to end through the CLI, exact figures.

Three stories over the reports added after the second scenario
suite: margin analysis, revenue quality and rental profitability
agreeing on one February ledger; acquisition and the customer value
matrix over a January cohort; and idle ageing beside the utilisation
gap and depot load balance.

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


def test_margin_quality_and_rental_profitability_agree(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")
    seed_cli(db, capsys, assets=FLEET)
    add_customer_cli(db, capsys, "CUST-2", "Beta Sites")

    # CUST-1: 225.00 charged, 125.00 paid, 300.00 deposit held.
    # CUST-2: 40.00 charged and settled, deposit back in full.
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

    # Completed maintenance starting in February costs 75.00.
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
    assert revenue["total_cents"] == 26_500
    assert revenue["charge_count"] == 4

    # Margin analysis walks the same 265.00 down by the 75.00 of
    # completed maintenance; the prior equal window is empty.
    margin = report_cli(db, capsys, "margin-analysis", *WIDE_REPORT_WINDOW)
    figures = margin["totals"]
    assert figures["gross_billed_revenue_cents"] == 26_500
    assert figures["credits_cents"] == 0
    assert figures["net_revenue_cents"] == revenue["total_cents"]
    assert figures["maintenance_cost_cents"] == 7_500
    assert figures["gross_profit_cents"] == 19_000
    assert figures["operating_profit_cents"] == 19_000
    assert figures["operating_margin_percent"] == 71.7
    assert margin["prior_totals"]["net_revenue_cents"] == 0
    assert margin["comparison"]["operating_profit_delta_cents"] == 19_000
    assert margin["comparison"]["net_revenue_delta_cents"] == 26_500

    # Revenue quality: 240.00 core, 25.00 friction, 165.00 collected
    # of 265.00 net, custody memoised and never counted as cash.
    as_of = stamp(datetime.now(timezone.utc) + timedelta(days=1))
    quality = report_cli(db, capsys, "revenue-quality", *WIDE_REPORT_WINDOW, "--at", as_of)
    totals = quality["totals"]
    assert totals["gross_cents"] == 26_500
    assert totals["net_cents"] == revenue["total_cents"]
    assert totals["core_net_cents"] == 24_000
    assert totals["friction_net_cents"] == 2_500
    assert totals["cash_collected_cents"] == 16_500
    assert totals["outstanding_cents"] == 10_000
    assert totals["deposit_memo_cents"] == 110_000
    assert totals["charge_count"] == revenue["charge_count"]
    assert totals["rental_count"] == 2
    # Collection 40*165/265 and core 20*240/265, leakage full marks,
    # no repeat customers yet: 63.02, fair.
    assert quality["quality"]["score"] == 63.02
    assert quality["quality"]["band"] == "fair"
    assert quality["quality"]["collection_percent"] == 62.26

    # Rental profitability cohorts by checkout: February's two hires
    # net the same 265.00, less 2.86 of modelled depreciation.
    profitability = report_cli(
        db,
        capsys,
        "rental-profitability",
        *window_cli_args("2026-02-01T00:00:00Z", "2026-03-01T00:00:00Z"),
    )
    totals = profitability["totals"]
    assert totals["rental_count"] == 2
    assert totals["returned_count"] == 2
    assert totals["profitable_count"] == 2
    assert totals["net_revenue_cents"] == revenue["total_cents"]
    assert totals["depreciation_cents"] == 286
    assert totals["profit_cents"] == 26_214
    assert totals["margin_percent"] == 98.92
    assert totals["outstanding_cents"] == 10_000


def test_acquisition_and_value_matrix_over_january_cohort(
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

    # Judged at New Year: both registered customers acquired, three
    # completed rentals worth 240.00, half of them repeat business.
    acquisition = report_cli(db, capsys, "customer-acquisition", "--at", "2027-01-01T00:00:00Z")
    totals = acquisition["totals"]
    assert totals["registered_customers"] == 2
    assert totals["acquired_customers"] == 2
    assert totals["waiting_customers"] == 0
    assert totals["conversion_percent"] == 100.0
    assert totals["completed_rentals"] == 3
    assert totals["revenue_cents"] == 24_000
    assert totals["repeat_rate_percent"] == 50.0

    # The value matrix puts both in the high band — each is at
    # least a tenth of rated lifetime value — and both are new.
    matrix = report_cli(db, capsys, "customer-value-matrix", "--at", "2027-01-01T00:00:00Z")
    totals = matrix["totals"]
    assert totals["rated_customer_count"] == 2
    assert totals["unrated_customer_count"] == 0
    assert totals["rated_value_cents"] == 24_000
    assert totals["value_cents"] == 24_000
    first, second = matrix["customers"]
    assert first["customer_code"] == "CUST-1"
    assert first["value_cents"] == 20_000
    assert first["value_share_percent"] == 83.33
    assert first["value_band"] == "high"
    assert first["trend"] == "new"
    assert first["cell"] == "emerging_key"
    assert second["customer_code"] == "CUST-2"
    assert second["value_cents"] == 4_000
    assert second["value_share_percent"] == 16.67
    assert second["value_band"] == "high"
    assert second["cell"] == "emerging_key"
    stars = next(cell for cell in matrix["cells"] if cell["cell"] == "emerging_key")
    assert stars["customer_count"] == 2
    assert stars["value_cents"] == 24_000


def test_ageing_utilisation_gap_and_load_balance(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")
    seed_cli(db, capsys, assets=FLEET)

    # February hires, settled in full; nothing since.
    for asset, begins, ends, deposit, charge in (
        ("GEN-1", "2026-02-02T09:00:00Z", "2026-02-04T09:00:00Z", "500.00", "200.00"),
        ("DRILL-1", "2026-02-02T09:00:00Z", "2026-02-03T09:00:00Z", "200.00", "40.00"),
    ):
        _, rental = hire_cli(db, capsys, "CUST-1", begins, ends, asset, deposit=deposit)
        return_rental_cli(db, capsys, str(rental), at=ends)
        settle_rental_cli(db, capsys, "CUST-1", str(rental), charge, "card", deposit)

    # By the following July both assets are dead stock: 512 and 513
    # idle days, the whole fleet's replacement value at risk.
    ageing = report_cli(db, capsys, "asset-ageing", "--at", "2027-07-01T09:00:00Z")
    totals = ageing["totals"]
    assert totals["asset_count"] == 2
    assert totals["stale_count"] == 2
    assert totals["stale_share_percent"] == 100.0
    assert totals["replacement_cents"] == 545_000
    assert totals["capital_at_risk_cents"] == 545_000
    assert totals["capital_at_risk_share_percent"] == 100.0
    assert totals["mean_idle_days"] == 512.5
    assert totals["median_idle_days"] == 512.5
    assert totals["forgone_list_cents"] == 7_172_000
    assert totals["stalest_asset_code"] == "DRILL-1"
    drill, generator = ageing["assets"]
    assert drill["asset_code"] == "DRILL-1"
    assert drill["idle_days"] == 513.0
    assert drill["bucket"] == "dead"
    assert drill["forgone_list_cents"] == 2_052_000
    assert generator["idle_days"] == 512.0
    assert generator["forgone_list_cents"] == 5_120_000

    # A future fortnight with three booked asset-days: both assets
    # sit far under the 70% target, and the single depot carries
    # exactly its fair share of the load.
    today = datetime.now(timezone.utc).date()
    monday = today + timedelta(days=(7 - today.weekday()) % 7 + 7)
    start = datetime.combine(monday, time.min, tzinfo=timezone.utc)
    nine = start + timedelta(hours=9)
    window = window_cli_args(stamp(start), stamp(start + timedelta(days=14)))
    for asset, begins, ends in (
        ("GEN-1", nine, nine + timedelta(days=2)),
        ("DRILL-1", nine, nine + timedelta(days=1)),
    ):
        reservation = create_reservation_cli(
            db, capsys, "CUST-1", stamp(begins), stamp(ends), asset
        )
        confirm_reservation_cli(db, capsys, str(reservation["id"]))

    gap = report_cli(db, capsys, "asset-utilization-gap", *window)
    totals = gap["totals"]
    assert totals["exposure_seconds"] == 28 * 86_400
    assert totals["booked_seconds"] == 3 * 86_400
    assert totals["utilisation_percent"] == 10.71
    assert totals["gap_seconds"] == 1_434_240
    assert totals["lost_revenue_estimate_cents"] == 113_200
    by_code = {row["asset_code"]: row for row in gap["assets"]}
    assert by_code["GEN-1"]["utilisation_percent"] == 14.29
    assert by_code["GEN-1"]["gap_seconds"] == 673_920
    assert by_code["GEN-1"]["band"] == "below"
    assert by_code["DRILL-1"]["utilisation_percent"] == 7.14
    assert by_code["DRILL-1"]["gap_seconds"] == 760_320

    balance = report_cli(db, capsys, "depot-load-balance", *window)
    assert balance["balance"]["verdict"] == "balanced"
    assert balance["balance"]["imbalance_percent"] == 0.0
    depot = balance["depots"][0]
    assert depot["depot_code"] == "MAIN"
    assert depot["capacity_seconds"] == 28 * 86_400
    assert depot["booked_seconds"] == 3 * 86_400
    assert depot["busy_percent"] == 10.71
    assert depot["load_index"] == 100.0
    assert depot["band"] == "balanced"
