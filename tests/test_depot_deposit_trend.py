"""Depot deposit trend: exact custody movement, slope and reconciliation."""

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
    empty_trend_report,
    insert_asset,
    insert_category,
    insert_customer,
    insert_depot,
    insert_payment,
    insert_returned_rental,
    month_field,
    raises_code,
    seed_monthly_deposit_hires,
)
from kitward.depot_deposit_trend import (
    depot_deposit_trend,
    depot_deposit_trend_report,
    depot_deposit_trend_rows,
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

    # NORTH takes a growing deposit stream; refunds trail behind it,
    # one marker spelled with different case (matched as the ledger does).
    seed_monthly_deposit_hires(store, alpha, [gen], 1, (10000, 20000, 30000, 40000))
    insert_payment(store, alpha, 1, "refund", 5000, "2026-02-20T09:00:00Z", "deposit refund")
    insert_payment(store, alpha, 2, "refund", 5000, "2026-03-20T09:00:00Z", "Deposit Refund - part")
    insert_payment(store, alpha, 3, "refund", 10000, "2026-04-20T09:00:00Z", "deposit refund")
    # Settlement money and out-of-window custody never enter the flows.
    insert_payment(store, alpha, 1, "refund", 1234, "2026-01-20T09:00:00Z", "goodwill")
    insert_payment(store, alpha, 4, "refund", 8888, "2026-05-01T00:00:00Z", "deposit refund")
    insert_returned_rental(
        store,
        20,
        alpha,
        [gen],
        checked_out_at="2025-12-02T09:00:00Z",
        due_at="2025-12-09T09:00:00Z",
        deposit_held_cents=999999,
    )
    insert_returned_rental(
        store,
        21,
        alpha,
        [gen],
        checked_out_at="2026-02-03T09:00:00Z",
        due_at="2026-02-09T09:00:00Z",
        deposit_held_cents=0,  # zero deposit moves no custody
    )

    # SOUTH takes a shrinking stream with one late refund.
    seed_monthly_deposit_hires(store, beta, [saw], 5, (40000, 30000, 20000, 10000))
    insert_payment(store, beta, 5, "refund", 5000, "2026-04-20T09:00:00Z", "deposit refund")

    # Cross-depot hire: odd cents split across lines, the remainder
    # to the first line (NORTH before SOUTH).
    insert_returned_rental(
        store,
        9,
        gamma,
        [gen2, saw],
        checked_out_at="2026-04-02T09:00:00Z",
        due_at="2026-04-09T09:00:00Z",
        deposit_held_cents=10001,
    )
    # Inactive depot still takes a deposit; line-less custody is
    # unattributed in both directions.
    insert_returned_rental(
        store,
        10,
        gamma,
        [old],
        checked_out_at="2026-01-02T09:00:00Z",
        due_at="2026-01-09T09:00:00Z",
        deposit_held_cents=7777,
    )
    insert_returned_rental(
        store,
        11,
        gamma,
        [],
        checked_out_at="2026-01-02T09:00:00Z",
        due_at="2026-01-09T09:00:00Z",
        deposit_held_cents=8554,
    )
    insert_payment(store, gamma, 11, "refund", 8554, "2026-02-20T09:00:00Z", "deposit refund")
    return store


def test_exact_months_movement_trend_and_ranking(world: Store) -> None:
    before = audit_count(world)
    report = depot_deposit_trend_report(world, START, END)
    assert audit_count(world) == before  # read-only
    assert month_field(report["months"], "month") == ["2026-01", "2026-02", "2026-03", "2026-04"]
    assert all(m["complete"] for m in report["months"])
    assert [e["depot_code"] for e in report["depots"]] == ["NORTH", "SOUTH", "EAST", "EMPTY"]
    depots = by_code(report["depots"], "depot_code")

    north = depots["NORTH"]
    assert north["rank"] == 1 and north["active"] is True
    assert north["registered_asset_count"] == 2
    assert north["deposit_asset_count"] == 2
    assert north["rental_count"] == 5
    assert month_field(north["months"], "taken_cents") == [10000, 20000, 30000, 45001]
    assert month_field(north["months"], "refunded_cents") == [0, 5000, 5000, 10000]
    assert month_field(north["months"], "net_movement_cents") == [10000, 15000, 25000, 35001]
    assert month_field(north["months"], "deposit_count") == [1, 1, 1, 2]
    assert month_field(north["months"], "refund_count") == [0, 1, 1, 1]
    assert month_field(north["months"], "cumulative_net_movement_cents") == [
        10000,
        25000,
        50000,
        85001,
    ]
    assert month_field(north["months"], "refund_rate_percent") == [0.0, 25.0, 16.67, 22.22]
    assert north["taken_cents"] == 105001
    assert north["refunded_cents"] == 20000
    assert north["net_movement_cents"] == 85001
    assert north["direction"] == "growing"
    assert north["slope_cents_per_month"] == 8500.3
    assert north["share_of_scope_taken_percent"] == 48.21
    assert north["refund_rate_percent"] == 19.05
    assert north["reasons"] == ["custody_growing"]

    south = depots["SOUTH"]
    assert south["rank"] == 2
    assert month_field(south["months"], "taken_cents") == [40000, 30000, 20000, 15000]
    assert month_field(south["months"], "net_movement_cents") == [40000, 30000, 20000, 10000]
    assert south["taken_cents"] == 105000
    assert south["refunded_cents"] == 5000
    assert south["net_movement_cents"] == 100000
    assert south["direction"] == "declining"
    assert south["slope_cents_per_month"] == -10000.0
    assert south["reasons"] == ["custody_shrinking"]

    east = depots["EAST"]
    assert east["active"] is False
    assert east["taken_cents"] == 7777 and east["refunded_cents"] == 0
    assert east["direction"] == "insufficient_data"
    assert east["reasons"] == ["single_active_month", "zero_refunds", "inactive_depot_deposits"]
    empty = depots["EMPTY"]
    assert empty["deposit_count"] == 0 and empty["reasons"] == ["no_deposits"]
    assert empty["share_of_scope_taken_percent"] == 0.0
    assert empty["refund_rate_percent"] is None

    fleet = report["fleet_months"]
    assert month_field(fleet, "taken_cents") == [57777, 50000, 50000, 60001]
    assert month_field(fleet, "refunded_cents") == [0, 5000, 5000, 15000]
    assert month_field(fleet, "net_movement_cents") == [57777, 45000, 45000, 45001]
    assert month_field(fleet, "unattributed_taken_cents") == [8554, 0, 0, 0]
    assert month_field(fleet, "unattributed_refunded_cents") == [0, 8554, 0, 0]
    assert month_field(fleet, "active_depot_count") == [3, 2, 2, 2]
    totals = report["totals"]
    assert totals["depot_count"] == 4 and totals["active_depot_count"] == 3
    assert totals["top_depot"] == "NORTH"
    assert totals["taken_cents"] == 217778
    assert totals["refunded_cents"] == 25000
    assert totals["net_movement_cents"] == 192778
    assert totals["deposit_count"] == 11  # line incidences
    assert totals["refund_count"] == 4
    assert totals["unattributed_taken_cents"] == 8554
    assert totals["unattributed_refunded_cents"] == 8554
    assert totals["out_of_scope_taken_cents"] == 0
    assert totals["window_taken_cents"] == 226332
    assert totals["window_refunded_cents"] == 33554
    assert totals["window_net_movement_cents"] == 192778
    assert totals["window_rental_count"] == 11
    assert totals["window_deposit_rental_count"] == 11
    assert totals["window_refund_payment_count"] == 5
    assert totals["ordinary_refund_count"] == 1
    assert totals["ordinary_refund_cents"] == 1234
    assert_payment_totals_reconcile(
        totals,
        "",
        "unattributed_",
        "out_of_scope_",
        keys=("taken_cents", "refunded_cents", "net_movement_cents"),
    )
    assert totals["direction_counts"] == {
        "growing": 1,
        "stable": 0,
        "declining": 1,
        "insufficient_data": 2,
    }


def test_filters_limit_single_and_rows(world: Store) -> None:
    power = depot_deposit_trend_report(world, START, END, category_code="POWER")
    depots = by_code(power["depots"], "depot_code")
    assert depots["NORTH"]["taken_cents"] == 105001  # both its lines are POWER
    assert depots["SOUTH"]["deposit_count"] == 0  # TOOL lines out of scope
    assert depots["EAST"]["deposit_count"] == 0
    totals = power["totals"]
    assert totals["taken_cents"] == 105001
    assert totals["refunded_cents"] == 20000
    assert totals["out_of_scope_taken_cents"] == 112777
    assert totals["out_of_scope_refunded_cents"] == 5000
    assert totals["unattributed_taken_cents"] == 8554
    assert totals["window_taken_cents"] == 226332

    only = depot_deposit_trend_report(world, START, END, depot_code="SOUTH")
    assert [e["depot_code"] for e in only["depots"]] == ["SOUTH"]
    assert only["depots"][0]["rank"] == 2  # fleet rank kept
    assert only["totals"]["taken_cents"] == 217778  # totals cover the fleet

    limited = depot_deposit_trend_report(world, START, END, limit=1)
    assert [e["depot_code"] for e in limited["depots"]] == ["NORTH"]
    assert limited["truncated"] is True
    assert limited["totals"]["taken_cents"] == 217778

    single = depot_deposit_trend(world, "SOUTH", START, END)
    assert single["depot"]["depot_code"] == "SOUTH"
    assert single["depot"]["rank"] == 2
    assert single["totals"]["top_depot"] == "NORTH"
    with raises_code(NotFoundError, "depot_not_found"):
        depot_deposit_trend(world, "NOWHERE", START, END)
    with raises_code(NotFoundError, "depot_not_found"):
        depot_deposit_trend_report(world, START, END, depot_code="NOWHERE")
    with raises_code(NotFoundError, "category_not_found"):
        depot_deposit_trend_report(world, START, END, category_code="NOWHERE")

    rows = depot_deposit_trend_rows(depot_deposit_trend_report(world, START, END))
    assert len(rows) == 16
    assert sum(r["taken_cents"] for r in rows) == 217778
    assert sum(r["net_movement_cents"] for r in rows) == 192778
    assert rows[0]["depot_code"] == "NORTH" and rows[0]["rank"] == 1
    with raises_code(ValidationError, "bad_report"):
        depot_deposit_trend_rows({"depots": [{"depot_code": "X"}]})
    with raises_code(ValidationError, "bad_report"):
        depot_deposit_trend_rows({})


def test_partial_months_offsets_and_empty_store(world: Store, tmp_path: Path) -> None:
    partial = depot_deposit_trend_report(world, "2026-01-15T00:00:00Z", "2026-03-15T00:00:00Z")
    assert month_field(partial["months"], "month") == ["2026-01", "2026-02", "2026-03"]
    assert month_field(partial["months"], "complete") == [False, True, False]
    # Checkouts before the 15th fall outside; February and early March remain.
    assert month_field(partial["fleet_months"], "taken_cents") == [0, 50000, 50000]
    assert month_field(partial["fleet_months"], "refunded_cents") == [0, 5000, 0]

    offset = depot_deposit_trend_report(
        world, "2026-01-01T05:30:00+05:30", "2026-05-01T05:30:00+05:30"
    )
    plain = depot_deposit_trend_report(world, START, END)
    assert offset["starts_at"] == plain["starts_at"] == "2026-01-01T00:00:00Z"
    assert offset["totals"] == plain["totals"]

    empty = empty_trend_report(tmp_path, depot_deposit_trend_report, START, END)
    assert empty["depots"] == [] and empty["depot_count"] == 0
    assert empty["totals"]["top_depot"] is None
    assert empty["totals"]["taken_cents"] == 0
    assert month_field(empty["fleet_months"], "taken_cents") == [0, 0, 0, 0]


def test_validation(world: Store) -> None:
    assert_trend_validation(
        depot_deposit_trend_report, world, "2026-01-01T00:00:00Z", "2026-05-01T00:00:00Z"
    )
    for bad in (
        datetime(2026, 1, 1, tzinfo=BrokenTz()),
        datetime(2026, 1, 1, tzinfo=WideTz()),
        datetime(2026, 1, 1, tzinfo=OffsetlessTz()),
    ):
        with raises_code(ValidationError, "bad_time"):
            depot_deposit_trend_report(world, bad, END)
    with raises_code(ValidationError, "blank"):
        depot_deposit_trend_report(world, START, END, depot_code="  ")
