"""Category charge trend: exact charge mix, slope and reconciliation."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from conftest import (
    BrokenTz,
    OffsetlessTz,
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
    seed_monthly_charges,
)
from kitward.category_charge_trend import (
    category_charge_trend,
    category_charge_trend_report,
    category_charge_trend_rows,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
END = datetime(2026, 5, 1, tzinfo=timezone.utc)


@pytest.fixture()
def world(store: Store) -> Store:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    east = insert_depot(store, "EAST", active=0)
    power = insert_category(store, "POWER")
    tool = insert_category(store, "TOOL")
    insert_category(store, "EMPTYCAT")
    alpha = insert_customer(store, "ALPHA")
    beta = insert_customer(store, "BETA")
    gamma = insert_customer(store, "GAMMA")
    gen = insert_asset(store, "GEN-1", north, power)
    gen2 = insert_asset(store, "GEN-2", north, power)
    saw = insert_asset(store, "SAW-1", south, tool)
    old = insert_asset(store, "OLD-1", east, tool, status="retired")

    insert_returned_rental(
        store,
        1,
        alpha,
        [gen],
        checked_out_at="2026-01-02T09:00:00Z",
        due_at="2026-04-09T09:00:00Z",
        deposit_held_cents=50_000,
    )
    seed_monthly_charges(store, 1, "rental", (10000, 10000, 10000, 10000))
    seed_monthly_charges(store, 1, "late", (1000, 2000, 3000, 4000), day=6)
    insert_charge(store, 1, "cleaning", -500, "2026-02-07T09:00:00Z")
    insert_charge(store, 1, "damage", 2000, "2026-04-07T09:00:00Z")
    insert_charge(store, 1, "rental", 999999, "2025-12-31T23:59:59Z")  # before
    insert_charge(store, 1, "rental", 888888, "2026-05-01T00:00:00Z")  # end excluded

    insert_returned_rental(
        store,
        2,
        beta,
        [saw],
        checked_out_at="2026-01-02T09:00:00Z",
        due_at="2026-04-09T09:00:00Z",
        deposit_held_cents=0,
    )
    seed_monthly_charges(store, 2, "rental", (20000, 20000, 20000, 20000))
    seed_monthly_charges(store, 2, "late", (4000, 3000, 2000, 1000), day=6)

    # Mixed-category hire: odd cents split across lines, remainder to
    # the first line (NORTH/POWER before SOUTH/TOOL); zero still counts.
    insert_returned_rental(
        store,
        3,
        gamma,
        [gen2, saw],
        checked_out_at="2026-04-02T09:00:00Z",
        due_at="2026-04-09T09:00:00Z",
        deposit_held_cents=0,
    )
    insert_charge(store, 3, "rental", 10001, "2026-04-05T09:00:00Z")
    insert_charge(store, 3, "damage", 2001, "2026-04-06T09:00:00Z")
    insert_charge(store, 3, "other", 0, "2026-04-07T09:00:00Z")

    # Retired TOOL asset charged once; line-less charges unattributed.
    insert_returned_rental(
        store,
        4,
        gamma,
        [old],
        checked_out_at="2026-01-02T09:00:00Z",
        due_at="2026-01-09T09:00:00Z",
        deposit_held_cents=0,
    )
    insert_charge(store, 4, "other", 777, "2026-01-05T09:00:00Z")
    insert_returned_rental(
        store,
        5,
        gamma,
        [],
        checked_out_at="2026-01-02T09:00:00Z",
        due_at="2026-01-09T09:00:00Z",
        deposit_held_cents=0,
    )
    insert_charge(store, 5, "other", 8554, "2026-01-05T09:00:00Z")
    return store


def test_exact_months_mix_trend_and_ranking(world: Store) -> None:
    before = audit_count(world)
    report = category_charge_trend_report(world, START, END)
    assert audit_count(world) == before  # read-only
    assert month_field(report["months"], "month") == ["2026-01", "2026-02", "2026-03", "2026-04"]
    assert all(m["complete"] for m in report["months"])
    assert [e["category_code"] for e in report["categories"]] == ["POWER", "TOOL", "EMPTYCAT"]
    categories = by_code(report["categories"], "category_code")

    power = categories["POWER"]
    assert power["rank"] == 1
    assert power["registered_asset_count"] == 2
    assert power["registered_depot_count"] == 1
    assert power["charged_asset_count"] == 2
    assert power["rental_count"] == 2
    assert month_field(power["months"], "extras_cents") == [1000, 1500, 3000, 7001]
    assert month_field(power["months"], "rental_cents") == [10000, 10000, 10000, 15001]
    assert month_field(power["months"], "net_charges_cents") == [11000, 11500, 13000, 22002]
    assert month_field(power["months"], "credits_cents") == [0, 500, 0, 0]
    assert month_field(power["months"], "charge_count") == [2, 3, 2, 6]
    assert month_field(power["months"], "zero_count") == [0, 0, 0, 1]
    assert month_field(power["months"], "asset_count") == [1, 1, 1, 2]
    assert month_field(power["months"], "cumulative_extras_cents") == [1000, 2500, 5500, 12501]
    assert power["gross_charges_cents"] == 58002
    assert power["credits_cents"] == 500
    assert power["net_charges_cents"] == 57502
    assert power["extras_cents"] == 12501
    assert power["late_cents"] == 10000 and power["late_charge_count"] == 4
    assert power["damage_cents"] == 3001 and power["damage_charge_count"] == 2
    assert power["cleaning_cents"] == -500
    assert power["direction"] == "growing"
    assert power["slope_cents_per_month"] == 1950.3
    assert power["share_of_scope_extras_percent"] == 51.49
    assert power["credit_rate_percent"] == 0.86
    assert power["extras_share_of_net_percent"] == 21.74
    assert power["reasons"] == ["extras_rising", "damage_present", "late_present"]

    tool = categories["TOOL"]
    assert tool["rank"] == 2
    assert tool["registered_asset_count"] == 2
    assert tool["registered_depot_count"] == 2
    assert month_field(tool["months"], "extras_cents") == [4777, 3000, 2000, 2000]
    assert month_field(tool["months"], "rental_cents") == [20000, 20000, 20000, 25000]
    assert tool["net_charges_cents"] == 96777
    assert tool["extras_cents"] == 11777
    assert tool["rental_cents"] == 85000
    assert tool["direction"] == "declining"
    assert tool["slope_cents_per_month"] == -933.1
    assert tool["reasons"] == [
        "extras_falling",
        "damage_present",
        "late_present",
        "retired_asset_charges",
    ]

    empty = categories["EMPTYCAT"]
    assert empty["charge_count"] == 0
    assert empty["reasons"] == ["no_charges", "empty_category"]
    assert empty["share_of_scope_extras_percent"] == 0.0

    fleet = report["fleet_months"]
    assert month_field(fleet, "extras_cents") == [5777, 4500, 5000, 9001]
    assert month_field(fleet, "net_charges_cents") == [35777, 34500, 35000, 49002]
    assert month_field(fleet, "unattributed_extras_cents") == [8554, 0, 0, 0]
    assert month_field(fleet, "active_category_count") == [2, 2, 2, 2]
    totals = report["totals"]
    assert totals["category_count"] == 3 and totals["active_category_count"] == 2
    assert totals["top_category"] == "POWER"
    assert totals["extras_cents"] == 24278
    assert totals["net_charges_cents"] == 154279
    assert totals["charge_count"] == 25  # line incidences
    assert totals["unattributed_extras_cents"] == 8554
    assert totals["out_of_scope_extras_cents"] == 0
    assert totals["window_extras_cents"] == 32832
    assert totals["window_net_charges_cents"] == 162833
    assert totals["window_charge_count"] == 23  # charge rows
    assert totals["window_rental_count"] == 5
    assert_payment_totals_reconcile(
        totals,
        "",
        "unattributed_",
        "out_of_scope_",
        keys=("gross_charges_cents", "credits_cents", "net_charges_cents", "extras_cents"),
    )
    assert totals["direction_counts"] == {
        "growing": 1,
        "stable": 0,
        "declining": 1,
        "insufficient_data": 1,
    }


def test_filters_limit_single_and_rows(world: Store) -> None:
    north = category_charge_trend_report(world, START, END, depot_code="NORTH")
    categories = by_code(north["categories"], "category_code")
    assert categories["POWER"]["extras_cents"] == 12501  # both lines homed NORTH
    assert categories["TOOL"]["charge_count"] == 0  # SOUTH/EAST lines out of scope
    totals = north["totals"]
    assert totals["extras_cents"] == 12501
    assert totals["out_of_scope_extras_cents"] == 11777
    assert totals["unattributed_extras_cents"] == 8554
    assert totals["window_extras_cents"] == 32832

    only = category_charge_trend_report(world, START, END, category_code="TOOL")
    assert [e["category_code"] for e in only["categories"]] == ["TOOL"]
    assert only["categories"][0]["rank"] == 2  # fleet rank kept
    assert only["totals"]["extras_cents"] == 24278  # totals cover the fleet

    limited = category_charge_trend_report(world, START, END, limit=1)
    assert [e["category_code"] for e in limited["categories"]] == ["POWER"]
    assert limited["truncated"] is True
    assert limited["totals"]["extras_cents"] == 24278

    single = category_charge_trend(world, "TOOL", START, END)
    assert single["category"]["category_code"] == "TOOL"
    assert single["category"]["rank"] == 2
    assert single["totals"]["top_category"] == "POWER"
    with raises_code(NotFoundError, "category_not_found"):
        category_charge_trend(world, "NOWHERE", START, END)
    with raises_code(NotFoundError, "category_not_found"):
        category_charge_trend_report(world, START, END, category_code="NOWHERE")
    with raises_code(NotFoundError, "depot_not_found"):
        category_charge_trend_report(world, START, END, depot_code="NOWHERE")

    rows = category_charge_trend_rows(category_charge_trend_report(world, START, END))
    assert len(rows) == 12
    assert sum(r["extras_cents"] for r in rows) == 24278
    assert sum(r["net_charges_cents"] for r in rows) == 154279
    assert rows[0]["category_code"] == "POWER" and rows[0]["rank"] == 1
    with raises_code(ValidationError, "bad_report"):
        category_charge_trend_rows({"categories": [{"category_code": "X"}]})
    with raises_code(ValidationError, "bad_report"):
        category_charge_trend_rows({})


def test_partial_months_offsets_and_empty_store(world: Store, tmp_path: Path) -> None:
    partial = category_charge_trend_report(world, "2026-01-15T00:00:00Z", "2026-03-15T00:00:00Z")
    assert month_field(partial["months"], "month") == ["2026-01", "2026-02", "2026-03"]
    assert month_field(partial["months"], "complete") == [False, True, False]
    assert month_field(partial["fleet_months"], "extras_cents") == [0, 4500, 5000]

    offset = category_charge_trend_report(
        world, "2026-01-01T05:30:00+05:30", "2026-05-01T05:30:00+05:30"
    )
    plain = category_charge_trend_report(world, START, END)
    assert offset["starts_at"] == plain["starts_at"] == "2026-01-01T00:00:00Z"
    assert offset["totals"] == plain["totals"]

    fresh = Store.open(tmp_path / "fresh.db")
    empty = category_charge_trend_report(fresh, START, END)
    fresh.close()
    assert empty["categories"] == [] and empty["category_count"] == 0
    assert empty["totals"]["top_category"] is None
    assert empty["totals"]["extras_cents"] == 0
    assert month_field(empty["fleet_months"], "extras_cents") == [0, 0, 0, 0]


def test_validation(world: Store) -> None:
    assert_trend_validation(
        category_charge_trend_report, world, "2026-01-01T00:00:00Z", "2026-05-01T00:00:00Z"
    )
    for bad in (
        datetime(2026, 1, 1, tzinfo=BrokenTz()),
        datetime(2026, 1, 1, tzinfo=WideTz()),
        datetime(2026, 1, 1, tzinfo=OffsetlessTz()),
    ):
        with raises_code(ValidationError, "bad_time"):
            category_charge_trend_report(world, bad, END)
    with raises_code(ValidationError, "blank"):
        category_charge_trend_report(world, START, END, category_code="  ")
