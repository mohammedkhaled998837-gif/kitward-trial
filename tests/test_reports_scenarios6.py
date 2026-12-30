"""Demand, profit and utilisation trends end to end, exact figures.

Three stories over the trend reports added after the fifth
scenario suite: the demand trends reading one February's booked
lines five ways; the profit trends over the same February, where
charges recorded outside the month leave maintenance and capital
wear as the whole story; and the utilisation trends over a later
quiet month, where exposure splits exactly into idle time.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import (
    DRILL_CLI_ASSET,
    GENERATOR_CLI_ASSET,
    cli_ok,
    hire_cli,
    report_cli,
    return_rental_cli,
    schedule_maintenance_cli,
    seed_cli,
    window_cli_args,
)
from conftest import cli_ok as ok

FLEET = (GENERATOR_CLI_ASSET, DRILL_CLI_ASSET)
FEBRUARY = window_cli_args("2026-02-01T00:00:00Z", "2026-03-01T00:00:00Z")
JANUARY_2027 = window_cli_args("2027-01-01T00:00:00Z", "2027-02-01T00:00:00Z")
DAY = 86_400


def _february_ledger(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    """Two February hires and one completed maintenance order.

    CUST-1 hires the whole kit (generator and drill) for two days
    and returns it with damage and cleaning; CUST-2 hires the
    generator alone for three days. Booked demand is therefore
    five generator-days and two drill-days, seven asset-days in
    all. Completed maintenance on the generator starting in
    February costs 75.00. Charges stamp when recorded, outside
    February, so February money reports see no revenue.
    """
    seed_cli(db, capsys, assets=FLEET)
    cli_ok(db, capsys, "customer", "add", "--code", "CUST-2", "--name", "Beta Sites")
    cli_ok(
        db,
        capsys,
        "kit",
        "create",
        "--code",
        "KIT-1",
        "--name",
        "Site kit",
        "--asset",
        "GEN-1",
        "--asset",
        "DRILL-1",
    )

    _, rental_one = hire_cli(
        db,
        capsys,
        "CUST-1",
        "2026-02-02T09:00:00Z",
        "2026-02-04T09:00:00Z",
        "GEN-1",
        "DRILL-1",
        deposit="700.00",
    )
    return_rental_cli(
        db,
        capsys,
        str(rental_one),
        at="2026-02-04T09:00:00Z",
        damage="20.00",
        cleaning="5.00",
    )
    # Returned assets sit in turnaround until marked ready.
    ok(db, capsys, "turnaround", "ready", "GEN-1", "--at", "2026-02-04T09:00:00Z")
    ok(db, capsys, "turnaround", "ready", "DRILL-1", "--at", "2026-02-04T09:00:00Z")

    _, rental_two = hire_cli(
        db,
        capsys,
        "CUST-2",
        "2026-02-09T09:00:00Z",
        "2026-02-12T09:00:00Z",
        "GEN-1",
        deposit="500.00",
    )
    return_rental_cli(db, capsys, str(rental_two), at="2026-02-12T09:00:00Z")

    code, order = schedule_maintenance_cli(
        db,
        capsys,
        "GEN-1",
        kind="service",
        starts_at="2026-02-16T09:00:00Z",
        ends_at="2026-02-17T09:00:00Z",
    )
    assert code == 0, order
    ok(db, capsys, "maintenance", "start", str(order["id"]))
    ok(db, capsys, "maintenance", "complete", str(order["id"]), "--cost", "75.00")


def test_demand_trends_read_the_same_booked_lines(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")
    _february_ledger(db, capsys)

    # Demand is gross booked line time clipped to February: five
    # generator-days plus two drill-days is seven asset-days, and
    # every demand view of the month totals the same seconds.
    asset = report_cli(db, capsys, "asset-demand-trend", *FEBRUARY)
    assert asset["totals"]["demand_seconds"] == 7 * DAY
    assert asset["totals"]["demand_asset_days"] == 7.0
    by_code = {row["asset_code"]: row for row in asset["assets"]}
    assert by_code["GEN-1"]["demand_seconds"] == 5 * DAY
    assert by_code["DRILL-1"]["demand_seconds"] == 2 * DAY
    assert sum(month["demand_seconds"] for month in asset["months"]) == 7 * DAY

    customer = report_cli(db, capsys, "customer-demand-trend", *FEBRUARY)
    assert customer["totals"]["demand_seconds"] == 7 * DAY
    by_code = {row["customer_code"]: row for row in customer["customers"]}
    # CUST-1 held two assets for two days; CUST-2 one for three.
    assert by_code["CUST-1"]["demand_seconds"] == 4 * DAY
    assert by_code["CUST-2"]["demand_seconds"] == 3 * DAY

    depot = report_cli(db, capsys, "depot-demand-trend", *FEBRUARY)
    assert depot["totals"]["demand_seconds"] == 7 * DAY
    assert depot["depots"][0]["depot_code"] == "MAIN"
    assert depot["depots"][0]["demand_seconds"] == 7 * DAY

    kit = report_cli(db, capsys, "kit-demand-trend", *FEBRUARY)
    assert kit["totals"]["demand_seconds"] == 7 * DAY
    assert kit["totals"]["demand_component_days"] == 7.0
    assert kit["kits"][0]["kit_code"] == "KIT-1"
    assert kit["kits"][0]["demand_seconds"] == 7 * DAY

    category = report_cli(db, capsys, "category-demand-trend", *FEBRUARY)
    assert category["totals"]["demand_seconds"] == 7 * DAY
    assert category["categories"][0]["category_code"] == "TOOLS"
    assert category["categories"][0]["demand_seconds"] == 7 * DAY


def test_profit_trends_in_the_maintenance_month(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")
    _february_ledger(db, capsys)

    # Charges were recorded outside February and the assets were
    # registered after it, so February revenue and exposure
    # depreciation are both exactly zero: the 75.00 maintenance
    # order is the whole loss in the asset, depot and category
    # views. The kit and customer views model wear differently,
    # below.
    asset = report_cli(db, capsys, "asset-profit-trend", *FEBRUARY)
    totals = asset["totals"]
    assert totals["net_revenue_cents"] == 0
    assert totals["maintenance_cents"] == 7_500
    assert totals["depreciation_cents"] == 0
    assert totals["operating_profit_cents"] == -7_500
    assert totals["profit_cents"] == -7_500
    by_code = {row["asset_code"]: row for row in asset["assets"]}
    assert by_code["GEN-1"]["profit_cents"] == -7_500
    assert by_code["DRILL-1"]["profit_cents"] == 0
    assert sum(month["profit_cents"] for month in asset["fleet_months"]) == -7_500

    depot = report_cli(db, capsys, "depot-profit-trend", *FEBRUARY)
    assert depot["totals"]["net_revenue_cents"] == 0
    assert depot["totals"]["operating_profit_cents"] == -7_500
    assert depot["depots"][0]["depot_code"] == "MAIN"
    assert depot["depots"][0]["operating_profit_cents"] == -7_500

    category = report_cli(db, capsys, "category-profit-trend", *FEBRUARY)
    assert category["totals"]["net_revenue_cents"] == 0
    assert category["totals"]["maintenance_cents"] == 7_500
    assert category["totals"]["depreciation_cents"] == 0
    assert category["totals"]["profit_cents"] == -7_500
    assert category["categories"][0]["category_code"] == "TOOLS"
    assert category["categories"][0]["profit_cents"] == -7_500

    # The kit view wears its components for the window itself:
    # 5,450.00 of replacement over 28 February days at ten 365-day
    # years is 41.81, on top of the same maintenance.
    kit = report_cli(db, capsys, "kit-profit-trend", *FEBRUARY)
    assert kit["totals"]["window_net_cents"] == 0
    assert kit["totals"]["kit_maintenance_cents"] == 7_500
    assert kit["totals"]["kit_depreciation_cents"] == 4_181
    assert kit["totals"]["kit_profit_cents"] == -11_681
    assert kit["kits"][0]["kit_code"] == "KIT-1"
    assert kit["kits"][0]["profit_cents"] == -11_681

    # The customer view charges capital wear for hire time
    # instead: replacement value straight-line over ten 365-day
    # years, rounded once per customer-month. CUST-1 held
    # 5,450.00 of kit for two days (298.63 of wear, 299 rounded);
    # CUST-2 held the 5,000.00 generator for three (410.96, 411).
    customer = report_cli(db, capsys, "customer-profit-trend", *FEBRUARY)
    totals = customer["totals"]
    assert totals["net_revenue_cents"] == 0
    assert totals["writeoff_cents"] == 0
    assert totals["depreciation_cents"] == 710
    assert totals["profit_cents"] == -710
    by_code = {row["customer_code"]: row for row in customer["customers"]}
    assert by_code["CUST-1"]["depreciation_cents"] == 299
    assert by_code["CUST-1"]["profit_cents"] == -299
    assert by_code["CUST-2"]["depreciation_cents"] == 411
    assert by_code["CUST-2"]["profit_cents"] == -411


def test_utilisation_trends_over_a_quiet_month(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")
    _february_ledger(db, capsys)

    # By January 2027 both assets are long registered and nothing
    # is booked, maintained or in transit, so each asset-month's
    # exposure is exactly 31 idle days and utilisation is a real
    # zero, not an unrated gap.
    depot = report_cli(db, capsys, "depot-utilization-trend", *JANUARY_2027)
    totals = depot["totals"]
    assert totals["asset_count"] == 2
    assert totals["exposure_seconds"] == 62 * DAY
    assert totals["booked_seconds"] == 0
    assert totals["maintenance_seconds"] == 0
    assert totals["transfer_seconds"] == 0
    assert totals["idle_seconds"] == 62 * DAY
    assert totals["utilization_percent"] == 0.0
    assert depot["depots"][0]["depot_code"] == "MAIN"
    assert depot["depots"][0]["exposure_seconds"] == 62 * DAY
    assert depot["depots"][0]["idle_seconds"] == 62 * DAY

    category = report_cli(db, capsys, "category-utilization-trend", *JANUARY_2027)
    totals = category["totals"]
    assert totals["exposure_seconds"] == 62 * DAY
    assert totals["booked_seconds"] == 0
    assert totals["idle_seconds"] == 62 * DAY
    assert totals["utilization_percent"] == 0.0
    assert category["categories"][0]["category_code"] == "TOOLS"
    assert category["categories"][0]["exposure_seconds"] == 62 * DAY

    asset = report_cli(db, capsys, "asset-utilization-trend", *JANUARY_2027)
    totals = asset["totals"]
    assert totals["exposure_seconds"] == 62 * DAY
    assert totals["booked_seconds"] == 0
    assert totals["idle_seconds"] == 62 * DAY
    by_code = {row["asset_code"]: row for row in asset["assets"]}
    assert by_code["GEN-1"]["exposure_seconds"] == 31 * DAY
    assert by_code["GEN-1"]["idle_seconds"] == 31 * DAY
    assert by_code["DRILL-1"]["exposure_seconds"] == 31 * DAY
    assert by_code["DRILL-1"]["idle_seconds"] == 31 * DAY
