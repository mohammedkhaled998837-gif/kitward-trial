"""Category deposit trend: exact custody movement, slope, reconciliation."""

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
from kitward.category_deposit_trend import (
    category_deposit_trend,
    category_deposit_trend_report,
    category_deposit_trend_rows,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
END = datetime(2026, 5, 1, tzinfo=timezone.utc)
RECONCILE_KEYS = ("taken_cents", "refunded_cents", "net_movement_cents")


@pytest.fixture()
def world(store: Store) -> Store:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    east = insert_depot(store, "EAST", active=0)
    power, tool = insert_category(store, "POWER"), insert_category(store, "TOOL")
    insert_category(store, "EMPTYCAT")
    alpha = insert_customer(store, "ALPHA")
    beta = insert_customer(store, "BETA")
    gamma = insert_customer(store, "GAMMA")
    gen = insert_asset(store, "GEN-1", north, power)
    gen2 = insert_asset(store, "GEN-2", north, power)
    saw = insert_asset(store, "SAW-1", south, tool)
    old = insert_asset(store, "OLD-1", east, tool, status="retired")

    # POWER takes a growing deposit stream; refunds trail behind it,
    # one marker spelled with different case (matched as the ledger does).
    seed_monthly_deposit_hires(store, alpha, [gen], 1, (10000, 20000, 30000, 40000), (50000,) * 4)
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

    # TOOL takes a shrinking stream with one late refund.
    seed_monthly_deposit_hires(store, beta, [saw], 5, (40000, 30000, 20000, 10000), (50000,) * 4)
    insert_payment(store, beta, 5, "refund", 5000, "2026-04-20T09:00:00Z", "deposit refund")

    # Mixed-category hire: odd cents split across lines, the remainder
    # to the first line (NORTH/POWER before SOUTH/TOOL).
    insert_returned_rental(
        store,
        9,
        gamma,
        [gen2, saw],
        checked_out_at="2026-04-02T09:00:00Z",
        due_at="2026-04-09T09:00:00Z",
        deposit_held_cents=10001,
    )
    # A retired asset still takes a deposit; line-less custody is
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
    report = category_deposit_trend_report(world, START, END)
    assert audit_count(world) == before  # read-only
    assert month_field(report["months"], "month") == ["2026-01", "2026-02", "2026-03", "2026-04"]
    assert all(m["complete"] for m in report["months"])
    assert [e["category_code"] for e in report["categories"]] == ["TOOL", "POWER", "EMPTYCAT"]
    categories = by_code(report["categories"], "category_code")

    tool = categories["TOOL"]
    assert tool["rank"] == 1
    assert tool["registered_asset_count"] == 2
    assert tool["registered_depot_count"] == 2
    assert tool["deposit_asset_count"] == 2
    assert tool["rental_count"] == 6
    assert tool["retired_asset_deposit"] is True
    assert month_field(tool["months"], "taken_cents") == [47777, 30000, 20000, 15000]
    assert month_field(tool["months"], "refunded_cents") == [0, 0, 0, 5000]
    assert month_field(tool["months"], "net_movement_cents") == [47777, 30000, 20000, 10000]
    assert month_field(tool["months"], "deposit_count") == [2, 1, 1, 2]
    assert month_field(tool["months"], "refund_count") == [0, 0, 0, 1]
    assert month_field(tool["months"], "cumulative_net_movement_cents") == [
        47777,
        77777,
        97777,
        107777,
    ]
    assert tool["taken_cents"] == 112777
    assert tool["refunded_cents"] == 5000
    assert tool["net_movement_cents"] == 107777
    assert tool["direction"] == "declining"
    assert tool["slope_cents_per_month"] == -12333.1
    assert tool["share_of_scope_taken_percent"] == 51.79
    assert tool["refund_rate_percent"] == 4.43
    assert tool["reasons"] == ["custody_shrinking", "retired_asset_deposits"]

    power = categories["POWER"]
    assert power["rank"] == 2
    assert power["registered_asset_count"] == 2
    assert power["registered_depot_count"] == 1
    assert power["deposit_asset_count"] == 2
    assert power["rental_count"] == 5
    assert month_field(power["months"], "taken_cents") == [10000, 20000, 30000, 45001]
    assert month_field(power["months"], "refunded_cents") == [0, 5000, 5000, 10000]
    assert month_field(power["months"], "net_movement_cents") == [10000, 15000, 25000, 35001]
    assert month_field(power["months"], "deposit_count") == [1, 1, 1, 2]
    assert month_field(power["months"], "refund_rate_percent") == [0.0, 25.0, 16.67, 22.22]
    assert power["taken_cents"] == 105001
    assert power["refunded_cents"] == 20000
    assert power["net_movement_cents"] == 85001
    assert power["direction"] == "growing"
    assert power["slope_cents_per_month"] == 8500.3
    assert power["share_of_scope_taken_percent"] == 48.21
    assert power["refund_rate_percent"] == 19.05
    assert power["reasons"] == ["custody_growing"]

    empty = categories["EMPTYCAT"]
    assert empty["deposit_count"] == 0
    assert empty["reasons"] == ["no_deposits", "empty_category"]
    assert empty["share_of_scope_taken_percent"] == 0.0
    assert empty["refund_rate_percent"] is None

    fleet = report["fleet_months"]
    assert month_field(fleet, "taken_cents") == [57777, 50000, 50000, 60001]
    assert month_field(fleet, "refunded_cents") == [0, 5000, 5000, 15000]
    assert month_field(fleet, "net_movement_cents") == [57777, 45000, 45000, 45001]
    assert month_field(fleet, "unattributed_taken_cents") == [8554, 0, 0, 0]
    assert month_field(fleet, "unattributed_refunded_cents") == [0, 8554, 0, 0]
    assert month_field(fleet, "active_category_count") == [2, 2, 2, 2]
    totals = report["totals"]
    assert totals["category_count"] == 3 and totals["active_category_count"] == 2
    assert totals["top_category"] == "TOOL"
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
        totals, "", "unattributed_", "out_of_scope_", keys=RECONCILE_KEYS
    )
    assert totals["direction_counts"] == {
        "growing": 1,
        "stable": 0,
        "declining": 1,
        "insufficient_data": 1,
    }


def test_filters_limit_single_and_rows(world: Store) -> None:
    north = category_deposit_trend_report(world, START, END, depot_code="NORTH")
    categories = by_code(north["categories"], "category_code")
    assert categories["POWER"]["taken_cents"] == 105001  # its lines are homed NORTH
    assert categories["TOOL"]["deposit_count"] == 0  # SOUTH/EAST lines out of scope
    totals = north["totals"]
    assert totals["taken_cents"] == 105001
    assert totals["refunded_cents"] == 20000
    assert totals["out_of_scope_taken_cents"] == 112777
    assert totals["out_of_scope_refunded_cents"] == 5000
    assert totals["unattributed_taken_cents"] == 8554
    assert totals["window_taken_cents"] == 226332
    assert_payment_totals_reconcile(
        totals, "", "unattributed_", "out_of_scope_", keys=RECONCILE_KEYS
    )

    only = category_deposit_trend_report(world, START, END, category_code="POWER")
    assert [e["category_code"] for e in only["categories"]] == ["POWER"]
    assert only["categories"][0]["rank"] == 2  # fleet rank kept
    assert only["totals"]["taken_cents"] == 217778  # totals cover the fleet

    limited = category_deposit_trend_report(world, START, END, limit=1)
    assert [e["category_code"] for e in limited["categories"]] == ["TOOL"]
    assert limited["truncated"] is True
    assert limited["totals"]["taken_cents"] == 217778

    single = category_deposit_trend(world, "POWER", START, END)
    assert single["category"]["category_code"] == "POWER"
    assert single["category"]["rank"] == 2
    assert single["totals"]["top_category"] == "TOOL"
    with raises_code(NotFoundError, "category_not_found"):
        category_deposit_trend(world, "NOWHERE", START, END)
    with raises_code(NotFoundError, "category_not_found"):
        category_deposit_trend_report(world, START, END, category_code="NOWHERE")
    with raises_code(NotFoundError, "depot_not_found"):
        category_deposit_trend_report(world, START, END, depot_code="NOWHERE")

    rows = category_deposit_trend_rows(category_deposit_trend_report(world, START, END))
    assert len(rows) == 12
    assert sum(r["taken_cents"] for r in rows) == 217778
    assert sum(r["net_movement_cents"] for r in rows) == 192778
    assert rows[0]["category_code"] == "TOOL" and rows[0]["rank"] == 1
    with raises_code(ValidationError, "bad_report"):
        category_deposit_trend_rows({"categories": [{"category_code": "X"}]})
    with raises_code(ValidationError, "bad_report"):
        category_deposit_trend_rows({})


def test_partial_months_offsets_and_empty_store(world: Store, tmp_path: Path) -> None:
    partial = category_deposit_trend_report(world, "2026-01-15T00:00:00Z", "2026-03-15T00:00:00Z")
    assert month_field(partial["months"], "month") == ["2026-01", "2026-02", "2026-03"]
    assert month_field(partial["months"], "complete") == [False, True, False]
    # Checkouts before the 15th fall outside; February and early March remain.
    assert month_field(partial["fleet_months"], "taken_cents") == [0, 50000, 50000]
    assert month_field(partial["fleet_months"], "refunded_cents") == [0, 5000, 0]

    offset = category_deposit_trend_report(
        world, "2026-01-01T05:30:00+05:30", "2026-05-01T05:30:00+05:30"
    )
    plain = category_deposit_trend_report(world, START, END)
    assert offset["starts_at"] == plain["starts_at"] == "2026-01-01T00:00:00Z"
    assert offset["totals"] == plain["totals"]

    empty = empty_trend_report(tmp_path, category_deposit_trend_report, START, END)
    assert empty["categories"] == [] and empty["category_count"] == 0
    assert empty["totals"]["top_category"] is None
    assert empty["totals"]["taken_cents"] == 0
    assert month_field(empty["fleet_months"], "taken_cents") == [0, 0, 0, 0]


def test_validation(world: Store) -> None:
    assert_trend_validation(
        category_deposit_trend_report, world, "2026-01-01T00:00:00Z", "2026-05-01T00:00:00Z"
    )
    for bad in (
        datetime(2026, 1, 1, tzinfo=BrokenTz()),
        datetime(2026, 1, 1, tzinfo=WideTz()),
        datetime(2026, 1, 1, tzinfo=OffsetlessTz()),
    ):
        with raises_code(ValidationError, "bad_time"):
            category_deposit_trend_report(world, bad, END)
    with raises_code(ValidationError, "blank"):
        category_deposit_trend_report(world, START, END, category_code="  ")
