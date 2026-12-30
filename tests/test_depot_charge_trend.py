"""Depot charge trend: exact charge mix, slope and reconciliation."""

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
from kitward.depot_charge_trend import (
    depot_charge_trend,
    depot_charge_trend_report,
    depot_charge_trend_rows,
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
    insert_depot(store, "EMPTY")
    power, tool = insert_category(store, "POWER"), insert_category(store, "TOOL")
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

    # Cross-depot hire: odd cents split across lines, the sign-carrying
    # remainder to the first line (NORTH before SOUTH); a zero charge
    # still counts as an incidence at both depots.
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

    # Inactive depot still charged once; line-less charges unattributed.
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
    report = depot_charge_trend_report(world, START, END)
    assert audit_count(world) == before  # read-only
    assert month_field(report["months"], "month") == ["2026-01", "2026-02", "2026-03", "2026-04"]
    assert all(m["complete"] for m in report["months"])
    assert [e["depot_code"] for e in report["depots"]] == ["NORTH", "SOUTH", "EAST", "EMPTY"]
    depots = by_code(report["depots"], "depot_code")

    north = depots["NORTH"]
    assert north["rank"] == 1 and north["active"] is True
    assert north["registered_asset_count"] == 2
    assert north["charged_asset_count"] == 2
    assert north["rental_count"] == 2
    assert month_field(north["months"], "extras_cents") == [1000, 1500, 3000, 7001]
    assert month_field(north["months"], "rental_cents") == [10000, 10000, 10000, 15001]
    assert month_field(north["months"], "net_charges_cents") == [11000, 11500, 13000, 22002]
    assert month_field(north["months"], "credits_cents") == [0, 500, 0, 0]
    assert month_field(north["months"], "charge_count") == [2, 3, 2, 6]
    assert month_field(north["months"], "zero_count") == [0, 0, 0, 1]
    assert month_field(north["months"], "asset_count") == [1, 1, 1, 2]
    assert month_field(north["months"], "cumulative_extras_cents") == [1000, 2500, 5500, 12501]
    assert north["gross_charges_cents"] == 58002
    assert north["credits_cents"] == 500
    assert north["net_charges_cents"] == 57502
    assert north["extras_cents"] == 12501
    assert north["late_cents"] == 10000 and north["late_charge_count"] == 4
    assert north["damage_cents"] == 3001 and north["damage_charge_count"] == 2
    assert north["cleaning_cents"] == -500
    assert north["direction"] == "growing"
    assert north["slope_cents_per_month"] == 1950.3
    assert north["share_of_scope_extras_percent"] == 51.49
    assert north["credit_rate_percent"] == 0.86
    assert north["extras_share_of_net_percent"] == 21.74
    assert north["reasons"] == ["extras_rising", "damage_present", "late_present"]

    south = depots["SOUTH"]
    assert south["rank"] == 2
    assert month_field(south["months"], "extras_cents") == [4000, 3000, 2000, 2000]
    assert south["net_charges_cents"] == 96000
    assert south["extras_cents"] == 11000
    assert south["rental_cents"] == 85000
    assert south["direction"] == "declining"
    assert south["slope_cents_per_month"] == -700.0
    assert south["reasons"] == ["extras_falling", "damage_present", "late_present"]

    east = depots["EAST"]
    assert east["active"] is False
    assert east["extras_cents"] == 777
    assert east["direction"] == "insufficient_data"
    assert east["reasons"] == ["single_active_month", "extras_heavy", "inactive_depot_charges"]
    empty = depots["EMPTY"]
    assert empty["charge_count"] == 0 and empty["reasons"] == ["no_charges"]
    assert empty["share_of_scope_extras_percent"] == 0.0

    fleet = report["fleet_months"]
    assert month_field(fleet, "extras_cents") == [5777, 4500, 5000, 9001]
    assert month_field(fleet, "net_charges_cents") == [35777, 34500, 35000, 49002]
    assert month_field(fleet, "unattributed_extras_cents") == [8554, 0, 0, 0]
    assert month_field(fleet, "active_depot_count") == [3, 2, 2, 2]
    totals = report["totals"]
    assert totals["depot_count"] == 4 and totals["active_depot_count"] == 3
    assert totals["top_depot"] == "NORTH"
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
        "insufficient_data": 2,
    }


def test_filters_limit_single_and_rows(world: Store) -> None:
    power = depot_charge_trend_report(world, START, END, category_code="POWER")
    depots = by_code(power["depots"], "depot_code")
    assert depots["NORTH"]["extras_cents"] == 12501  # both its lines are POWER
    assert depots["SOUTH"]["charge_count"] == 0  # TOOL lines out of scope
    assert depots["EAST"]["charge_count"] == 0
    totals = power["totals"]
    assert totals["extras_cents"] == 12501
    assert totals["out_of_scope_extras_cents"] == 11777
    assert totals["unattributed_extras_cents"] == 8554
    assert totals["window_extras_cents"] == 32832

    only = depot_charge_trend_report(world, START, END, depot_code="SOUTH")
    assert [e["depot_code"] for e in only["depots"]] == ["SOUTH"]
    assert only["depots"][0]["rank"] == 2  # fleet rank kept
    assert only["totals"]["extras_cents"] == 24278  # totals cover the fleet

    limited = depot_charge_trend_report(world, START, END, limit=1)
    assert [e["depot_code"] for e in limited["depots"]] == ["NORTH"]
    assert limited["truncated"] is True
    assert limited["totals"]["extras_cents"] == 24278

    single = depot_charge_trend(world, "SOUTH", START, END)
    assert single["depot"]["depot_code"] == "SOUTH"
    assert single["depot"]["rank"] == 2
    assert single["totals"]["top_depot"] == "NORTH"
    with raises_code(NotFoundError, "depot_not_found"):
        depot_charge_trend(world, "NOWHERE", START, END)
    with raises_code(NotFoundError, "depot_not_found"):
        depot_charge_trend_report(world, START, END, depot_code="NOWHERE")
    with raises_code(NotFoundError, "category_not_found"):
        depot_charge_trend_report(world, START, END, category_code="NOWHERE")

    rows = depot_charge_trend_rows(depot_charge_trend_report(world, START, END))
    assert len(rows) == 16
    assert sum(r["extras_cents"] for r in rows) == 24278
    assert sum(r["net_charges_cents"] for r in rows) == 154279
    assert rows[0]["depot_code"] == "NORTH" and rows[0]["rank"] == 1
    with raises_code(ValidationError, "bad_report"):
        depot_charge_trend_rows({"depots": [{"depot_code": "X"}]})
    with raises_code(ValidationError, "bad_report"):
        depot_charge_trend_rows({})


def test_partial_months_offsets_and_empty_store(world: Store, tmp_path: Path) -> None:
    partial = depot_charge_trend_report(world, "2026-01-15T00:00:00Z", "2026-03-15T00:00:00Z")
    assert month_field(partial["months"], "month") == ["2026-01", "2026-02", "2026-03"]
    assert month_field(partial["months"], "complete") == [False, True, False]
    # Charges before the 15th fall outside; February and early March remain.
    assert month_field(partial["fleet_months"], "extras_cents") == [0, 4500, 5000]

    offset = depot_charge_trend_report(
        world, "2026-01-01T05:30:00+05:30", "2026-05-01T05:30:00+05:30"
    )
    plain = depot_charge_trend_report(world, START, END)
    assert offset["starts_at"] == plain["starts_at"] == "2026-01-01T00:00:00Z"
    assert offset["totals"] == plain["totals"]

    fresh = Store.open(tmp_path / "fresh.db")
    empty = depot_charge_trend_report(fresh, START, END)
    fresh.close()
    assert empty["depots"] == [] and empty["depot_count"] == 0
    assert empty["totals"]["top_depot"] is None
    assert empty["totals"]["extras_cents"] == 0
    assert month_field(empty["fleet_months"], "extras_cents") == [0, 0, 0, 0]


def test_validation(world: Store) -> None:
    assert_trend_validation(
        depot_charge_trend_report, world, "2026-01-01T00:00:00Z", "2026-05-01T00:00:00Z"
    )
    for bad in (
        datetime(2026, 1, 1, tzinfo=BrokenTz()),
        datetime(2026, 1, 1, tzinfo=WideTz()),
        datetime(2026, 1, 1, tzinfo=OffsetlessTz()),
    ):
        with raises_code(ValidationError, "bad_time"):
            depot_charge_trend_report(world, bad, END)
    with raises_code(ValidationError, "blank"):
        depot_charge_trend_report(world, START, END, depot_code="  ")
