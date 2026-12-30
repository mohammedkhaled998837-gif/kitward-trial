"""Trend scenarios through the CLI, exact figures throughout.

Three depot stories: booked utilisation and category demand rising
month by month, operating profit read across the months charges were
recorded and work started, and a kit going out whole one week and
broken up the next.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import (
    cli_ok,
    hire_cli,
    return_rental_cli,
    schedule_maintenance_cli,
    seed_cli,
    settle_rental_cli,
)

FLEET = (
    ("GEN-1", "Generator", "100.00", "500.00", "5000.00"),
    ("DRILL-1", "Rotary drill", "25.00", "100.00", "450.00"),
)

QUARTER = ("--from", "2027-01-01T00:00:00Z", "--to", "2027-04-01T00:00:00Z")
# Charges are recognised when recorded (today, December 2026),
# maintenance when it starts, so the profit window spans both.
SEASON = ("--from", "2026-12-01T00:00:00Z", "--to", "2027-04-01T00:00:00Z")
DAY = 86_400


def _hire_and_settle(
    db: str,
    capsys: pytest.CaptureFixture[str],
    starts_at: str,
    ends_at: str,
    *asset_codes: str,
    deposit: str,
    amount: str,
) -> None:
    _, rental_id = hire_cli(db, capsys, "CUST-1", starts_at, ends_at, *asset_codes, deposit=deposit)
    return_rental_cli(db, capsys, str(rental_id), at=ends_at)
    # A return queues turnaround; the shop marks it ready before the
    # next hire of the same asset can check out.
    for code in asset_codes:
        cli_ok(db, capsys, "turnaround", "ready", code, "--at", ends_at)
    settle_rental_cli(db, capsys, "CUST-1", str(rental_id), amount, "card", deposit)


def test_utilisation_and_demand_rising_month_by_month(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")
    seed_cli(db, capsys, assets=FLEET)

    # The generator is out two days in February and four in March;
    # the drill never moves. January is a silent month, a real zero.
    _hire_and_settle(
        db,
        capsys,
        "2027-02-01T09:00:00Z",
        "2027-02-03T09:00:00Z",
        "GEN-1",
        deposit="500.00",
        amount="200.00",
    )
    _hire_and_settle(
        db,
        capsys,
        "2027-03-01T09:00:00Z",
        "2027-03-05T09:00:00Z",
        "GEN-1",
        deposit="500.00",
        amount="400.00",
    )

    # Per asset: GEN-1 books 0, 2 and 4 days against 31, 28 and 31
    # exposed days; DRILL-1 is never booked.
    trend = cli_ok(db, capsys, "report", "asset-utilization-trend", *QUARTER)
    assets = {row["asset_code"]: row for row in trend["assets"]}
    gen = assets["GEN-1"]
    assert [month["booked_seconds"] for month in gen["months"]] == [0, 2 * DAY, 4 * DAY]
    assert [month["utilization_percent"] for month in gen["months"]] == [0.0, 7.14, 12.9]
    assert gen["booked_seconds"] == 6 * DAY
    assert gen["exposure_seconds"] == 90 * DAY
    assert gen["utilization_percent"] == 6.67
    assert gen["direction"] == "improving"
    drill = assets["DRILL-1"]
    assert drill["booked_seconds"] == 0
    assert drill["utilization_percent"] == 0.0
    assert "never_booked" in drill["reasons"]
    assert trend["totals"]["booked_seconds"] == 6 * DAY
    assert trend["totals"]["exposure_seconds"] == 180 * DAY

    # The depot read halves those percentages: the same six booked
    # days spread over both assets' exposure.
    depot = cli_ok(db, capsys, "report", "depot-utilization-trend", *QUARTER)
    main = depot["depots"][0]
    assert main["depot_code"] == "MAIN"
    assert [month["utilization_percent"] for month in main["months"]] == [0.0, 3.57, 6.45]
    assert main["utilization_percent"] == 3.33
    assert main["direction"] == "improving"

    # Category demand is the same booked time read as a rate, so the
    # short February is not punished: demand doubles, then doubles
    # again, and the direction is strong growth.
    demand = cli_ok(db, capsys, "report", "category-demand-trend", *QUARTER)
    tools = demand["categories"][0]
    assert tools["category_code"] == "TOOLS"
    assert [month["demand_asset_days"] for month in tools["months"]] == [0.0, 2.0, 4.0]
    assert tools["demand_seconds"] == 6 * DAY
    assert tools["share_percent"] == 100.0
    assert tools["direction"] == "strong_growth"
    assert demand["totals"]["demand_seconds"] == 6 * DAY
    assert demand["totals"]["fastest_growing_category"] == "TOOLS"


def test_profit_trend_across_recording_and_start_months(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")
    seed_cli(db, capsys, assets=FLEET)

    # Two generator days in February, then a 40.00 service. The
    # 200.00 charge is recorded today, in December; the service cost
    # lands in February, when the work starts.
    _hire_and_settle(
        db,
        capsys,
        "2027-02-01T09:00:00Z",
        "2027-02-03T09:00:00Z",
        "GEN-1",
        deposit="500.00",
        amount="200.00",
    )
    status, order = schedule_maintenance_cli(
        db,
        capsys,
        "GEN-1",
        kind="service",
        starts_at="2027-02-10T09:00:00Z",
        ends_at="2027-02-11T09:00:00Z",
        cost="40.00",
    )
    assert status == 0, order
    cli_ok(db, capsys, "maintenance", "start", str(order["id"]))
    done = cli_ok(db, capsys, "maintenance", "complete", str(order["id"]), "--cost", "40.00")
    assert done["status"] == "done"

    # Depot operating profit by month: December carries the revenue,
    # February the workshop cost, January and March are silent.
    trend = cli_ok(db, capsys, "report", "depot-profit-trend", *SEASON)
    main = trend["depots"][0]
    assert main["depot_code"] == "MAIN"
    assert [month["month"] for month in main["months"]] == [
        "2026-12",
        "2027-01",
        "2027-02",
        "2027-03",
    ]
    assert [month["net_revenue_cents"] for month in main["months"]] == [20_000, 0, 0, 0]
    assert [month["maintenance_cents"] for month in main["months"]] == [0, 0, 4_000, 0]
    assert [month["operating_profit_cents"] for month in main["months"]] == [
        20_000,
        0,
        -4_000,
        0,
    ]
    assert main["net_revenue_cents"] == 20_000
    assert main["operating_profit_cents"] == 16_000
    assert main["direction"] == "declining"
    assert trend["totals"]["operating_profit_cents"] == 16_000

    # The category trend walks the same cents and then subtracts
    # modelled depreciation, so its profit is the operating figure
    # less the wear, exactly.
    category = cli_ok(db, capsys, "report", "category-profit-trend", *SEASON)
    tools = {row["category_code"]: row for row in category["categories"]}["TOOLS"]
    assert tools["net_revenue_cents"] == 20_000
    assert tools["maintenance_cents"] == 4_000
    assert tools["depreciation_cents"] > 0
    assert tools["writeoff_cents"] == 0
    assert (
        tools["profit_cents"]
        == tools["net_revenue_cents"] - tools["maintenance_cents"] - tools["depreciation_cents"]
    )
    assert tools["profit_cents"] < main["operating_profit_cents"]


def test_kit_out_whole_then_broken_up_by_week(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")
    seed_cli(db, capsys, assets=FLEET)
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

    # Week of 1 February the kit goes out whole for two days
    # (200.00 + 50.00); the next week only the generator goes.
    _hire_and_settle(
        db,
        capsys,
        "2027-02-01T09:00:00Z",
        "2027-02-03T09:00:00Z",
        "GEN-1",
        "DRILL-1",
        deposit="600.00",
        amount="250.00",
    )
    _hire_and_settle(
        db,
        capsys,
        "2027-02-08T09:00:00Z",
        "2027-02-10T09:00:00Z",
        "GEN-1",
        deposit="500.00",
        amount="200.00",
    )

    # Judged at Monday 15 February over the default eight complete
    # weeks: two whole days, two partial days, the rest idle.
    trend = cli_ok(db, capsys, "report", "kit-utilization-trend", "--at", "2027-02-15T09:00:00Z")
    kit = trend["kits"][0]
    assert kit["kit_code"] == "KIT-1"
    assert len(kit["weeks"]) == 8
    assert kit["whole_kit_seconds"] == 2 * DAY
    assert kit["partial_seconds"] == 2 * DAY
    assert kit["idle_seconds"] == 52 * DAY
    assert kit["whole_kit_reservations"] == 1
    assert kit["partial_reservations"] == 1
    # Six booked component-days against 112 of capacity.
    assert kit["utilization_percent"] == 5.36
    assert kit["direction"] == "up"
    whole_week, partial_week = kit["weeks"][-2], kit["weeks"][-1]
    assert whole_week["whole_kit_seconds"] == 2 * DAY
    assert whole_week["partial_seconds"] == 0
    assert partial_week["whole_kit_seconds"] == 0
    assert partial_week["partial_seconds"] == 2 * DAY
    assert trend["totals"]["whole_kit_seconds"] == 2 * DAY
    assert trend["totals"]["partial_seconds"] == 2 * DAY
