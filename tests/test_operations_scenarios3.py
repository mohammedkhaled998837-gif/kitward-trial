"""More operations scenarios through the CLI, exact figures throughout.

Three depot stories: a waitlist entry turning a balanced capacity week
into a shortfall the fleet mix still calls hold, one repair day showing
up in reliability, and a transfer splitting counter throughput evenly
between two depots.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import (
    cli_ok,
    confirm_reservation_cli,
    create_reservation_cli,
    customer_balance_cli,
    hire_cli,
    return_rental_cli,
    seed_cli,
    settle_rental_cli,
)

FLEET = (
    ("GEN-1", "Generator", "100.00", "500.00", "5000.00"),
    ("DRILL-1", "Rotary drill", "25.00", "100.00", "450.00"),
)


def test_waitlist_demand_turns_balanced_week_into_shortfall(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")
    seed_cli(db, capsys, assets=FLEET)
    cli_ok(db, capsys, "customer", "add", "--code", "CUST-2", "--name", "Second Customer")

    # Both assets confirmed Monday to Wednesday: four asset-days of
    # demand, peak two, exactly the fleet on hand.
    for code in ("GEN-1", "DRILL-1"):
        booking = create_reservation_cli(
            db, capsys, "CUST-1", "2027-02-01T09:00:00Z", "2027-02-03T09:00:00Z", code
        )
        confirm_reservation_cli(db, capsys, str(booking["id"]))

    plan = cli_ok(
        db,
        capsys,
        "report",
        "capacity-planning",
        "--at",
        "2027-02-01T09:00:00Z",
        "--horizon-weeks",
        "1",
    )
    assert plan["horizon_start"] == "2027-02-01T00:00:00Z"
    assert plan["totals"]["max_weekly_shortfall_units"] == 0
    assert plan["totals"]["recommended_additional_units"] == 0
    cell = plan["cells"][0]
    assert cell["depot_code"] == "MAIN"
    assert cell["current_fleet"] == 2
    assert cell["action"] == "hold"
    week = cell["weeks"][0]
    assert week["demand_asset_days"] == 4.0
    assert week["peak_concurrent_demand"] == 2
    assert week["required_fleet"] == 2
    assert week["shortfall_units"] == 0
    assert week["surplus_units"] == 0
    assert week["utilisation_percent"] == 28.57
    assert week["status"] == "balanced"

    # Fleet mix reads the same week from confirmed demand alone: peak
    # two holds the recommended fleet at two, whatever the target says.
    mix = cli_ok(
        db,
        capsys,
        "report",
        "fleet-mix",
        "--from",
        "2027-02-01T00:00:00Z",
        "--to",
        "2027-02-08T00:00:00Z",
    )
    tools = mix["categories"][0]
    assert tools["category_code"] == "TOOLS"
    assert tools["rentable_fleet"] == 2
    assert tools["demand_asset_days"] == 4.0
    assert tools["peak_concurrent_demand"] == 2
    assert tools["utilisation_percent"] == 28.57
    assert tools["required_for_target"] == 1
    assert tools["recommended_fleet"] == 2
    assert tools["action"] == "hold"
    assert mix["totals"]["delta"] == 0

    # CUST-2 queues for the generator over the same days. Capacity
    # planning counts waiting demand, so the week is now one unit
    # short and the order-by date is already past at the default
    # fourteen-day lead time.
    cli_ok(
        db,
        capsys,
        "waitlist",
        "join",
        "--customer",
        "CUST-2",
        "--asset",
        "GEN-1",
        "--from",
        "2027-02-01T09:00:00Z",
        "--to",
        "2027-02-03T09:00:00Z",
    )
    plan = cli_ok(
        db,
        capsys,
        "report",
        "capacity-planning",
        "--at",
        "2027-02-01T09:00:00Z",
        "--horizon-weeks",
        "1",
    )
    cell = plan["cells"][0]
    week = cell["weeks"][0]
    assert week["waitlist_seconds"] == 2 * 86_400
    assert week["demand_asset_days"] == 6.0
    assert week["peak_concurrent_demand"] == 3
    assert week["required_fleet"] == 3
    assert week["shortfall_units"] == 1
    assert week["utilisation_percent"] == 42.86
    assert week["status"] == "shortfall"
    assert cell["action"] == "acquire"
    assert cell["max_shortfall_units"] == 1
    # Capital at the cell's average replacement cost:
    # (5,000.00 + 450.00) / 2 = 2,725.00 for the one extra unit.
    assert cell["estimated_capital_cents"] == 272_500
    assert cell["first_shortfall_week_start"] == "2027-02-01T00:00:00Z"
    assert cell["order_by"] == "2027-01-18T00:00:00Z"
    assert cell["order_overdue"] is True
    assert plan["totals"]["max_weekly_shortfall_units"] == 1
    assert plan["totals"]["recommended_additional_units"] == 1
    assert plan["totals"]["estimated_capital_cents"] == 272_500


def test_one_repair_day_in_reliability(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "kitward.db")
    seed_cli(db, capsys, assets=FLEET)

    # Generator out Monday to Wednesday, settled in full, then one
    # repair day in the workshop at a final cost of 40.00.
    _, rental_id = hire_cli(
        db,
        capsys,
        "CUST-1",
        "2027-02-01T09:00:00Z",
        "2027-02-03T09:00:00Z",
        "GEN-1",
        deposit="500.00",
    )
    return_rental_cli(db, capsys, str(rental_id), at="2027-02-03T09:00:00Z")
    settle_rental_cli(db, capsys, "CUST-1", str(rental_id), "200.00", "card", "500.00")
    assert customer_balance_cli(db, capsys, "CUST-1")["balance_cents"] == 0

    order = cli_ok(
        db,
        capsys,
        "maintenance",
        "schedule",
        "--asset",
        "GEN-1",
        "--kind",
        "repair",
        "--from",
        "2027-02-04T09:00:00Z",
        "--to",
        "2027-02-05T09:00:00Z",
        "--cost",
        "40.00",
    )
    cli_ok(db, capsys, "maintenance", "start", str(order["id"]))
    done = cli_ok(db, capsys, "maintenance", "complete", str(order["id"]), "--cost", "40.00")
    assert done["status"] == "done"
    assert done["cost_cents"] == 4_000

    # February 2027 is 28 days: the generator loses one of them, the
    # drill none. Pooled availability is 55 of 56 asset-days.
    report = cli_ok(
        db,
        capsys,
        "report",
        "asset-reliability",
        "--from",
        "2027-02-01T00:00:00Z",
        "--to",
        "2027-03-01T00:00:00Z",
    )
    assert [asset["asset_code"] for asset in report["assets"]] == ["GEN-1", "DRILL-1"]
    gen = report["assets"][0]
    assert gen["rank"] == 1
    assert gen["exposure_days"] == 28.0
    assert gen["repair_seconds"] == 86_400
    assert gen["availability_percent"] == 96.43
    assert gen["failure_count"] == 1
    assert gen["mtbf_days"] == 27.0
    assert gen["mttr_days"] == 1.0
    assert gen["maintenance_cost_cents"] == 4_000
    assert gen["hire_days"] == 2.0
    assert gen["failures_per_100_hire_days"] == 50.0
    assert gen["band"] == "watch"

    drill = report["assets"][1]
    assert drill["availability_percent"] == 100.0
    assert drill["failure_count"] == 0
    assert drill["mtbf_days"] is None
    assert drill["band"] == "excellent"

    totals = report["totals"]
    assert totals["asset_count"] == 2
    assert totals["exposure_seconds"] == 56 * 86_400
    assert totals["repair_seconds"] == 86_400
    assert totals["availability_percent"] == 98.21
    assert totals["failure_count"] == 1
    assert totals["mtbf_days"] == 55.0
    assert totals["mttr_days"] == 1.0
    assert totals["maintenance_cost_cents"] == 4_000
    assert totals["worst_asset_code"] == "GEN-1"


def test_transfer_splits_counter_throughput_between_depots(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")
    seed_cli(db, capsys, assets=FLEET)
    cli_ok(db, capsys, "depot", "add", "--code", "SOUTH", "--name", "South depot")

    # Generator hired from MAIN for two days and settled.
    _, rental_id = hire_cli(
        db,
        capsys,
        "CUST-1",
        "2027-02-01T09:00:00Z",
        "2027-02-03T09:00:00Z",
        "GEN-1",
        deposit="500.00",
    )
    return_rental_cli(db, capsys, str(rental_id), at="2027-02-03T09:00:00Z")
    settle_rental_cli(db, capsys, "CUST-1", str(rental_id), "200.00", "card", "500.00")

    # Drill moves south, then hires from there for one day.
    transfer = cli_ok(
        db,
        capsys,
        "transfer",
        "plan",
        "--asset",
        "DRILL-1",
        "--to-depot",
        "SOUTH",
        "--from",
        "2027-02-03T10:00:00Z",
        "--to",
        "2027-02-03T14:00:00Z",
    )
    cli_ok(db, capsys, "transfer", "dispatch", str(transfer["id"]))
    cli_ok(db, capsys, "transfer", "receive", str(transfer["id"]))

    _, second_id = hire_cli(
        db,
        capsys,
        "CUST-1",
        "2027-02-04T09:00:00Z",
        "2027-02-05T09:00:00Z",
        "DRILL-1",
        deposit="100.00",
    )
    return_rental_cli(db, capsys, str(second_id), at="2027-02-05T09:00:00Z")
    settle_rental_cli(db, capsys, "CUST-1", str(second_id), "25.00", "card", "100.00")
    assert customer_balance_cli(db, capsys, "CUST-1")["balance_cents"] == 0

    # February counter work: two checkouts, two on-time returns and
    # the transfer counted out of MAIN and into SOUTH — three
    # movements each, six in all over 28 days.
    report = cli_ok(
        db,
        capsys,
        "report",
        "depot-throughput",
        "--from",
        "2027-02-01T00:00:00Z",
        "--to",
        "2027-03-01T00:00:00Z",
    )
    assert report["window_days"] == 28.0
    rows = {row["depot_code"]: row for row in report["depots"]}
    main = rows["MAIN"]
    assert main["asset_count"] == 1
    assert main["checkouts"] == 1
    assert main["returns"] == 1
    assert main["late_returns"] == 0
    assert main["transfers_out"] == 1
    assert main["transfers_in"] == 0
    assert main["counter_movements"] == 3
    assert main["movements_per_asset"] == 3.0
    assert main["throughput_index"] == 100.0

    south = rows["SOUTH"]
    assert south["asset_count"] == 1
    assert south["checkouts"] == 1
    assert south["returns"] == 1
    assert south["late_returns"] == 0
    assert south["transfers_out"] == 0
    assert south["transfers_in"] == 1
    assert south["counter_movements"] == 3
    assert south["movements_per_asset"] == 3.0
    assert south["throughput_index"] == 100.0

    totals = report["totals"]
    assert totals["asset_count"] == 2
    assert totals["checkouts"] == 2
    assert totals["returns"] == 2
    assert totals["late_returns"] == 0
    assert totals["transfers_in"] == 1
    assert totals["transfers_out"] == 1
    assert totals["counter_movements"] == 6
    assert totals["movements_per_day"] == 0.21
    assert totals["movements_per_asset"] == 3.0
    assert totals["returns_per_checkout_percent"] == 100.0
    assert totals["late_return_rate_percent"] == 0.0
