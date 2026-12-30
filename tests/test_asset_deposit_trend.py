"""Asset deposit trend: exact custody months, allocation and reconciliation."""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import (
    DEPOSIT_TREND_MONEY_KEYS,
    assert_direction_counts,
    assert_fields,
    assert_month_fields,
    assert_payment_totals_reconcile,
    assert_trend_rows_refuse_foreign,
    assert_trend_validation,
    by_code,
    empty_trend_report,
    entry_codes,
    hire_span,
    insert_payment,
    month_field,
    offset_trend_report,
    partial_trend_report,
    raises_code,
    read_only,
    seed_asset_trend_registry,
    seed_deposit_trend_world,
    seed_trend_registry,
)
from conftest import TREND_MAY_END as END
from conftest import TREND_START as START
from kitward.asset_deposit_trend import (
    asset_deposit_trend,
    asset_deposit_trend_report,
    asset_deposit_trend_rows,
)
from kitward.errors import NotFoundError
from kitward.store import Store
from trend_seeders import assert_trend_limited, assert_trend_single


@pytest.fixture()
def world(store: Store) -> Store:
    customer, gen1, gen2, saw, old, idle = seed_asset_trend_registry(store)
    # GEN-1 custody grows 10k to 50k; SAW-1 declines 40k to 10k; the
    # shared hire splits by line deposit weight (GEN-2 30k, OLD-1 10k).
    seed_deposit_trend_world(
        store,
        customer,
        [gen1],
        saw,
        [old, gen2],
        (10000, 30000),
        opening_held=6000,
        held=(10000, 20000, 30000, 50000),
        required=(12000, 20000, 25000, 40000),
        refunds=(5000, 15000),
        zero_id=12,
        zero_asset=idle,
        after_id=13,
        after_assets=[gen1],
    )
    return store


def test_exact_months_trend_and_ranking(world: Store) -> None:
    with read_only(world):
        report = asset_deposit_trend_report(world, START, END)
    assert month_field(report["months"], "month") == ["2026-01", "2026-02", "2026-03", "2026-04"]
    assert all(m["complete"] for m in report["months"])
    assert entry_codes(report, "assets", "asset_code") == [
        "GEN-1",
        "SAW-1",
        "GEN-2",
        "OLD-1",
        "IDLE-1",
    ]
    assets = by_code(report["assets"], "asset_code")

    gen = assets["GEN-1"]
    assert gen["rank"] == 1
    assert gen["opening_custody_cents"] == 4000  # 6000 taken, 2000 refunded, pre-window
    assert month_field(gen["months"], "taken_cents") == [10000, 20000, 30000, 50000]
    assert month_field(gen["months"], "refunded_cents") == [3000, 5000, 0, 15000]
    assert month_field(gen["months"], "net_custody_cents") == [7000, 15000, 30000, 35000]
    assert month_field(gen["months"], "custody_balance_cents") == [11000, 26000, 56000, 91000]
    assert month_field(gen["months"], "required_cents") == [12000, 20000, 25000, 40000]
    assert month_field(gen["months"], "coverage_percent") == [83.33, 100.0, 120.0, 125.0]
    assert month_field(gen["months"], "refund_rate_percent") == [30.0, 25.0, 0.0, 30.0]
    assert month_field(gen["months"], "change_cents") == [None, 10000, 10000, 20000]
    assert month_field(gen["months"], "change_percent") == [None, 100.0, 50.0, 66.67]
    assert_month_fields(
        gen["months"], trailing_3m_average_taken_cents=[None, None, 20000.0, 33333.33]
    )
    assert month_field(gen["months"], "share_of_scope_taken_percent") == [16.67, 40.0, 60.0, 83.33]
    assert gen["taken_cents"] == 110000
    assert gen["refunded_cents"] == 23000
    assert gen["net_custody_cents"] == 87000
    assert gen["closing_custody_cents"] == 91000
    assert gen["required_cents"] == 97000
    assert gen["shortfall_cents"] == -13000
    assert gen["coverage_percent"] == 113.4
    assert gen["refund_rate_percent"] == 20.91
    assert gen["checkout_count"] == 4
    assert gen["deposit_checkout_count"] == 4
    assert gen["refund_count"] == 3
    assert gen["rental_count"] == 5  # the pre-window rental refunds inside it
    assert gen["direction"] == "growing"
    assert gen["slope_cents_per_month"] == 13000.0
    assert gen["intercept_cents"] == 8000.0
    assert gen["mean_monthly_taken_cents"] == 27500.0
    assert gen["annualised_taken_run_rate_cents"] == 330000.0
    assert gen["momentum_cents"] == 50000
    assert gen["momentum_percent"] == 166.67
    assert gen["peak_month"] == "2026-04"
    assert gen["peak_taken_cents"] == 50000
    assert gen["trough_month"] == "2026-01"
    assert gen["growth_streak_months"] == 3
    assert gen["share_of_scope_taken_percent"] == 50.0
    assert gen["taken_per_deposit_checkout_cents"] == 27500.0
    assert gen["reasons"] == ["custody_taken_growing", "custody_still_held"]

    saw = assets["SAW-1"]
    assert saw["rank"] == 2
    assert month_field(saw["months"], "taken_cents") == [40000, 30000, 20000, 10000]
    assert saw["taken_cents"] == 100000
    assert saw["refunded_cents"] == 10000
    assert saw["closing_custody_cents"] == 90000
    assert saw["coverage_percent"] == 100.0
    assert saw["direction"] == "declining"
    assert saw["slope_cents_per_month"] == -10000.0
    assert saw["momentum_cents"] == -40000
    assert saw["momentum_percent"] == -57.14
    assert saw["share_of_scope_taken_percent"] == 45.45
    assert saw["reasons"] == ["custody_taken_declining", "custody_still_held"]

    gen2 = assets["GEN-2"]
    assert gen2["taken_cents"] == 7501  # three quarters of 10001, odd cent here
    assert gen2["refunded_cents"] == 3001
    assert gen2["closing_custody_cents"] == 4500
    assert gen2["required_cents"] == 30000
    assert gen2["coverage_percent"] == 25.0
    assert gen2["direction"] == "insufficient_data"
    assert gen2["reasons"] == ["single_active_month", "under_held", "custody_still_held"]
    old = assets["OLD-1"]
    assert old["taken_cents"] == 2500
    assert old["refunded_cents"] == 1000
    assert old["closing_custody_cents"] == 1500
    assert_fields(
        old,
        reasons=[
            "single_active_month",
            "under_held",
            "custody_still_held",
            "deposits_after_retirement",
        ],
    )
    idle = assets["IDLE-1"]
    assert idle["taken_cents"] == 0
    assert idle["required_cents"] == 5000
    assert idle["checkout_count"] == 1
    assert idle["deposit_checkout_count"] == 0
    assert idle["coverage_percent"] == 0.0
    assert idle["refund_rate_percent"] is None
    assert idle["taken_per_deposit_checkout_cents"] is None
    assert idle["direction"] == "insufficient_data"
    assert idle["reasons"] == ["no_deposits_taken", "under_held"]


def test_fleet_months_and_reconciliation(world: Store) -> None:
    report = asset_deposit_trend_report(world, START, END)
    fleet = report["fleet_months"]
    assert month_field(fleet, "taken_cents") == [60001, 50000, 50000, 60000]
    assert month_field(fleet, "refunded_cents") == [3000, 9001, 0, 25000]
    assert month_field(fleet, "net_custody_cents") == [57001, 40999, 50000, 35000]
    assert month_field(fleet, "custody_balance_cents") == [61001, 102000, 152000, 187000]
    assert month_field(fleet, "required_cents") == [92000, 50000, 50000, 50000]
    assert month_field(fleet, "unattributed_taken_cents") == [0, 7777, 0, 0]
    assert month_field(fleet, "unattributed_refunded_cents") == [0, 0, 4110, 0]
    assert month_field(fleet, "rental_count") == [4, 4, 3, 3]
    assert month_field(fleet, "active_asset_count") == [4, 2, 2, 2]
    totals = report["totals"]
    assert totals["asset_count"] == 5
    assert totals["active_asset_count"] == 4
    assert totals["month_count"] == 4
    assert totals["opening_custody_cents"] == 4000
    assert totals["taken_cents"] == 220001
    assert totals["refunded_cents"] == 37001
    assert totals["net_custody_cents"] == 183000
    assert totals["closing_custody_cents"] == 187000
    assert totals["required_cents"] == 242000
    assert totals["checkout_count"] == 11
    assert totals["deposit_checkout_count"] == 10
    assert totals["refund_count"] == 6
    assert totals["unattributed_taken_cents"] == 7777
    assert totals["unattributed_refunded_cents"] == 4110
    assert totals["unattributed_closing_custody_cents"] == 3667
    assert totals["out_of_scope_taken_cents"] == 0
    assert totals["window_opening_custody_cents"] == 4000
    assert totals["window_taken_cents"] == 227778
    assert totals["window_refunded_cents"] == 41111
    assert totals["window_net_custody_cents"] == 186667
    assert totals["window_closing_custody_cents"] == 190667
    assert totals["window_required_cents"] == 242000
    assert totals["window_checkout_count"] == 12
    assert totals["window_refund_count"] == 8
    assert totals["window_rental_count"] == 12
    assert_payment_totals_reconcile(
        totals, "", "unattributed_", "out_of_scope_", keys=DEPOSIT_TREND_MONEY_KEYS
    )
    assert_direction_counts(totals, growing=1, stable=0, declining=1, insufficient_data=3)


def test_filters_limit_single_and_rows(world: Store) -> None:
    north = asset_deposit_trend_report(world, START, END, depot_code="NORTH")
    assert entry_codes(north, "assets", "asset_code") == ["GEN-1", "GEN-2", "OLD-1"]
    totals = north["totals"]
    assert totals["taken_cents"] == 120001
    assert totals["refunded_cents"] == 27001
    assert totals["closing_custody_cents"] == 97000
    assert totals["out_of_scope_taken_cents"] == 100000
    assert totals["out_of_scope_refunded_cents"] == 10000
    assert totals["out_of_scope_required_cents"] == 105000
    assert totals["out_of_scope_closing_custody_cents"] == 90000
    assert (
        totals["taken_cents"]
        + totals["unattributed_taken_cents"]
        + totals["out_of_scope_taken_cents"]
        == totals["window_taken_cents"]
        == 227778
    )
    tool = asset_deposit_trend_report(world, START, END, category_code="TOOL")
    assert entry_codes(tool, "assets", "asset_code") == ["SAW-1", "IDLE-1"]
    assert tool["totals"]["taken_cents"] == 100000
    both = asset_deposit_trend_report(world, START, END, depot_code="SOUTH", category_code="POWER")
    assert both["assets"] == []
    assert both["totals"]["taken_cents"] == 0
    assert both["totals"]["out_of_scope_taken_cents"] == 220001

    assert_trend_limited(
        asset_deposit_trend_report,
        world,
        START,
        END,
        "assets",
        "asset_code",
        ["GEN-1", "SAW-1"],
        limit=2,
        count_field="asset_count",
        count=2,
        totals={"taken_cents": 220001},
    )

    assert_trend_single(
        asset_deposit_trend,
        world,
        "SAW-1",
        START,
        END,
        "asset",
        "asset_code",
        2,
        totals={"taken_cents": 220001},
    )
    with raises_code(NotFoundError, "asset_not_found"):
        asset_deposit_trend(world, "NOPE-1", START, END)

    rows = asset_deposit_trend_rows(asset_deposit_trend_report(world, START, END))
    assert len(rows) == 20
    assert rows[0]["asset_code"] == "GEN-1"
    assert rows[0]["month"] == "2026-01"
    assert rows[0]["taken_cents"] == 10000
    assert sum(r["taken_cents"] for r in rows) == 220001
    assert sum(r["net_custody_cents"] for r in rows) == 183000
    assert_trend_rows_refuse_foreign(asset_deposit_trend_rows, "assets", "asset_code", "X")


def test_partial_months_offset_and_empty(world: Store, tmp_path: Path) -> None:
    partial = partial_trend_report(asset_deposit_trend_report, world)
    assert month_field(partial["months"], "month") == ["2026-01", "2026-02"]
    # January checkouts fall before the window and into the opening balance.
    assert partial["totals"]["opening_custody_cents"] == 61001
    assert partial["totals"]["taken_cents"] == 50000
    assert partial["totals"]["refunded_cents"] == 9001
    assert partial["totals"]["closing_custody_cents"] == 102000
    assert partial["totals"]["window_taken_cents"] == 57777
    offset = offset_trend_report(asset_deposit_trend_report, world)
    assert offset["totals"]["window_taken_cents"] == 227778
    empty = empty_trend_report(tmp_path, asset_deposit_trend_report, START, END)
    assert empty["assets"] == []
    assert empty["totals"]["taken_cents"] == 0
    assert empty["totals"]["window_closing_custody_cents"] == 0
    assert month_field(empty["fleet_months"], "taken_cents") == [0, 0, 0, 0]


def test_zero_weights_split_evenly_and_over_refund(store: Store) -> None:
    ids = seed_trend_registry(
        store,
        ("NORTH",),
        ("POWER",),
        ("CUST-1",),
        (("A-1", "NORTH", "POWER"), ("B-1", "NORTH", "POWER"), ("C-1", "NORTH", "POWER")),
    )
    customer, first, second, third = ids["CUST-1"], ids["A-1"], ids["B-1"], ids["C-1"]
    hire_span(
        store,
        1,
        customer,
        [second, first],
        "2026-01-02T09:00:00Z",
        "2026-01-09T09:00:00Z",
        10001,
        line_deposit_cents=0,
    )
    insert_payment(store, customer, 1, "refund", 3001, "2026-02-02T09:00:00Z", "deposit refund")
    hire_span(
        store,
        2,
        customer,
        [third],
        "2026-01-02T09:00:00Z",
        "2026-01-09T09:00:00Z",
        1000,
        line_deposit_cents=1000,
    )
    insert_payment(store, customer, 2, "refund", 1500, "2026-02-02T09:00:00Z", "deposit refund")
    assets = by_code(asset_deposit_trend_report(store, START, END)["assets"], "asset_code")
    assert assets["A-1"]["taken_cents"] == 5001  # even split, odd cent first line
    assert assets["B-1"]["taken_cents"] == 5000
    assert assets["A-1"]["refunded_cents"] == 1501
    assert assets["B-1"]["refunded_cents"] == 1500
    assert assets["A-1"]["closing_custody_cents"] == 3500
    assert assets["A-1"]["required_cents"] == 0
    assert assets["A-1"]["coverage_percent"] is None
    assert assets["C-1"]["closing_custody_cents"] == -500
    assert_fields(
        assets["C-1"], reasons=["single_active_month", "refunds_exceed_taken", "over_refunded"]
    )


def test_validation(world: Store) -> None:
    assert_trend_validation(
        asset_deposit_trend_report,
        world,
        "2026-01-01T00:00:00Z",
        "2026-05-01T00:00:00Z",
        filters={"depot_code": "EAST", "category_code": "HEAVY"},
        broken_tz=True,
    )
