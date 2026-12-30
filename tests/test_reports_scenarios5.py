"""Growth, wallet and profitability reports end to end, exact figures.

Three stories over the reports added after the fourth scenario
suite: revenue growth and the customer wallet over one February
ledger; category and depot profitability over the same ledger's
maintenance month; and the asset profitability trend reconciling
both. Charges are stamped when recorded, so money windows are
deliberately wide and the February window isolates maintenance,
which windows on its start.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from conftest import (
    DRILL_CLI_ASSET,
    GENERATOR_CLI_ASSET,
    WIDE_REPORT_WINDOW,
    add_customer_cli,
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


def test_revenue_growth_and_customer_wallet(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")
    _february_ledger(db, capsys)

    revenue = report_cli(db, capsys, "revenue", *WIDE_REPORT_WINDOW)
    assert revenue["total_cents"] == 26_500

    # The equal window before the wide one holds nothing, so the
    # whole 265.00 is new revenue: growth is null, never infinite,
    # and the kind decomposition sums to the change to the cent.
    growth = report_cli(db, capsys, "revenue-growth", *WIDE_REPORT_WINDOW)
    totals = growth["totals"]
    assert totals["net_change_cents"] == revenue["total_cents"]
    assert totals["growth_percent"] is None
    assert totals["band"] == "new"
    assert totals["rentals_billed"] == 2
    assert totals["prior_rentals_billed"] == 0
    assert totals["customers_billed"] == 2
    assert totals["prior_customers_billed"] == 0
    assert totals["largest_driver"] == "rental"
    kinds = {row["kind"]: row for row in growth["by_kind"]}
    assert kinds["rental"]["change_cents"] == 24_000
    assert kinds["damage"]["change_cents"] == 2_000
    assert kinds["cleaning"]["change_cents"] == 500
    assert sum(row["change_cents"] for row in growth["by_kind"]) == 26_500

    # The wallet reads the same ledger the other way round: CUST-1
    # owes 100.00 against 300.00 of custody still held, so the
    # balance is covered and net exposure is negative; CUST-2 is
    # settled. Custody sits beside the wallet, never inside it.
    as_of = stamp(datetime.now(timezone.utc) + timedelta(days=1))
    wallet = report_cli(db, capsys, "customer-wallet", "--at", as_of)
    totals = wallet["totals"]
    assert totals["customer_count"] == 2
    assert totals["owed_cents"] == 10_000
    assert totals["wallet_credit_cents"] == 0
    assert totals["custody_cents"] == 30_000
    assert totals["balance_cents"] == 10_000
    assert totals["total_customer_funds_cents"] == 30_000
    assert totals["net_exposure_cents"] == -20_000
    assert totals["watchlist"] == []
    rows = {row["customer_code"]: row for row in wallet["customers"]}
    assert rows["CUST-1"]["band"] == "owing_covered"
    assert rows["CUST-1"]["owed_cents"] == 10_000
    assert rows["CUST-1"]["custody_cents"] == 30_000
    assert rows["CUST-1"]["net_exposure_cents"] == -20_000
    assert rows["CUST-2"]["band"] == "settled"
    assert rows["CUST-2"]["owed_cents"] == 0
    assert rows["CUST-2"]["custody_cents"] == 0


def test_category_and_depot_profitability_in_maintenance_month(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")
    _february_ledger(db, capsys)

    # February windows on maintenance start, and the assets were
    # registered after it, so modelled depreciation is exactly
    # zero and the month's profit is the 75.00 order alone, in the
    # one category and the one depot alike. Charges were recorded
    # when the ledger ran, outside February, so net revenue is 0.
    category = report_cli(db, capsys, "category-profitability", *FEBRUARY)
    totals = category["totals"]
    assert totals["category_count"] == 1
    assert totals["gross_revenue_cents"] == 0
    assert totals["credits_cents"] == 0
    assert totals["net_revenue_cents"] == 0
    assert totals["maintenance_cents"] == 7_500
    assert totals["depreciation_cents"] == 0
    assert totals["writeoff_cents"] == 0
    assert totals["profit_cents"] == -7_500
    # Registered after February, so no capital was in service then.
    assert totals["capital_cents"] == 0
    row = category["categories"][0]
    assert row["category_code"] == "TOOLS"
    assert row["maintenance_cents"] == 7_500
    assert row["profit_cents"] == -7_500

    depot = report_cli(db, capsys, "depot-profitability", *FEBRUARY)
    totals = depot["totals"]
    assert totals["depot_count"] == 1
    assert totals["gross_billed_revenue_cents"] == 0
    assert totals["credits_cents"] == 0
    assert totals["net_revenue_cents"] == 0
    assert totals["maintenance_cost_cents"] == 7_500
    assert totals["gross_profit_cents"] == -7_500
    assert totals["operating_profit_cents"] == -7_500
    assert totals["depreciation_cents"] == 0
    assert totals["economic_profit_cents"] == -7_500
    # Depot replacement is the current homed fleet, beside the window.
    assert totals["fleet_replacement_cents"] == 545_000
    assert totals["prior_net_revenue_cents"] == 0
    assert totals["net_revenue_change_cents"] == 0


def test_asset_profitability_trend_reconciles_the_ledger(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")
    _february_ledger(db, capsys)

    # Over the wide window the trend's fleet totals are the whole
    # ledger: 265.00 billed, 75.00 of completed maintenance, and
    # 190.00 of profit, split between the two assets by the house
    # rule with nothing unattributed.
    trend = report_cli(db, capsys, "asset-profitability-trend", *WIDE_REPORT_WINDOW)
    totals = trend["totals"]
    assert totals["asset_count"] == 2
    assert totals["gross_revenue_cents"] == 26_500
    assert totals["credits_cents"] == 0
    assert totals["net_revenue_cents"] == 26_500
    assert totals["maintenance_cents"] == 7_500
    assert totals["profit_cents"] == 19_000
    assert totals["unattributed_net_revenue_cents"] == 0
    assert totals["charge_count"] == 4
    by_code = {row["asset_code"]: row for row in trend["assets"]}
    assert by_code["GEN-1"]["net_revenue_cents"] == 22_500
    assert by_code["GEN-1"]["maintenance_cents"] == 7_500
    assert by_code["GEN-1"]["profit_cents"] == 15_000
    assert by_code["DRILL-1"]["net_revenue_cents"] == 4_000
    assert by_code["DRILL-1"]["maintenance_cents"] == 0
    assert by_code["DRILL-1"]["profit_cents"] == 4_000
    assert sum(row["profit_cents"] for row in trend["assets"]) == totals["profit_cents"]
    assert sum(month["profit_cents"] for month in trend["fleet_months"]) == 19_000
