"""Asset charge trend: exact extras months, split, slope and reconciliation."""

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
    insert_asset,
    insert_category,
    insert_charge,
    insert_customer,
    insert_depot,
    insert_returned_rental,
    month_field,
    raises_code,
)
from kitward.asset_charge_trend import (
    asset_charge_trend,
    asset_charge_trend_report,
    asset_charge_trend_rows,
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
    gen1 = insert_asset(store, "GEN-1", north, power, replacement_cents=1_000_000)
    gen2 = insert_asset(store, "GEN-2", north, power, replacement_cents=500_000)
    saw = insert_asset(store, "SAW-1", south, tool, replacement_cents=300_000)
    old = insert_asset(store, "OLD-1", north, power, replacement_cents=900_000, status="retired")
    insert_asset(store, "IDLE-1", south, tool, replacement_cents=0)

    insert_returned_rental(
        store,
        1,
        customer,
        [gen1],
        checked_out_at="2026-01-02T09:00:00Z",
        due_at="2026-04-09T09:00:00Z",
        deposit_held_cents=50_000,
    )
    for month in (1, 2, 3, 4):
        insert_charge(store, 1, "rental", 10000, f"2026-{month:02d}-05T09:00:00Z")
        insert_charge(store, 1, "late", month * 1000, f"2026-{month:02d}-06T09:00:00Z")
    insert_charge(store, 1, "cleaning", -500, "2026-02-07T09:00:00Z")  # credit
    insert_charge(store, 1, "damage", 2000, "2026-04-07T09:00:00Z")
    insert_charge(store, 1, "rental", 999999, "2025-12-31T23:59:59Z")  # before
    insert_charge(store, 1, "rental", 888888, "2026-05-01T00:00:00Z")  # end excluded

    insert_returned_rental(
        store,
        2,
        customer,
        [saw],
        checked_out_at="2026-01-02T09:00:00Z",
        due_at="2026-04-09T09:00:00Z",
        deposit_held_cents=0,
    )
    for month, late in ((1, 4000), (2, 3000), (3, 2000), (4, 1000)):
        insert_charge(store, 2, "rental", 20000, f"2026-{month:02d}-05T09:00:00Z")
        insert_charge(store, 2, "late", late, f"2026-{month:02d}-06T09:00:00Z")

    # Shared hire: GEN-2 takes each odd cent (NORTH, earlier asset code).
    insert_returned_rental(
        store,
        3,
        customer,
        [old, gen2],
        checked_out_at="2026-01-03T09:00:00Z",
        due_at="2026-01-09T09:00:00Z",
        deposit_held_cents=0,
    )
    insert_charge(store, 3, "rental", 10001, "2026-01-05T09:00:00Z")
    insert_charge(store, 3, "damage", 2001, "2026-01-06T09:00:00Z")
    insert_charge(store, 3, "other", 0, "2026-01-07T09:00:00Z")  # zero incidence

    # No lines: unattributed, never guessed onto an asset.
    insert_returned_rental(
        store,
        4,
        customer,
        [],
        checked_out_at="2026-02-02T09:00:00Z",
        due_at="2026-02-09T09:00:00Z",
        deposit_held_cents=0,
    )
    insert_charge(store, 4, "rental", 7777, "2026-02-05T09:00:00Z")
    insert_charge(store, 4, "late", 777, "2026-02-06T09:00:00Z")
    return store


def test_exact_months_trend_and_ranking(world: Store) -> None:
    before = audit_count(world)
    report = asset_charge_trend_report(world, START, END)
    assert audit_count(world) == before  # read-only
    assert month_field(report["months"], "month") == [
        "2026-01",
        "2026-02",
        "2026-03",
        "2026-04",
    ]
    assert all(month_field(report["months"], "complete"))
    # Ranked by extras burden, not by net billed.
    assert month_field(report["assets"], "asset_code") == [
        "GEN-1",
        "SAW-1",
        "GEN-2",
        "OLD-1",
        "IDLE-1",
    ]
    assets = by_code(report["assets"], "asset_code")

    gen = assets["GEN-1"]
    assert gen["rank"] == 1
    assert month_field(gen["months"], "extras_cents") == [1000, 1500, 3000, 6000]
    assert month_field(gen["months"], "rental_cents") == [10000, 10000, 10000, 10000]
    assert month_field(gen["months"], "net_charges_cents") == [11000, 11500, 13000, 16000]
    assert month_field(gen["months"], "gross_charges_cents") == [11000, 12000, 13000, 16000]
    assert month_field(gen["months"], "credits_cents") == [0, 500, 0, 0]
    assert month_field(gen["months"], "charge_count") == [2, 3, 2, 3]
    assert month_field(gen["months"], "positive_count") == [2, 2, 2, 3]
    assert month_field(gen["months"], "negative_count") == [0, 1, 0, 0]
    assert month_field(gen["months"], "cumulative_extras_cents") == [1000, 2500, 5500, 11500]
    assert month_field(gen["months"], "change_cents") == [None, 500, 1500, 3000]
    assert month_field(gen["months"], "change_percent") == [None, 50.0, 100.0, 100.0]
    assert month_field(gen["months"], "trailing_3m_average_extras_cents") == [
        None,
        None,
        1833.33,
        3500.0,
    ]
    assert gen["months"][1]["credit_rate_percent"] == 4.17
    assert gen["months"][3]["extras_share_of_net_percent"] == 37.5
    assert gen["months"][0]["share_of_scope_extras_percent"] == 14.28
    assert gen["months"][0]["average_net_per_charge_cents"] == 5500.0
    assert gen["gross_charges_cents"] == 52000
    assert gen["credits_cents"] == 500
    assert gen["net_charges_cents"] == 51500
    assert gen["rental_cents"] == 40000
    assert gen["extras_cents"] == 11500
    assert gen["charge_count"] == 10
    assert gen["rental_count"] == 1
    assert (gen["rental_cents"], gen["late_cents"], gen["damage_cents"]) == (40000, 10000, 2000)
    assert (gen["cleaning_cents"], gen["delivery_cents"], gen["other_cents"]) == (-500, 0, 0)
    assert (gen["rental_charge_count"], gen["late_charge_count"]) == (4, 4)
    assert (gen["damage_charge_count"], gen["cleaning_charge_count"]) == (1, 1)
    assert (gen["delivery_charge_count"], gen["other_charge_count"]) == (0, 0)
    assert gen["direction"] == "growing"
    assert gen["slope_cents_per_month"] == 1650.0
    assert gen["intercept_cents"] == 400.0
    assert gen["mean_monthly_extras_cents"] == 2875.0
    assert gen["annualised_extras_run_rate_cents"] == 34500.0
    assert gen["first_half_extras_cents"] == 2500
    assert gen["second_half_extras_cents"] == 9000
    assert gen["momentum_cents"] == 6500
    assert gen["momentum_percent"] == 260.0
    assert gen["peak_month"] == "2026-04"
    assert gen["peak_extras_cents"] == 6000
    assert gen["trough_month"] == "2026-01"
    assert gen["growth_streak_months"] == 3
    assert gen["decline_streak_months"] == 0
    assert gen["share_of_scope_extras_percent"] == 48.93
    assert gen["credit_rate_percent"] == 0.96
    assert gen["extras_share_of_net_percent"] == 22.33
    assert gen["rental_share_of_net_percent"] == 77.67
    assert gen["net_per_rental_cents"] == 51500.0
    assert gen["extras_per_rental_cents"] == 11500.0
    assert gen["net_per_charge_cents"] == 5150.0
    assert gen["charges_per_rental"] == 10.0
    assert gen["reasons"] == ["extras_rising", "damage_present", "late_present"]

    saw = assets["SAW-1"]
    assert saw["rank"] == 2
    assert month_field(saw["months"], "extras_cents") == [4000, 3000, 2000, 1000]
    assert saw["net_charges_cents"] == 90000
    assert saw["extras_cents"] == 10000
    assert saw["direction"] == "declining"
    assert saw["slope_cents_per_month"] == -1000.0
    assert saw["momentum_cents"] == -4000
    assert saw["momentum_percent"] == -57.14
    assert saw["decline_streak_months"] == 3
    assert saw["share_of_scope_extras_percent"] == 42.55
    assert saw["reasons"] == ["extras_falling", "late_present"]

    gen2 = assets["GEN-2"]
    assert gen2["extras_cents"] == 1001  # odd damage cent, first line
    assert gen2["net_charges_cents"] == 6002
    assert gen2["charge_count"] == 3
    assert gen2["zero_count"] == 1
    assert gen2["direction"] == "insufficient_data"
    assert gen2["reasons"] == ["single_active_month", "damage_present"]
    old = assets["OLD-1"]
    assert old["extras_cents"] == 1000
    assert old["net_charges_cents"] == 6000
    assert old["reasons"] == ["single_active_month", "damage_present", "charges_after_retirement"]
    idle = assets["IDLE-1"]
    assert idle["extras_cents"] == 0
    assert idle["direction"] == "insufficient_data"
    assert idle["peak_month"] is None
    assert idle["net_per_rental_cents"] is None
    assert idle["charges_per_rental"] is None
    assert idle["reasons"] == ["no_charges"]


def test_fleet_months_and_reconciliation(world: Store) -> None:
    report = asset_charge_trend_report(world, START, END)
    fleet = report["fleet_months"]
    assert month_field(fleet, "extras_cents") == [7001, 4500, 5000, 7000]
    assert month_field(fleet, "net_charges_cents") == [47002, 34500, 35000, 37000]
    assert month_field(fleet, "unattributed_extras_cents") == [0, 777, 0, 0]
    assert month_field(fleet, "unattributed_net_charges_cents") == [0, 8554, 0, 0]
    assert month_field(fleet, "rental_count") == [3, 2, 2, 2]
    assert month_field(fleet, "active_asset_count") == [4, 2, 2, 2]
    assert fleet[-1]["cumulative_extras_cents"] == 23501
    totals = report["totals"]
    assert totals["asset_count"] == 5
    assert totals["active_asset_count"] == 4
    assert totals["month_count"] == 4
    assert totals["gross_charges_cents"] == 154002
    assert totals["credits_cents"] == 500
    assert totals["net_charges_cents"] == 153502
    assert totals["rental_cents"] == 130001
    assert totals["extras_cents"] == 23501
    # Scope counts are incidences: the shared hire counts per asset.
    assert totals["charge_count"] == 24
    assert totals["window_charge_count"] == 23
    assert totals["window_rental_count"] == 4
    assert totals["unattributed_net_charges_cents"] == 8554
    assert totals["unattributed_extras_cents"] == 777
    assert totals["out_of_scope_net_charges_cents"] == 0
    assert totals["window_gross_charges_cents"] == 162556
    assert totals["window_credits_cents"] == 500
    assert totals["window_net_charges_cents"] == 162056
    assert totals["window_rental_cents"] == 137778
    assert totals["window_extras_cents"] == 24278
    assert (totals["rental_cents"], totals["late_cents"], totals["damage_cents"]) == (
        130001,
        20000,
        4001,
    )
    assert (totals["cleaning_cents"], totals["delivery_cents"], totals["other_cents"]) == (
        -500,
        0,
        0,
    )
    assert_payment_totals_reconcile(
        totals,
        "",
        "unattributed_",
        "out_of_scope_",
        keys=(
            "gross_charges_cents",
            "credits_cents",
            "net_charges_cents",
            "rental_cents",
            "extras_cents",
        ),
    )
    assert totals["direction_counts"] == {
        "growing": 1,
        "stable": 0,
        "declining": 1,
        "insufficient_data": 3,
    }


def test_filters_limit_single_and_rows(world: Store) -> None:
    north = asset_charge_trend_report(world, START, END, depot_code="NORTH")
    assert month_field(north["assets"], "asset_code") == ["GEN-1", "GEN-2", "OLD-1"]
    totals = north["totals"]
    assert totals["extras_cents"] == 13501
    assert totals["net_charges_cents"] == 63502
    assert totals["out_of_scope_extras_cents"] == 10000
    assert totals["out_of_scope_net_charges_cents"] == 90000
    assert (
        totals["extras_cents"]
        + totals["unattributed_extras_cents"]
        + totals["out_of_scope_extras_cents"]
        == totals["window_extras_cents"]
        == 24278
    )
    tool = asset_charge_trend_report(world, START, END, category_code="TOOL")
    assert month_field(tool["assets"], "asset_code") == ["SAW-1", "IDLE-1"]
    assert tool["totals"]["extras_cents"] == 10000
    both = asset_charge_trend_report(world, START, END, depot_code="SOUTH", category_code="POWER")
    assert both["assets"] == []
    assert both["totals"]["extras_cents"] == 0
    assert both["totals"]["out_of_scope_extras_cents"] == 23501

    limited = asset_charge_trend_report(world, START, END, limit=2)
    assert month_field(limited["assets"], "asset_code") == ["GEN-1", "SAW-1"]
    assert limited["truncated"] is True
    assert limited["asset_count"] == 2
    assert limited["totals"]["extras_cents"] == 23501  # totals cover all

    single = asset_charge_trend(world, "SAW-1", START, END)
    assert single["asset"]["asset_code"] == "SAW-1"
    assert single["asset"]["rank"] == 2
    assert single["totals"]["extras_cents"] == 23501
    with raises_code(NotFoundError, "asset_not_found"):
        asset_charge_trend(world, "NOPE-1", START, END)

    rows = asset_charge_trend_rows(asset_charge_trend_report(world, START, END))
    assert len(rows) == 20
    assert rows[0]["asset_code"] == "GEN-1"
    assert rows[0]["month"] == "2026-01"
    assert rows[0]["extras_cents"] == 1000
    assert sum(r["extras_cents"] for r in rows) == 23501
    assert sum(r["net_charges_cents"] for r in rows) == 153502
    with raises_code(ValidationError, "bad_report"):
        asset_charge_trend_rows({"assets": [{"asset_code": "X"}]})
    with raises_code(ValidationError, "bad_report"):
        asset_charge_trend_rows({})


def test_partial_months_offset_and_empty(world: Store, tmp_path: Path) -> None:
    partial = asset_charge_trend_report(world, "2026-01-15T00:00:00Z", "2026-02-15T00:00:00Z")
    assert month_field(partial["months"], "month") == ["2026-01", "2026-02"]
    assert month_field(partial["months"], "complete") == [False, False]
    # January charges on the 5th-7th fall before the window; February's count.
    assert partial["totals"]["window_net_charges_cents"] == 43054
    assert partial["totals"]["window_extras_cents"] == 5277
    offset = asset_charge_trend_report(
        world, "2026-01-01T02:00:00+02:00", "2026-05-01T02:00:00+02:00"
    )
    assert offset["totals"]["window_net_charges_cents"] == 162056
    fresh = Store.open(tmp_path / "empty.db")
    try:
        empty = asset_charge_trend_report(fresh, START, END)
    finally:
        fresh.close()
    assert empty["assets"] == []
    assert empty["totals"]["extras_cents"] == 0
    assert empty["totals"]["window_net_charges_cents"] == 0
    assert month_field(empty["fleet_months"], "extras_cents") == [0, 0, 0, 0]


def test_validation(world: Store) -> None:
    assert_trend_validation(
        asset_charge_trend_report, world, "2026-01-01T00:00:00Z", "2026-05-01T00:00:00Z"
    )

    for bad in (BrokenTz(), WideTz()):
        with raises_code(ValidationError, "bad_time"):
            asset_charge_trend_report(world, datetime(2026, 1, 1, tzinfo=bad), END)
    with raises_code(NotFoundError, "depot_not_found"):
        asset_charge_trend_report(world, START, END, depot_code="EAST")
    with raises_code(NotFoundError, "category_not_found"):
        asset_charge_trend_report(world, START, END, category_code="HEAVY")
