"""Category payment trend: exact cash months, split, slope, reconciliation."""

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
from kitward.category_payment_trend import (
    category_payment_trend,
    category_payment_trend_report,
    category_payment_trend_rows,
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
    insert_category(store, "EMPTY")
    lift = insert_category(store, "LIFT")
    customer = insert_customer(store, "CUST-1")
    gen1 = insert_asset(store, "GEN-1", north, power)
    gen2 = insert_asset(store, "GEN-2", north, power)
    saw = insert_asset(store, "SAW-1", south, tool)
    old = insert_asset(store, "OLD-1", north, power, status="retired")
    insert_asset(store, "IDLE-1", south, tool)
    insert_asset(store, "DEAD-1", south, tool, status="retired")
    insert_asset(store, "FORK-1", south, lift, status="retired")

    # Rental 1 grows on GEN-1 (POWER), rental 2 declines on SAW-1
    # (TOOL), rental 3 is a shared hire with both lines POWER, so the
    # whole 10,001 lands there and the settlement counts once for the
    # category, not once per line; rental 4 has no lines and one
    # payment has no rental, so both sit unattributed.
    seed_payment_trend_hires(
        store,
        customer,
        [gen1],
        [saw],
        [old, gen2],
        first_payments=(10000, 20000, 30000, 40000),
        refund_cents=5000,
        writeoff_cents=7000,
        deposit_cents=50000,
    )
    return store


def test_exact_months_trend_and_ranking(world: Store) -> None:
    before = audit_count(world)
    report = category_payment_trend_report(world, START, END)
    assert audit_count(world) == before  # read-only
    assert month_field(report["months"], "month") == [
        "2026-01",
        "2026-02",
        "2026-03",
        "2026-04",
    ]
    assert all(month_field(report["months"], "complete"))
    assert month_field(report["categories"], "category_code") == [
        "POWER",
        "TOOL",
        "unattributed",
        "EMPTY",
        "LIFT",
    ]
    categories = by_code(report["categories"], "category_code")

    power = categories["POWER"]
    assert power["rank"] == 1
    assert power["fleet_assets"] == 3
    assert power["rentable_assets"] == 2
    assert month_field(power["months"], "net_cash_cents") == [20001, 15000, 30000, 40000]
    assert month_field(power["months"], "payments_cents") == [20001, 20000, 30000, 40000]
    assert month_field(power["months"], "refunds_cents") == [0, 5000, 0, 0]
    # Write-off and deposit custody sit beside cash, never inside it.
    assert month_field(power["months"], "writeoff_cents") == [0, 0, 7000, 0]
    assert month_field(power["months"], "deposit_cents") == [50000, 0, 0, 0]
    assert month_field(power["months"], "deposit_refund_cents") == [0, 0, 0, 50000]
    assert month_field(power["months"], "settlement_count") == [2, 2, 1, 1]
    assert month_field(power["months"], "rental_count") == [2, 1, 1, 1]
    assert month_field(power["months"], "cumulative_net_cash_cents") == [
        20001,
        35001,
        65001,
        105001,
    ]
    assert power["months"][1]["refund_rate_percent"] == 25.0
    assert power["payments_cents"] == 110001
    assert power["refunds_cents"] == 5000
    assert power["net_cash_cents"] == 105001
    assert power["writeoff_cents"] == 7000
    assert power["deposit_cents"] == 50000
    assert power["deposit_refund_cents"] == 50000
    assert power["settlement_count"] == 6
    assert power["rental_count"] == 2
    assert power["customer_count"] == 1
    assert power["methods"] == {"": 85001, "card": 20000}
    assert power["direction"] == "growing"
    assert power["slope_cents_per_month"] == 7499.7
    assert power["intercept_cents"] == 15000.7
    assert power["mean_monthly_net_cash_cents"] == 26250.25
    assert power["first_half_net_cash_cents"] == 35001
    assert power["second_half_net_cash_cents"] == 70000
    assert power["momentum_cents"] == 34999
    assert power["momentum_percent"] == 99.99
    assert power["peak_month"] == "2026-04"
    assert power["trough_month"] == "2026-02"
    assert power["share_of_scope_net_cash_percent"] == 51.22
    assert power["refund_rate_percent"] == 4.55
    assert power["net_cash_per_rental_cents"] == 52500.5
    assert power["net_cash_per_rentable_asset_cents"] == 52500.5
    assert power["reasons"] == ["writeoffs_present"]

    tool = categories["TOOL"]
    assert tool["rank"] == 2
    assert tool["fleet_assets"] == 3
    assert tool["rentable_assets"] == 2
    assert month_field(tool["months"], "net_cash_cents") == [40000, 30000, 20000, 10000]
    assert tool["net_cash_cents"] == 100000
    assert tool["methods"] == {"": 100000}
    assert tool["direction"] == "declining"
    assert tool["slope_cents_per_month"] == -10000.0
    assert tool["momentum_cents"] == -40000
    assert tool["share_of_scope_net_cash_percent"] == 48.78
    assert tool["net_cash_per_rentable_asset_cents"] == 50000.0
    assert tool["reasons"] == ["declining_cash"]

    stray = categories["unattributed"]
    assert stray["rank"] == 3
    assert month_field(stray["months"], "net_cash_cents") == [0, 7777, 2556, 0]
    assert stray["net_cash_cents"] == 10333
    assert stray["payments_cents"] == 11110
    assert stray["refunds_cents"] == 777
    assert stray["methods"] == {}
    assert stray["direction"] == "declining"
    assert stray["reasons"] == ["declining_cash"]

    empty = categories["EMPTY"]
    assert empty["fleet_assets"] == 0
    assert empty["net_cash_cents"] == 0
    assert empty["direction"] == "insufficient_data"
    assert empty["peak_month"] is None
    assert empty["net_cash_per_rentable_asset_cents"] is None
    assert empty["reasons"] == ["no_cash_collected", "empty", "no_rentable_assets"]
    lift = categories["LIFT"]
    assert lift["fleet_assets"] == 1
    assert lift["rentable_assets"] == 0
    assert lift["reasons"] == ["no_cash_collected", "no_rentable_assets"]


def test_fleet_months_and_reconciliation(world: Store) -> None:
    report = category_payment_trend_report(world, START, END)
    fleet = report["fleet_months"]
    assert month_field(fleet, "net_cash_cents") == [60001, 45000, 50000, 50000]
    assert month_field(fleet, "unattributed_net_cash_cents") == [0, 7777, 2556, 0]
    assert month_field(fleet, "rental_count") == [3, 2, 2, 2]
    assert month_field(fleet, "active_category_count") == [2, 2, 2, 2]
    assert fleet[-1]["cumulative_net_cash_cents"] == 205001
    totals = report["totals"]
    assert totals["category_count"] == 4
    assert totals["entry_count"] == 5
    assert totals["active_category_count"] == 2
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
    tool = category_payment_trend_report(world, START, END, category_code="TOOL")
    assert month_field(tool["categories"], "category_code") == ["TOOL"]
    assert tool["categories"][0]["rank"] == 2  # fleet rank kept
    assert tool["totals"]["net_cash_cents"] == 205001  # totals cover all
    stray = category_payment_trend_report(world, START, END, category_code="unattributed")
    assert month_field(stray["categories"], "category_code") == ["unattributed"]
    assert stray["categories"][0]["net_cash_cents"] == 10333

    north = category_payment_trend_report(world, START, END, depot_code="NORTH")
    assert north["depot_code"] == "NORTH"
    assert north["totals"]["net_cash_cents"] == 105001
    assert north["totals"]["out_of_scope_net_cash_cents"] == 100000
    assert (
        north["totals"]["net_cash_cents"]
        + north["totals"]["unattributed_net_cash_cents"]
        + north["totals"]["out_of_scope_net_cash_cents"]
        == north["totals"]["window_net_cash_cents"]
        == 215334
    )
    south = category_payment_trend_report(world, START, END, depot_code="SOUTH")
    assert south["totals"]["net_cash_cents"] == 100000
    assert south["totals"]["out_of_scope_net_cash_cents"] == 105001

    limited = category_payment_trend_report(world, START, END, limit=2)
    assert month_field(limited["categories"], "category_code") == ["POWER", "TOOL"]
    assert limited["truncated"] is True
    assert limited["category_count"] == 2
    assert limited["totals"]["net_cash_cents"] == 205001

    single = category_payment_trend(world, "POWER", START, END)
    assert single["category"]["category_code"] == "POWER"
    assert single["category"]["rank"] == 1
    assert single["totals"]["net_cash_cents"] == 205001
    with raises_code(NotFoundError, "category_not_found"):
        category_payment_trend(world, "HEAVY", START, END)

    rows = category_payment_trend_rows(category_payment_trend_report(world, START, END))
    assert len(rows) == 20
    assert rows[0]["category_code"] == "POWER"
    assert rows[0]["month"] == "2026-01"
    assert rows[0]["net_cash_cents"] == 20001
    assert sum(r["net_cash_cents"] for r in rows) == 215334
    with raises_code(ValidationError, "bad_report"):
        category_payment_trend_rows({"categories": [{"category_code": "X"}]})
    with raises_code(ValidationError, "bad_report"):
        category_payment_trend_rows({})


def test_partial_months_offset_and_empty(world: Store, tmp_path: Path) -> None:
    partial = category_payment_trend_report(world, "2026-01-15T00:00:00Z", "2026-02-15T00:00:00Z")
    assert month_field(partial["months"], "month") == ["2026-01", "2026-02"]
    assert month_field(partial["months"], "complete") == [False, False]
    # January settlements on the 5th fall before the window; February's count.
    assert partial["totals"]["window_payments_cents"] == 57777
    assert partial["totals"]["window_net_cash_cents"] == 52777
    offset = category_payment_trend_report(
        world, "2026-01-01T02:00:00+02:00", "2026-05-01T02:00:00+02:00"
    )
    assert offset["totals"]["window_net_cash_cents"] == 215334
    fresh = Store.open(tmp_path / "empty.db")
    try:
        empty = category_payment_trend_report(fresh, START, END)
        with raises_code(NotFoundError, "category_not_found"):
            category_payment_trend_report(fresh, START, END, category_code="unattributed")
    finally:
        fresh.close()
    assert empty["categories"] == []
    assert empty["totals"]["net_cash_cents"] == 0
    assert empty["totals"]["window_net_cash_cents"] == 0
    assert month_field(empty["fleet_months"], "net_cash_cents") == [0, 0, 0, 0]


def test_validation(world: Store) -> None:
    assert_trend_validation(
        category_payment_trend_report, world, "2026-01-01T00:00:00Z", "2026-05-01T00:00:00Z"
    )
    with raises_code(NotFoundError, "category_not_found"):
        category_payment_trend_report(world, START, END, category_code="HEAVY")
    with raises_code(NotFoundError, "depot_not_found"):
        category_payment_trend_report(world, START, END, depot_code="NOWHERE")
