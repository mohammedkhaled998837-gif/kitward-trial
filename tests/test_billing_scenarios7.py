"""Seventh billing scenario suite, end to end through the CLI.

Three stories over one shared ledger: depot and customer profit
trends reading the same charges on their stated bases; asset, kit
and category profit trends splitting those charges by line; and
the booking trends counting the order book the hires came from.
Charges stamp at recording time, so profit windows are wide;
bookings count in their creation month, so that window follows
the calendar.
"""

from __future__ import annotations

from datetime import datetime, timezone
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
)

FLEET = (GENERATOR_CLI_ASSET, DRILL_CLI_ASSET)


def _shared_ledger(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    """Two hires billing 350.00 gross, 10.00 credits, 340.00 net.

    CUST-1 hires the whole kit (generator 100.00 and drill 40.00 a
    day) for two days: rental 280.00, damage 20.00, cleaning 10.00
    and a 10.00 goodwill credit net to 300.00. They pay 240.00,
    10.00 is written off, and 650.00 of the 700.00 deposit comes
    back, so 50.00 is owed against 50.00 of custody still held.
    CUST-2 hires the drill alone for one day at 40.00, overpays
    with 70.00 and gets the 200.00 deposit back whole, leaving
    30.00 of credit. Both bookings were created today, whatever
    month the hires themselves fall in.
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
    # Returns queue turnaround; ready before DRILL-1 is hired again.
    cli_ok(db, capsys, "turnaround", "ready", "DRILL-1", "--at", "2026-12-04T09:00:00Z")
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
    cli_ok(
        db,
        capsys,
        "rental",
        "pay",
        "--customer",
        "CUST-1",
        "--amount",
        "10.00",
        "--kind",
        "writeoff",
        "--rental",
        str(rental_one),
        "--note",
        "Uncollectable, agreed by manager",
    )
    refund_deposit_cli(db, capsys, str(rental_one), "650.00")
    # Returned kit sits in turnaround until marked ready; the drill's
    # next hire cannot confirm or check out before that (README).
    # DRILL-1 was already marked ready above; only GEN-1 remains.
    cli_ok(db, capsys, "turnaround", "ready", "GEN-1", "--at", "2026-12-04T10:00:00Z")
    assert customer_balance_cli(db, capsys, "CUST-1")["balance_cents"] == 5_000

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


def test_depot_and_customer_profit_trends(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")
    _shared_ledger(db, capsys)

    # The depot walk is operating profit: gross 350.00 less the
    # 10.00 credit is net 340.00 at MAIN, no maintenance completed,
    # and the 10.00 write-off names a customer, not a depot, so it
    # sits unattributed and fleet operating profit is 330.00. The
    # 310.00 of cash and 900.00 of deposits never appear. One
    # active month cannot carry a direction.
    depot = report_cli(db, capsys, "depot-profit-trend", *WIDE_REPORT_WINDOW)
    totals = depot["totals"]
    assert totals["gross_revenue_cents"] == 35_000
    assert totals["credits_cents"] == 1_000
    assert totals["net_revenue_cents"] == 34_000
    assert totals["maintenance_cents"] == 0
    assert totals["writeoff_cents"] == 1_000
    assert totals["operating_profit_cents"] == 33_000
    assert totals["unattributed_operating_profit_cents"] == -1_000
    rows = {row["depot_code"]: row for row in depot["depots"]}
    assert rows["MAIN"]["net_revenue_cents"] == 34_000
    assert rows["MAIN"]["operating_profit_cents"] == 34_000
    assert rows["MAIN"]["direction"] == "insufficient_data"
    assert sum(month["operating_profit_cents"] for month in depot["fleet_months"]) == 33_000

    # The customer view is contribution: net less the write-off
    # and capital wear on what each customer had out. CUST-1 held
    # 5,450.00 of replacement value for two days; over ten 365-day
    # years that wears 2.99, so profit is 300.00 - 10.00 - 2.99.
    # CUST-2 held the 450.00 drill for a day, wearing 0.12.
    # Maintenance is absent on purpose and custody never nets.
    customer = report_cli(db, capsys, "customer-profit-trend", *WIDE_REPORT_WINDOW)
    totals = customer["totals"]
    assert totals["gross_revenue_cents"] == 35_000
    assert totals["credits_cents"] == 1_000
    assert totals["net_revenue_cents"] == 34_000
    assert totals["writeoff_cents"] == 1_000
    assert totals["depreciation_cents"] == 311
    assert totals["profit_cents"] == 32_689
    rows = {row["customer_code"]: row for row in customer["customers"]}
    assert rows["CUST-1"]["net_revenue_cents"] == 30_000
    assert rows["CUST-1"]["writeoff_cents"] == 1_000
    assert rows["CUST-1"]["depreciation_cents"] == 299
    assert rows["CUST-1"]["profit_cents"] == 28_701
    assert rows["CUST-1"]["direction"] == "insufficient_data"
    assert rows["CUST-2"]["net_revenue_cents"] == 4_000
    assert rows["CUST-2"]["depreciation_cents"] == 12
    assert rows["CUST-2"]["profit_cents"] == 3_988
    assert sum(row["profit_cents"] for row in customer["customers"]) == 32_689


def test_asset_kit_and_category_profit_trends_split_the_charges(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")
    _shared_ledger(db, capsys)

    # Each charge on the two-line hire splits evenly, so the
    # generator takes 150.00 of net and the drill 190.00 with its
    # solo day; the write-off splits the same way, 5.00 each.
    # Operating profit stops before modelled depreciation, which
    # depends on how long each asset has been registered, so the
    # economic line is checked as the exact identity it is.
    asset = report_cli(db, capsys, "asset-profit-trend", *WIDE_REPORT_WINDOW)
    totals = asset["totals"]
    assert totals["gross_revenue_cents"] == 35_000
    assert totals["credits_cents"] == 1_000
    assert totals["net_revenue_cents"] == 34_000
    assert totals["maintenance_cents"] == 0
    assert totals["writeoff_cents"] == 1_000
    assert totals["operating_profit_cents"] == 33_000
    assert totals["profit_cents"] == (
        totals["operating_profit_cents"] - totals["depreciation_cents"]
    )
    rows = {row["asset_code"]: row for row in asset["assets"]}
    assert rows["GEN-1"]["net_revenue_cents"] == 15_000
    assert rows["GEN-1"]["writeoff_cents"] == 500
    assert rows["GEN-1"]["operating_profit_cents"] == 14_500
    assert rows["DRILL-1"]["net_revenue_cents"] == 19_000
    assert rows["DRILL-1"]["writeoff_cents"] == 500
    assert rows["DRILL-1"]["operating_profit_cents"] == 18_500
    for row in rows.values():
        assert row["profit_cents"] == (row["operating_profit_cents"] - row["depreciation_cents"])

    # The kit collects its components' shares: 300.00 whole-kit
    # and 40.00 partial. Its write-off is the whole 10.00, counted
    # once beside the window figure, and kit profit is net less
    # direct costs exactly.
    kit = report_cli(db, capsys, "kit-profit-trend", *WIDE_REPORT_WINDOW)
    totals = kit["totals"]
    assert totals["window_gross_cents"] == 35_000
    assert totals["window_net_cents"] == 34_000
    assert totals["unattributed_net_cents"] == 0
    assert totals["kit_attributed_net_cents"] == 34_000
    assert totals["kit_maintenance_cents"] == 0
    assert totals["kit_writeoff_cents"] == 1_000
    assert totals["window_writeoff_cents"] == 1_000
    assert totals["unlinked_writeoff_cents"] == 0
    assert totals["kit_profit_cents"] == (
        totals["kit_attributed_net_cents"] - totals["kit_direct_costs_cents"]
    )
    (row,) = kit["kits"]
    assert row["net_revenue_cents"] == 34_000
    assert row["whole_kit_net_cents"] == 30_000
    assert row["partial_net_cents"] == 4_000

    # Both assets sit in TOOLS, so the category carries the same
    # net; the write-off names a customer and stays unattributed,
    # and profit is net less direct costs to the cent.
    category = report_cli(db, capsys, "category-profit-trend", *WIDE_REPORT_WINDOW)
    totals = category["totals"]
    assert totals["net_revenue_cents"] == 34_000
    assert totals["maintenance_cents"] == 0
    assert totals["writeoff_cents"] == 1_000
    assert totals["unattributed_profit_cents"] == -1_000
    assert totals["profit_cents"] == (totals["net_revenue_cents"] - totals["direct_cost_cents"])
    tools = next(row for row in category["categories"] if row["category_code"] == "TOOLS")
    assert tools["net_revenue_cents"] == 34_000
    assert tools["capital_cents"] == 545_000


def test_booking_trends_count_the_order_book(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")
    _shared_ledger(db, capsys)

    # Both reservations were created today, so a window covering
    # this month and the two before it holds the whole order
    # book: the generator booked once, the drill twice, every
    # booking firm. Quoted cents split evenly across the kit
    # hire's lines, so the generator carries 140.00 of quote and
    # the drill 180.00 with its solo day; the 20.00 damage, the
    # credit and the write-off are billing, not bookings.
    now = datetime.now(timezone.utc)
    month_index = now.year * 12 + (now.month - 1)

    def month_start(index: int) -> str:
        return f"{index // 12:04d}-{index % 12 + 1:02d}-01T00:00:00Z"

    window = (
        "--from",
        month_start(month_index - 2),
        "--to",
        month_start(month_index + 1),
    )
    asset = report_cli(db, capsys, "asset-booking-trend", *window)
    totals = asset["totals"]
    assert totals["bookings"] == 3
    assert totals["firm_bookings"] == 3
    assert totals["quoted_cents"] == 32_000
    assert totals["assets_with_bookings"] == 2
    rows = {row["asset_code"]: row for row in asset["assets"]}
    assert rows["GEN-1"]["bookings"] == 1
    assert rows["GEN-1"]["firm_bookings"] == 1
    assert rows["GEN-1"]["quoted_cents"] == 14_000
    assert rows["DRILL-1"]["bookings"] == 2
    assert rows["DRILL-1"]["firm_bookings"] == 2
    assert rows["DRILL-1"]["quoted_cents"] == 18_000
    assert [month["bookings"] for month in asset["months"]] == [0, 0, 3]

    # The kit view counts the same two reservations once each:
    # one whole-kit booking and one partial, quoted 320.00 in
    # total across the kit's components.
    kit = report_cli(db, capsys, "kit-booking-trend", *window)
    totals = kit["totals"]
    assert totals["bookings"] == 2
    assert totals["distinct_bookings"] == 2
    assert totals["kits_with_bookings"] == 1
    (row,) = kit["kits"]
    assert row["kit_code"] == "KIT-1"
    assert row["bookings"] == 2
    assert row["whole_kit_bookings"] == 1
    assert row["partial_bookings"] == 1
    assert row["quoted_cents"] == 32_000
