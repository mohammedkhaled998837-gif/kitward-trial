"""Sixth billing scenario suite, end to end through the CLI.

Three stories over one shared ledger: revenue growth beside the
customer and category revenue trends; asset and kit revenue trends
splitting the same charges by line; and the customer wallet reading
an exposed balance, an overpayment credit and deposit custody.
Charges stamp at recording time, so revenue windows are wide.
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
    cli_ok,
    customer_balance_cli,
    hire_cli,
    pay_rental_cli,
    refund_deposit_cli,
    report_cli,
    return_rental_cli,
    seed_cli,
    stamp,
)

FLEET = (GENERATOR_CLI_ASSET, DRILL_CLI_ASSET)


def _shared_ledger(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    """Two hires billing 350.00 gross, 10.00 credits, 340.00 net.

    CUST-1 hires the whole kit (generator 100.00 and drill 40.00 a
    day) for two days: rental 280.00, damage 20.00, cleaning 10.00
    and a 10.00 goodwill credit net to 300.00. They pay 240.00 and
    get 650.00 of the 700.00 deposit back, so 60.00 is owed against
    50.00 of custody still held. CUST-2 hires the drill alone for
    one day at 40.00, overpays with 70.00 and gets the 200.00
    deposit back whole, leaving 30.00 of wallet credit.
    """
    seed_cli(db, capsys, assets=FLEET)
    add_customer_cli(db, capsys, "CUST-2", "Beta Sites")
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
        "2026-12-02T09:00:00Z",
        "2026-12-04T09:00:00Z",
        "GEN-1",
        "DRILL-1",
        deposit="700.00",
    )
    return_rental_cli(
        db,
        capsys,
        str(rental_one),
        at="2026-12-04T09:00:00Z",
        damage="20.00",
        cleaning="10.00",
    )
    cli_ok(
        db,
        capsys,
        "rental",
        "charge",
        str(rental_one),
        "--kind",
        "other",
        "--amount",
        "-10.00",
        "--note",
        "Goodwill: late delivery by us",
    )
    pay_rental_cli(db, capsys, "CUST-1", str(rental_one), "240.00", "card")
    refund_deposit_cli(db, capsys, str(rental_one), "650.00")
    # Returned kit sits in turnaround until marked ready; the drill's
    # next hire cannot confirm or check out before that (README).
    cli_ok(db, capsys, "turnaround", "ready", "DRILL-1", "--at", "2026-12-04T10:00:00Z")
    cli_ok(db, capsys, "turnaround", "ready", "GEN-1", "--at", "2026-12-04T10:00:00Z")
    assert customer_balance_cli(db, capsys, "CUST-1")["balance_cents"] == 6_000

    _, rental_two = hire_cli(
        db,
        capsys,
        "CUST-2",
        "2026-12-07T09:00:00Z",
        "2026-12-08T09:00:00Z",
        "DRILL-1",
        deposit="200.00",
    )
    return_rental_cli(db, capsys, str(rental_two), at="2026-12-08T09:00:00Z")
    pay_rental_cli(db, capsys, "CUST-2", str(rental_two), "70.00", "card")
    refund_deposit_cli(db, capsys, str(rental_two), "200.00")
    assert customer_balance_cli(db, capsys, "CUST-2")["balance_cents"] == -3_000


def test_revenue_growth_and_customer_category_trends(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")
    _shared_ledger(db, capsys)

    # The equal window before the wide one is empty, so all 340.00
    # of net revenue is new: growth is null, never infinite, and
    # the kind decomposition sums to the change to the cent. The
    # 310.00 of cash and 900.00 of deposits never count as revenue.
    growth = report_cli(db, capsys, "revenue-growth", *WIDE_REPORT_WINDOW)
    assert growth["current"]["gross_cents"] == 35_000
    assert growth["current"]["credits_cents"] == 1_000
    assert growth["current"]["net_cents"] == 34_000
    assert growth["prior"]["net_cents"] == 0
    totals = growth["totals"]
    assert totals["net_change_cents"] == 34_000
    assert totals["growth_percent"] is None
    assert totals["band"] == "new"
    assert totals["hires"] == 2
    assert totals["prior_hires"] == 0
    assert totals["customers_billed"] == 2
    assert totals["net_per_hire_cents"] == 17_000.0
    assert totals["prior_net_per_hire_cents"] is None
    assert totals["volume_effect_cents"] is None
    assert totals["rate_effect_cents"] is None
    assert totals["largest_driver"] == "rental"
    kinds = {row["kind"]: row for row in growth["by_kind"]}
    assert kinds["rental"]["change_cents"] == 32_000
    assert kinds["damage"]["change_cents"] == 2_000
    assert kinds["cleaning"]["change_cents"] == 1_000
    assert kinds["other"]["change_cents"] == -1_000
    assert sum(row["change_cents"] for row in growth["by_kind"]) == 34_000

    # The customer trend reads the same charges by who was billed:
    # core is rental, friction is damage plus cleaning, and the
    # goodwill credit sits in other. Concentration is on gross, so
    # the credit cannot flatter CUST-1's share.
    trend = report_cli(db, capsys, "customer-revenue-trend", *WIDE_REPORT_WINDOW)
    totals = trend["totals"]
    assert totals["customer_count"] == 2
    assert totals["active_customer_count"] == 2
    assert totals["gross_revenue_cents"] == 35_000
    assert totals["credits_cents"] == 1_000
    assert totals["net_cents"] == 34_000
    assert totals["core_cents"] == 32_000
    assert totals["friction_cents"] == 3_000
    assert totals["other_cents"] == -1_000
    assert totals["charge_count"] == 5
    assert totals["top_customer"] == "CUST-1"
    assert totals["top_gross_customer"] == "CUST-1"
    assert totals["top_gross_share_percent"] == 88.57
    assert totals["gross_hhi"] == 7_975.51
    rows = {row["customer_code"]: row for row in trend["customers"]}
    assert rows["CUST-1"]["net_cents"] == 30_000
    assert rows["CUST-1"]["core_cents"] == 28_000
    assert rows["CUST-1"]["friction_cents"] == 3_000
    assert rows["CUST-1"]["other_cents"] == -1_000
    assert rows["CUST-1"]["average_net_per_rental_cents"] == 30_000.0
    assert rows["CUST-1"]["average_net_per_charge_cents"] == 7_500.0
    assert rows["CUST-2"]["net_cents"] == 4_000
    assert rows["CUST-2"]["gross_share_percent"] == 11.43
    assert sum(month["net_cents"] for month in trend["fleet_months"]) == 34_000

    # Both assets sit in TOOLS, so the category trend carries the
    # identical cents, split over two assets.
    category = report_cli(db, capsys, "category-revenue-trend", *WIDE_REPORT_WINDOW)
    totals = category["totals"]
    assert totals["category_count"] == 1
    assert totals["active_category_count"] == 1
    assert totals["gross_revenue_cents"] == 35_000
    assert totals["credits_cents"] == 1_000
    assert totals["net_cents"] == 34_000
    assert totals["core_cents"] == 32_000
    assert totals["friction_cents"] == 3_000
    assert totals["other_cents"] == -1_000
    assert totals["charge_count"] == 5
    assert totals["unattributed_net_cents"] == 0
    assert totals["top_category"] == "TOOLS"
    (tools,) = category["categories"]
    assert tools["asset_count"] == 2
    assert tools["net_per_asset_cents"] == 17_000.0
    assert tools["net_share_percent"] == 100.0
    assert tools["credit_rate_percent"] == 2.86
    assert tools["friction_share_percent"] == 8.82


def test_asset_and_kit_revenue_trends_split_the_charges(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")
    _shared_ledger(db, capsys)

    # Each charge on the two-line hire splits evenly: generator
    # and drill each take 155.00 gross, 5.00 credits, 150.00 net,
    # and the drill alone adds CUST-2's 40.00. Nothing is left
    # unattributed, and the asset rows sum to the window; the
    # charge count counts attributed shares, four charges on two
    # lines plus one on one line.
    trend = report_cli(db, capsys, "asset-revenue-trend", *WIDE_REPORT_WINDOW)
    totals = trend["totals"]
    assert totals["asset_count"] == 2
    assert totals["active_asset_count"] == 2
    assert totals["gross_revenue_cents"] == 35_000
    assert totals["credits_cents"] == 1_000
    assert totals["net_revenue_cents"] == 34_000
    assert totals["charge_count"] == 9
    assert totals["window_net_revenue_cents"] == 34_000
    assert totals["unattributed_net_revenue_cents"] == 0
    assert totals["out_of_scope_net_revenue_cents"] == 0
    rows = {row["asset_code"]: row for row in trend["assets"]}
    assert rows["GEN-1"]["gross_revenue_cents"] == 15_500
    assert rows["GEN-1"]["credits_cents"] == 500
    assert rows["GEN-1"]["net_revenue_cents"] == 15_000
    assert rows["DRILL-1"]["gross_revenue_cents"] == 19_500
    assert rows["DRILL-1"]["credits_cents"] == 500
    assert rows["DRILL-1"]["net_revenue_cents"] == 19_000
    assert sum(row["net_revenue_cents"] for row in trend["assets"]) == 34_000
    assert sum(month["net_revenue_cents"] for month in trend["fleet_months"]) == 34_000

    # The kit collects its components' shares. CUST-1 hired every
    # component, so 300.00 is whole-kit revenue; CUST-2 hired the
    # drill alone, so that 40.00 is partial. With one kit the
    # attributed total is the window total, reported beside it.
    kit = report_cli(db, capsys, "kit-revenue-trend", *WIDE_REPORT_WINDOW)
    totals = kit["totals"]
    assert totals["kit_count"] == 1
    assert totals["empty_kit_count"] == 0
    assert totals["component_slots"] == 2
    assert totals["window_gross_cents"] == 35_000
    assert totals["window_credits_cents"] == 1_000
    assert totals["window_net_cents"] == 34_000
    assert totals["unattributed_net_cents"] == 0
    assert totals["kit_attributed_net_cents"] == 34_000
    assert totals["whole_kit_net_cents"] == 30_000
    assert totals["partial_net_cents"] == 4_000
    assert totals["whole_kit_share_percent"] == 88.24
    (row,) = kit["kits"]
    assert row["kit_code"] == "KIT-1"
    assert row["component_count"] == 2
    assert row["gross_revenue_cents"] == 35_000
    assert row["credits_cents"] == 1_000
    assert row["net_revenue_cents"] == 34_000
    assert row["whole_kit_net_cents"] == 30_000
    assert row["partial_net_cents"] == 4_000
    assert row["whole_kit_share_percent"] == 88.24
    assert row["rental_count"] == 2
    assert row["whole_kit_rentals"] == 1
    assert row["partial_rentals"] == 1


def test_customer_wallet_exposure_credit_and_custody(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")
    _shared_ledger(db, capsys)
    add_customer_cli(db, capsys, "CUST-3", "Dormant Sites")

    # The wallet reads settlement the other way round. CUST-1 owes
    # 60.00 against 50.00 of custody, so 10.00 is exposed and they
    # are watchlisted. CUST-2 overpaid, so 30.00 is wallet credit
    # held against future hires, with custody already handed back.
    # CUST-3 never moved. Custody sits beside the wallet, never
    # inside it: owed less wallet credit is the summed balance.
    as_of = stamp(datetime.now(timezone.utc) + timedelta(days=1))
    wallet = report_cli(db, capsys, "customer-wallet", "--at", as_of)
    totals = wallet["totals"]
    assert totals["customer_count"] == 3
    assert totals["excluded_count"] == 0
    assert totals["owed_cents"] == 6_000
    assert totals["wallet_credit_cents"] == 3_000
    assert totals["custody_cents"] == 5_000
    assert totals["balance_cents"] == 3_000
    assert totals["total_customer_funds_cents"] == 8_000
    assert totals["net_exposure_cents"] == 1_000
    assert totals["over_refunded_cents"] == 0
    assert totals["band_counts"] == {
        "owing_exposed": 1,
        "owing_covered": 0,
        "in_credit": 1,
        "settled": 0,
        "dormant": 1,
    }
    assert totals["watchlist"] == ["CUST-1"]
    assert totals["watchlist_count"] == 1

    rows = {row["customer_code"]: row for row in wallet["customers"]}
    assert rows["CUST-1"]["rank"] == 1
    assert rows["CUST-1"]["band"] == "owing_exposed"
    assert rows["CUST-1"]["owed_cents"] == 6_000
    assert rows["CUST-1"]["wallet_credit_cents"] == 0
    assert rows["CUST-1"]["custody_cents"] == 5_000
    assert rows["CUST-1"]["net_exposure_cents"] == 1_000
    assert rows["CUST-1"]["charges_cents"] == 30_000
    assert rows["CUST-1"]["payments_cents"] == 24_000
    assert rows["CUST-1"]["deposits_taken_cents"] == 70_000
    assert rows["CUST-1"]["deposit_refunds_cents"] == 65_000
    assert rows["CUST-2"]["band"] == "in_credit"
    assert rows["CUST-2"]["owed_cents"] == 0
    assert rows["CUST-2"]["wallet_credit_cents"] == 3_000
    assert rows["CUST-2"]["custody_cents"] == 0
    assert rows["CUST-2"]["total_customer_funds_cents"] == 3_000
    assert rows["CUST-2"]["net_exposure_cents"] == 0
    assert rows["CUST-3"]["band"] == "dormant"
    assert rows["CUST-3"]["balance_cents"] == 0
    assert rows["CUST-3"]["last_movement_at"] is None
