"""More operations scenarios through the CLI, exact figures throughout.

Three depot stories: one month's profit read by depot and by
category agreeing to the cent, a workshop budget paced against the
calendar, and the renewal calendar for a young fleet.
"""

from __future__ import annotations

import json
from pathlib import Path

from conftest import (
    Capsys,
    create_service_plan_cli,
    hire_cli,
    report_cli,
    return_rental_cli,
    seed_cli,
    settle_rental_cli,
)
from conftest import complete_maintenance_order as _complete_order

FLEET = (
    ("GEN-1", "Generator", "100.00", "500.00", "5000.00"),
    ("DRILL-1", "Rotary drill", "25.00", "100.00", "450.00"),
)

FEBRUARY = ("--from", "2027-02-01T00:00:00Z", "--to", "2027-03-01T00:00:00Z")
# Charges are dated by their event, maintenance when it starts;
# the profitability window spans both months either way.
SEASON = ("--from", "2026-12-01T00:00:00Z", "--to", "2027-03-01T00:00:00Z")


def test_one_month_profit_read_by_depot_and_category(db: str, capsys: Capsys) -> None:
    seed_cli(db, capsys, assets=FLEET)

    # The generator earns two days in February and takes a service;
    # the drill sits. Charges are dated by the February checkout,
    # so the February window holds the whole story.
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
    _complete_order(
        db,
        capsys,
        "GEN-1",
        kind="service",
        starts_at="2027-02-10T09:00:00Z",
        ends_at="2027-02-11T09:00:00Z",
        cost="40.00",
    )

    # Depot view over the season: 200.00 net less 40.00 maintenance
    # is 160.00 operating, and economic profit is operating less
    # modelled depreciation on the fleet's exposure since
    # registration.
    depot = report_cli(db, capsys, "depot-profitability", *SEASON)
    totals = depot["totals"]
    assert totals["net_revenue_cents"] == 20_000
    assert totals["maintenance_cost_cents"] == 4_000
    assert totals["operating_profit_cents"] == 16_000
    assert totals["depreciation_cents"] > 0
    assert (
        totals["economic_profit_cents"]
        == totals["operating_profit_cents"] - totals["depreciation_cents"]
    )
    main = depot["depots"][0]
    assert main["depot_code"] == "MAIN"
    assert main["economic_profit_cents"] == totals["economic_profit_cents"]
    assert main["fleet_replacement_cents"] == 545_000
    assert main["booked_asset_days"] == 2.0

    # Category view of the same month: every asset is TOOLS, so the
    # category row carries the same cents. The two views reconcile
    # exactly.
    category = report_cli(db, capsys, "category-profitability", *SEASON)
    rows = {row["category_code"]: row for row in category["categories"]}
    tools = rows["TOOLS"]
    assert tools["net_revenue_cents"] == 20_000
    assert tools["maintenance_cents"] == 4_000
    assert tools["depreciation_cents"] == totals["depreciation_cents"]
    assert tools["profit_cents"] == totals["economic_profit_cents"]
    assert category["totals"]["profit_cents"] == totals["economic_profit_cents"]


def test_workshop_budget_paced_against_the_calendar(tmp_path: Path, capsys: Capsys) -> None:
    db = str(tmp_path / "kitward.db")
    seed_cli(db, capsys, assets=FLEET)
    create_service_plan_cli(
        db, capsys, "GEN-1", name="service", interval_days="30", last_done_at="2027-01-01T09:00:00Z"
    )

    # February spend: a 40.00 planned service and a 60.00 repair.
    _complete_order(
        db,
        capsys,
        "GEN-1",
        kind="service",
        starts_at="2027-02-02T09:00:00Z",
        ends_at="2027-02-03T09:00:00Z",
        cost="40.00",
    )
    _complete_order(
        db,
        capsys,
        "GEN-1",
        kind="repair",
        starts_at="2027-02-10T09:00:00Z",
        ends_at="2027-02-11T09:00:00Z",
        cost="60.00",
    )

    budgets = tmp_path / "budgets.json"
    budgets.write_text(
        json.dumps({"TOOLS": {"preventive_cents": 5_000, "corrective_cents": 5_000}}),
        encoding="utf-8",
    )

    # Judged at the window end the 100.00 budget is spent exactly:
    # preventive 40.00 of 50.00, corrective 60.00 of 50.00 over.
    report = report_cli(db, capsys, "maintenance-budget", "--budgets-file", str(budgets), *FEBRUARY)
    rows = {row["category_code"]: row for row in report["categories"]}
    tools = rows["TOOLS"]
    assert tools["total"]["budget_cents"] == 10_000
    assert tools["total"]["actual_cents"] == 10_000
    assert tools["total"]["variance_cents"] == 0
    assert tools["preventive"]["actual_cents"] == 4_000
    assert tools["corrective"]["actual_cents"] == 6_000
    assert tools["corrective"]["status"] == "over"
    assert report["totals"]["total"]["actual_cents"] == 10_000
    assert report["totals"]["total"]["budget_cents"] == 10_000


def test_renewal_calendar_for_a_young_fleet(db: str, capsys: Capsys) -> None:
    seed_cli(db, capsys, assets=FLEET)

    # Both assets were registered today, so on a ten-year life with a
    # five-year horizon nothing falls due: the whole 5,450.00 sits
    # beyond the horizon and the annualised budget is zero.
    report = report_cli(db, capsys, "fleet-renewal", "--life-years", "10")
    schedule = {row["bucket"]: row for row in report["schedule"]}
    assert schedule["overdue"]["asset_count"] == 0
    assert schedule["beyond_horizon"]["asset_count"] == 2
    assert schedule["beyond_horizon"]["replacement_cents"] == 545_000
    assert schedule["beyond_horizon"]["cumulative_share_percent"] == 100.0
    totals = report["totals"]
    assert totals["asset_count"] == 2
    assert totals["replacement_cents"] == 545_000
    assert totals["overdue_count"] == 0
    assert totals["due_within_horizon_count"] == 0
    assert totals["annualised_budget_cents"] == 0
