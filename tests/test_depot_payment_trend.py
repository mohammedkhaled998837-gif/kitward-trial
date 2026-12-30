"""Depot payment trend: exact cash months, split, slope and reconciliation."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from conftest import (
    assert_payment_totals_reconcile,
    assert_trend_validation,
    audit_count,
    by_code,
    insert_asset,
    insert_category,
    insert_customer,
    insert_depot,
    month_field,
    raises_code,
    seed_payment_trend_hires,
)
from kitward.depot_payment_trend import (
    depot_payment_trend,
    depot_payment_trend_report,
    depot_payment_trend_rows,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
END = datetime(2026, 5, 1, tzinfo=timezone.utc)


@pytest.fixture()
def world(store: Store) -> Store:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    insert_depot(store, "EAST", active=0)
    west = insert_depot(store, "WEST")
    power = insert_category(store, "POWER")
    tool = insert_category(store, "TOOL")
    customer = insert_customer(store, "CUST-1")
    gen1 = insert_asset(store, "GEN-1", north, power)
    gen2 = insert_asset(store, "GEN-2", north, power)
    saw = insert_asset(store, "SAW-1", south, tool)
    old = insert_asset(store, "OLD-1", north, power, status="retired")
    insert_asset(store, "IDLE-1", south, tool)
    insert_asset(store, "DEAD-1", west, tool, status="retired")

    # The third hire is shared, both lines homed NORTH: the whole
    # 10,001 lands there and counts once, not once per line. The
    # line-less and rental-less settlements sit unattributed.
    seed_payment_trend_hires(
        store,
        customer,
        [gen1],
        [saw],
        [old, gen2],
        first_payments=(10000, 20000, 30000, 40000),
        refund_cents=5000,
        writeoff_cents=7000,
        deposit_cents=50_000,
    )
    return store


def test_exact_months_trend_and_ranking(world: Store) -> None:
    before = audit_count(world)
    report = depot_payment_trend_report(world, START, END)
    assert audit_count(world) == before  # read-only
    assert month_field(report["months"], "month") == ["2026-01", "2026-02", "2026-03", "2026-04"]
    assert all(month_field(report["months"], "complete"))
    assert [e["depot_code"] for e in report["depots"]] == [
        "NORTH",
        "SOUTH",
        "unattributed",
        "EAST",
        "WEST",
    ]
    depots = by_code(report["depots"], "depot_code")

    north = depots["NORTH"]
    assert north["rank"] == 1
    assert north["active"] is True
    assert north["fleet_assets"] == 3
    assert north["rentable_assets"] == 2
    assert month_field(north["months"], "net_cash_cents") == [20001, 15000, 30000, 40000]
    assert month_field(north["months"], "payments_cents") == [20001, 20000, 30000, 40000]
    assert month_field(north["months"], "refunds_cents") == [0, 5000, 0, 0]
    # Write-off and deposit custody sit beside cash, never inside it.
    assert month_field(north["months"], "writeoff_cents") == [0, 0, 7000, 0]
    assert month_field(north["months"], "deposit_cents") == [50000, 0, 0, 0]
    assert month_field(north["months"], "deposit_refund_cents") == [0, 0, 0, 50000]
    assert month_field(north["months"], "settlement_count") == [2, 2, 1, 1]
    assert month_field(north["months"], "rental_count") == [2, 1, 1, 1]
    assert month_field(north["months"], "cumulative_net_cash_cents") == [
        20001,
        35001,
        65001,
        105001,
    ]
    assert north["months"][1]["refund_rate_percent"] == 25.0
    assert north["payments_cents"] == 110001
    assert north["refunds_cents"] == 5000
    assert north["net_cash_cents"] == 105001
    assert north["writeoff_cents"] == 7000
    assert north["deposit_cents"] == 50000
    assert north["deposit_refund_cents"] == 50000
    assert north["settlement_count"] == 6
    assert north["rental_count"] == 2
    assert north["customer_count"] == 1
    assert north["methods"] == {"": 85001, "card": 20000}
    assert north["direction"] == "growing"
    assert north["slope_cents_per_month"] == 7499.7
    assert north["intercept_cents"] == 15000.7
    assert north["mean_monthly_net_cash_cents"] == 26250.25
    assert north["first_half_net_cash_cents"] == 35001
    assert north["second_half_net_cash_cents"] == 70000
    assert north["momentum_cents"] == 34999
    assert north["momentum_percent"] == 99.99
    assert north["peak_month"] == "2026-04"
    assert north["trough_month"] == "2026-02"
    assert north["share_of_scope_net_cash_percent"] == 51.22
    assert north["refund_rate_percent"] == 4.55
    assert north["net_cash_per_rental_cents"] == 52500.5
    assert north["net_cash_per_rentable_asset_cents"] == 52500.5
    assert north["reasons"] == ["writeoffs_present"]

    south = depots["SOUTH"]
    assert south["rank"] == 2
    assert south["fleet_assets"] == 2
    assert south["rentable_assets"] == 2
    assert month_field(south["months"], "net_cash_cents") == [40000, 30000, 20000, 10000]
    assert south["net_cash_cents"] == 100000
    assert south["methods"] == {"": 100000}
    assert south["direction"] == "declining"
    assert south["slope_cents_per_month"] == -10000.0
    assert south["momentum_cents"] == -40000
    assert south["share_of_scope_net_cash_percent"] == 48.78
    assert south["net_cash_per_rentable_asset_cents"] == 50000.0
    assert south["reasons"] == ["declining_cash"]

    stray = depots["unattributed"]
    assert stray["rank"] == 3
    assert month_field(stray["months"], "net_cash_cents") == [0, 7777, 2556, 0]
    assert stray["net_cash_cents"] == 10333
    assert stray["payments_cents"] == 11110
    assert stray["refunds_cents"] == 777
    assert stray["methods"] == {}
    assert stray["direction"] == "declining"
    assert stray["reasons"] == ["declining_cash"]

    east = depots["EAST"]
    assert east["active"] is False
    assert east["fleet_assets"] == 0
    assert east["net_cash_cents"] == 0
    assert east["direction"] == "insufficient_data"
    assert east["peak_month"] is None
    assert east["net_cash_per_rentable_asset_cents"] is None
    assert east["reasons"] == ["no_cash_collected", "inactive_depot", "no_rentable_assets"]
    west = depots["WEST"]
    assert west["fleet_assets"] == 1
    assert west["rentable_assets"] == 0
    assert west["reasons"] == ["no_cash_collected", "no_rentable_assets"]


def test_fleet_months_and_reconciliation(world: Store) -> None:
    report = depot_payment_trend_report(world, START, END)
    fleet = report["fleet_months"]
    assert month_field(fleet, "net_cash_cents") == [60001, 45000, 50000, 50000]
    assert month_field(fleet, "unattributed_net_cash_cents") == [0, 7777, 2556, 0]
    assert month_field(fleet, "rental_count") == [3, 2, 2, 2]
    assert month_field(fleet, "active_depot_count") == [2, 2, 2, 2]
    assert fleet[-1]["cumulative_net_cash_cents"] == 205001
    totals = report["totals"]
    assert totals["depot_count"] == 4
    assert totals["entry_count"] == 5
    assert totals["active_depot_count"] == 2
    assert totals["month_count"] == 4
    assert totals["payments_cents"] == 210001
    assert totals["refunds_cents"] == 5000
    assert totals["net_cash_cents"] == 205001
    assert totals["writeoff_cents"] == 7000
    assert totals["deposit_cents"] == 50000
    assert totals["deposit_refund_cents"] == 50000
    assert totals["settlement_count"] == 10
    assert totals["unattributed_payments_cents"] == 11110
    assert totals["unattributed_refunds_cents"] == 777
    assert totals["unattributed_net_cash_cents"] == 10333
    assert totals["out_of_scope_net_cash_cents"] == 0
    assert totals["window_payments_cents"] == 221111
    assert totals["window_refunds_cents"] == 5777
    assert totals["window_net_cash_cents"] == 215334
    assert totals["window_settlement_count"] == 13
    assert totals["window_rental_count"] == 4
    assert_payment_totals_reconcile(totals, "", "unattributed_", "out_of_scope_")
    assert totals["direction_counts"] == {
        "growing": 1,
        "stable": 0,
        "declining": 2,
        "insufficient_data": 2,
    }


def test_filters_limit_single_and_rows(world: Store) -> None:
    south = depot_payment_trend_report(world, START, END, depot_code="SOUTH")
    assert [e["depot_code"] for e in south["depots"]] == ["SOUTH"]
    assert south["depots"][0]["rank"] == 2  # fleet rank kept
    assert south["totals"]["net_cash_cents"] == 205001  # totals cover all
    stray = depot_payment_trend_report(world, START, END, depot_code="unattributed")
    assert [e["depot_code"] for e in stray["depots"]] == ["unattributed"]
    assert stray["depots"][0]["net_cash_cents"] == 10333

    power = depot_payment_trend_report(world, START, END, category_code="POWER")
    assert power["category_code"] == "POWER"
    assert power["totals"]["net_cash_cents"] == 105001
    assert power["totals"]["out_of_scope_net_cash_cents"] == 100000
    assert (
        power["totals"]["net_cash_cents"]
        + power["totals"]["unattributed_net_cash_cents"]
        + power["totals"]["out_of_scope_net_cash_cents"]
        == power["totals"]["window_net_cash_cents"]
        == 215334
    )
    tool = depot_payment_trend_report(world, START, END, category_code="TOOL")
    assert tool["totals"]["net_cash_cents"] == 100000
    assert tool["totals"]["out_of_scope_net_cash_cents"] == 105001

    limited = depot_payment_trend_report(world, START, END, limit=2)
    assert [e["depot_code"] for e in limited["depots"]] == ["NORTH", "SOUTH"]
    assert limited["truncated"] is True
    assert limited["depot_count"] == 2
    assert limited["totals"]["net_cash_cents"] == 205001

    single = depot_payment_trend(world, "NORTH", START, END)
    assert single["depot"]["depot_code"] == "NORTH"
    assert single["depot"]["rank"] == 1
    assert single["totals"]["net_cash_cents"] == 205001
    with raises_code(NotFoundError, "depot_not_found"):
        depot_payment_trend(world, "NOWHERE", START, END)

    rows = depot_payment_trend_rows(depot_payment_trend_report(world, START, END))
    assert len(rows) == 20
    assert rows[0]["depot_code"] == "NORTH"
    assert rows[0]["month"] == "2026-01"
    assert rows[0]["net_cash_cents"] == 20001
    assert sum(r["net_cash_cents"] for r in rows) == 215334
    with raises_code(ValidationError, "bad_report"):
        depot_payment_trend_rows({"depots": [{"depot_code": "X"}]})
    with raises_code(ValidationError, "bad_report"):
        depot_payment_trend_rows({})


def test_partial_months_offset_and_empty(world: Store, tmp_path: Path) -> None:
    partial = depot_payment_trend_report(world, "2026-01-15T00:00:00Z", "2026-02-15T00:00:00Z")
    assert month_field(partial["months"], "month") == ["2026-01", "2026-02"]
    assert month_field(partial["months"], "complete") == [False, False]
    # January settlements on the 5th fall before the window; February's count.
    assert partial["totals"]["window_payments_cents"] == 57777
    assert partial["totals"]["window_net_cash_cents"] == 52777
    offset = depot_payment_trend_report(
        world, "2026-01-01T02:00:00+02:00", "2026-05-01T02:00:00+02:00"
    )
    assert offset["totals"]["window_net_cash_cents"] == 215334
    fresh = Store.open(tmp_path / "empty.db")
    try:
        empty = depot_payment_trend_report(fresh, START, END)
        with raises_code(NotFoundError, "depot_not_found"):
            depot_payment_trend_report(fresh, START, END, depot_code="unattributed")
    finally:
        fresh.close()
    assert empty["depots"] == []
    assert empty["totals"]["net_cash_cents"] == 0
    assert empty["totals"]["window_net_cash_cents"] == 0
    assert month_field(empty["fleet_months"], "net_cash_cents") == [0, 0, 0, 0]


def test_validation(world: Store) -> None:
    assert_trend_validation(
        depot_payment_trend_report, world, "2026-01-01T00:00:00Z", "2026-05-01T00:00:00Z"
    )
    with raises_code(NotFoundError, "depot_not_found"):
        depot_payment_trend_report(world, START, END, depot_code="NOWHERE")
    with raises_code(NotFoundError, "category_not_found"):
        depot_payment_trend_report(world, START, END, category_code="HEAVY")
