"""Asset deposit trend: exact custody months, allocation and reconciliation."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from conftest import (
    BrokenTz,
    WideTz,
    assert_payment_totals_reconcile,
    assert_trend_validation,
    audit_count,
    by_code,
    empty_trend_report,
    insert_asset,
    insert_category,
    insert_customer,
    insert_depot,
    insert_payment,
    insert_rental_less_payment,
    insert_returned_rental,
    month_field,
    raises_code,
    seed_monthly_deposit_hires,
)
from kitward.asset_deposit_trend import (
    asset_deposit_trend,
    asset_deposit_trend_report,
    asset_deposit_trend_rows,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
END = datetime(2026, 5, 1, tzinfo=timezone.utc)


@pytest.fixture()
def world(store: Store) -> Store:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    tool = insert_category(store, "TOOL")
    customer = insert_customer(store, "CUST-1")
    gen1 = insert_asset(store, "GEN-1", north, power)
    gen2 = insert_asset(store, "GEN-2", north, power)
    saw = insert_asset(store, "SAW-1", south, tool)
    old = insert_asset(store, "OLD-1", north, power, status="retired")
    idle = insert_asset(store, "IDLE-1", south, tool)

    # Custody taken before the window, partly refunded before and inside it.
    insert_returned_rental(
        store,
        1,
        customer,
        [gen1],
        checked_out_at="2025-12-15T09:00:00Z",
        due_at="2025-12-20T09:00:00Z",
        deposit_held_cents=6000,
        line_deposit_cents=6000,
    )
    insert_payment(store, customer, 1, "refund", 2000, "2025-12-18T09:00:00Z", "deposit refund")
    insert_payment(
        store, customer, 1, "refund", 3000, "2026-01-10T09:00:00Z", "Deposit refund partial"
    )

    # GEN-1: taken grows 10k to 50k against varying required snapshots.
    seed_monthly_deposit_hires(
        store, customer, [gen1], 2, (10000, 20000, 30000, 50000), (12000, 20000, 25000, 40000)
    )
    insert_payment(store, customer, 2, "refund", 5000, "2026-02-06T09:00:00Z", "deposit refund")
    insert_payment(store, customer, 4, "refund", 15000, "2026-04-10T09:00:00Z", "deposit refund")
    # Neither moves custody: an ordinary refund and a deposit payment row.
    insert_payment(store, customer, 2, "refund", 8888, "2026-02-07T09:00:00Z", "goodwill")
    insert_payment(store, customer, 2, "deposit", 9999, "2026-01-02T09:00:00Z")

    # SAW-1: taken declines 40k to 10k, fully covered, one refund.
    seed_monthly_deposit_hires(store, customer, [saw], 6, (40000, 30000, 20000, 10000))
    insert_payment(store, customer, 9, "refund", 10000, "2026-04-12T09:00:00Z", "deposit refund")

    # Shared hire: custody splits by line deposit weight (30k to 10k).
    insert_returned_rental(
        store,
        10,
        customer,
        [old, gen2],
        checked_out_at="2026-01-03T09:00:00Z",
        due_at="2026-01-09T09:00:00Z",
        deposit_held_cents=10001,
    )
    store.connection.execute(
        "UPDATE reservation_lines SET deposit_cents = 30000 "
        "WHERE reservation_id = 10 AND asset_id = ?",
        (gen2,),
    )
    store.connection.execute(
        "UPDATE reservation_lines SET deposit_cents = 10000 "
        "WHERE reservation_id = 10 AND asset_id = ?",
        (old,),
    )
    insert_payment(store, customer, 10, "refund", 4001, "2026-02-08T09:00:00Z", "deposit refund")

    # No lines, and a rental-less refund: unattributed, never guessed.
    insert_returned_rental(
        store,
        11,
        customer,
        [],
        checked_out_at="2026-02-02T09:00:00Z",
        due_at="2026-02-09T09:00:00Z",
        deposit_held_cents=7777,
    )
    insert_payment(store, customer, 11, "refund", 777, "2026-03-05T09:00:00Z", "deposit refund")
    insert_rental_less_payment(
        store, customer, "refund", 3333, "2026-03-07T09:00:00Z", "deposit refund"
    )

    # A checkout that took no deposit at all.
    insert_returned_rental(
        store,
        12,
        customer,
        [idle],
        checked_out_at="2026-03-02T09:00:00Z",
        due_at="2026-03-09T09:00:00Z",
        deposit_held_cents=0,
        line_deposit_cents=5000,
    )

    # After the window: excluded at both ends of the custody flow.
    insert_returned_rental(
        store,
        13,
        customer,
        [gen1],
        checked_out_at="2026-05-02T09:00:00Z",
        due_at="2026-05-09T09:00:00Z",
        deposit_held_cents=888888,
    )
    insert_payment(store, customer, 13, "refund", 777777, "2026-05-03T09:00:00Z", "deposit refund")
    return store


def test_exact_months_trend_and_ranking(world: Store) -> None:
    before = audit_count(world)
    report = asset_deposit_trend_report(world, START, END)
    assert audit_count(world) == before  # read-only
    assert month_field(report["months"], "month") == ["2026-01", "2026-02", "2026-03", "2026-04"]
    assert all(m["complete"] for m in report["months"])
    assert [e["asset_code"] for e in report["assets"]] == [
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
    assert month_field(gen["months"], "trailing_3m_average_taken_cents") == [
        None,
        None,
        20000.0,
        33333.33,
    ]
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
    assert old["reasons"] == [
        "single_active_month",
        "under_held",
        "custody_still_held",
        "deposits_after_retirement",
    ]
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
        totals,
        "",
        "unattributed_",
        "out_of_scope_",
        keys=(
            "taken_cents",
            "refunded_cents",
            "net_custody_cents",
            "required_cents",
            "checkout_count",
            "deposit_checkout_count",
            "refund_count",
            "opening_custody_cents",
            "closing_custody_cents",
        ),
    )
    assert totals["direction_counts"] == {
        "growing": 1,
        "stable": 0,
        "declining": 1,
        "insufficient_data": 3,
    }


def test_filters_limit_single_and_rows(world: Store) -> None:
    north = asset_deposit_trend_report(world, START, END, depot_code="NORTH")
    assert [e["asset_code"] for e in north["assets"]] == ["GEN-1", "GEN-2", "OLD-1"]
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
    assert [e["asset_code"] for e in tool["assets"]] == ["SAW-1", "IDLE-1"]
    assert tool["totals"]["taken_cents"] == 100000
    both = asset_deposit_trend_report(world, START, END, depot_code="SOUTH", category_code="POWER")
    assert both["assets"] == []
    assert both["totals"]["taken_cents"] == 0
    assert both["totals"]["out_of_scope_taken_cents"] == 220001

    limited = asset_deposit_trend_report(world, START, END, limit=2)
    assert [e["asset_code"] for e in limited["assets"]] == ["GEN-1", "SAW-1"]
    assert limited["truncated"] is True
    assert limited["asset_count"] == 2
    assert limited["totals"]["taken_cents"] == 220001  # totals cover all

    single = asset_deposit_trend(world, "SAW-1", START, END)
    assert single["asset"]["asset_code"] == "SAW-1"
    assert single["asset"]["rank"] == 2
    assert single["totals"]["taken_cents"] == 220001
    with raises_code(NotFoundError, "asset_not_found"):
        asset_deposit_trend(world, "NOPE-1", START, END)

    rows = asset_deposit_trend_rows(asset_deposit_trend_report(world, START, END))
    assert len(rows) == 20
    assert rows[0]["asset_code"] == "GEN-1"
    assert rows[0]["month"] == "2026-01"
    assert rows[0]["taken_cents"] == 10000
    assert sum(r["taken_cents"] for r in rows) == 220001
    assert sum(r["net_custody_cents"] for r in rows) == 183000
    with raises_code(ValidationError, "bad_report"):
        asset_deposit_trend_rows({"assets": [{"asset_code": "X"}]})
    with raises_code(ValidationError, "bad_report"):
        asset_deposit_trend_rows({})


def test_partial_months_offset_and_empty(world: Store, tmp_path: Path) -> None:
    partial = asset_deposit_trend_report(world, "2026-01-15T00:00:00Z", "2026-02-15T00:00:00Z")
    assert month_field(partial["months"], "month") == ["2026-01", "2026-02"]
    assert month_field(partial["months"], "complete") == [False, False]
    # January checkouts fall before the window and into the opening balance.
    assert partial["totals"]["opening_custody_cents"] == 61001
    assert partial["totals"]["taken_cents"] == 50000
    assert partial["totals"]["refunded_cents"] == 9001
    assert partial["totals"]["closing_custody_cents"] == 102000
    assert partial["totals"]["window_taken_cents"] == 57777
    offset = asset_deposit_trend_report(
        world, "2026-01-01T02:00:00+02:00", "2026-05-01T02:00:00+02:00"
    )
    assert offset["totals"]["window_taken_cents"] == 227778
    empty = empty_trend_report(tmp_path, asset_deposit_trend_report, START, END)
    assert empty["assets"] == []
    assert empty["totals"]["taken_cents"] == 0
    assert empty["totals"]["window_closing_custody_cents"] == 0
    assert month_field(empty["fleet_months"], "taken_cents") == [0, 0, 0, 0]


def test_zero_weights_split_evenly_and_over_refund(store: Store) -> None:
    depot = insert_depot(store, "NORTH")
    category = insert_category(store, "POWER")
    customer = insert_customer(store, "CUST-1")
    first = insert_asset(store, "A-1", depot, category)
    second = insert_asset(store, "B-1", depot, category)
    third = insert_asset(store, "C-1", depot, category)
    insert_returned_rental(
        store,
        1,
        customer,
        [second, first],
        checked_out_at="2026-01-02T09:00:00Z",
        due_at="2026-01-09T09:00:00Z",
        deposit_held_cents=10001,
        line_deposit_cents=0,
    )
    insert_payment(store, customer, 1, "refund", 3001, "2026-02-02T09:00:00Z", "deposit refund")
    insert_returned_rental(
        store,
        2,
        customer,
        [third],
        checked_out_at="2026-01-02T09:00:00Z",
        due_at="2026-01-09T09:00:00Z",
        deposit_held_cents=1000,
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
    assert assets["C-1"]["reasons"] == [
        "single_active_month",
        "refunds_exceed_taken",
        "over_refunded",
    ]


def test_validation(world: Store) -> None:
    assert_trend_validation(
        asset_deposit_trend_report, world, "2026-01-01T00:00:00Z", "2026-05-01T00:00:00Z"
    )

    for bad in (BrokenTz(), WideTz()):
        with raises_code(ValidationError, "bad_time"):
            asset_deposit_trend_report(world, datetime(2026, 1, 1, tzinfo=bad), END)
    with raises_code(NotFoundError, "depot_not_found"):
        asset_deposit_trend_report(world, START, END, depot_code="EAST")
    with raises_code(NotFoundError, "category_not_found"):
        asset_deposit_trend_report(world, START, END, category_code="HEAVY")
