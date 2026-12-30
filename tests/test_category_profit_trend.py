"""Category profit trend: exact monthly profit, trend and ranking."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from conftest import (
    audit_count,
    insert_asset,
    insert_category,
    insert_charge,
    insert_customer,
    insert_depot,
    insert_maintenance_order,
    insert_payment,
    insert_returned_rental,
    raises_code,
)
from kitward import category_profit_trend
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
END = datetime(2026, 4, 1, tzinfo=timezone.utc)


@pytest.fixture()
def world(store: Store) -> Store:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    tool = insert_category(store, "TOOL")
    insert_category(store, "EMPTY")
    customer = insert_customer(store, "CUST-1")
    # Replacement values are exact multiples of a 10-year daily charge:
    # GEN-1 1,000/day and DRILL-1 200/day, in service from 2026-01-01.
    gen = insert_asset(store, "GEN-1", north, power, replacement_cents=3650000)
    drill = insert_asset(store, "DRILL-1", south, tool, replacement_cents=730000)

    # January cross-category hire: 30,001 splits with the remainder
    # cent to the first line by depot then asset code (GEN-1, NORTH).
    insert_returned_rental(
        store,
        1,
        customer,
        [gen, drill],
        checked_out_at="2026-01-05T09:00:00Z",
        due_at="2026-01-09T09:00:00Z",
        deposit_held_cents=50000,
    )
    insert_charge(store, 1, "rental", 30001, "2026-01-05T09:00:00Z")
    # February generator hire; March drill hire.
    insert_returned_rental(
        store,
        2,
        customer,
        [gen],
        checked_out_at="2026-02-03T09:00:00Z",
        due_at="2026-02-05T09:00:00Z",
        deposit_held_cents=50000,
    )
    insert_charge(store, 2, "rental", 20000, "2026-02-03T09:00:00Z")
    insert_returned_rental(
        store,
        3,
        customer,
        [drill],
        checked_out_at="2026-03-04T09:00:00Z",
        due_at="2026-03-08T09:00:00Z",
        deposit_held_cents=50000,
    )
    insert_charge(store, 3, "rental", 31000, "2026-03-04T09:00:00Z")
    insert_charge(store, 3, "rental", 888888, "2026-04-01T00:00:00Z")  # excluded
    # March no-line rental revenue and a write-off: unattributed.
    insert_returned_rental(
        store,
        4,
        customer,
        [],
        checked_out_at="2026-03-10T09:00:00Z",
        due_at="2026-03-11T09:00:00Z",
        deposit_held_cents=0,
    )
    insert_charge(store, 4, "other", 777, "2026-03-10T09:00:00Z")
    insert_payment(store, customer, 1, "writeoff", 2000, "2026-03-20T09:00:00Z")
    insert_payment(store, customer, 1, "deposit", 50000, "2026-01-05T09:00:00Z")

    insert_maintenance_order(
        store, gen, "2026-01-12T09:00:00Z", "done", 7000, ends_at="2026-01-13T09:00:00Z"
    )
    insert_maintenance_order(
        store, drill, "2026-02-12T09:00:00Z", "done", 3000, ends_at="2026-02-13T09:00:00Z"
    )
    insert_maintenance_order(
        store, gen, "2026-02-12T09:00:00Z", "scheduled", 999, ends_at="2026-02-13T09:00:00Z"
    )
    return store


def _by_code(report: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {row["category_code"]: row for row in report["categories"]}


def test_exact_monthly_profit_and_trend(world: Store) -> None:
    report = category_profit_trend.category_profit_trend_report(world, START, END)
    assert report["starts_at"] == "2026-01-01T00:00:00Z"
    assert report["ends_at"] == "2026-04-01T00:00:00Z"
    assert report["life_years"] == 10
    assert [month["month"] for month in report["months"]] == ["2026-01", "2026-02", "2026-03"]
    assert all(month["complete"] for month in report["months"])
    assert [(row["rank"], row["category_code"]) for row in report["categories"]] == [
        (1, "TOOL"),
        (2, "EMPTY"),
        (3, "unattributed"),
        (4, "POWER"),
    ]
    rows = _by_code(report)

    power = rows["POWER"]
    assert [month["net_revenue_cents"] for month in power["months"]] == [15001, 20000, 0]
    assert [month["maintenance_cents"] for month in power["months"]] == [7000, 0, 0]
    assert [month["depreciation_cents"] for month in power["months"]] == [31000, 28000, 31000]
    assert [month["profit_cents"] for month in power["months"]] == [-22999, -8000, -31000]
    assert [month["cumulative_profit_cents"] for month in power["months"]] == [
        -22999,
        -30999,
        -61999,
    ]
    assert [month["change_cents"] for month in power["months"]] == [None, 14999, -23000]
    assert power["net_revenue_cents"] == 35001
    assert power["maintenance_cents"] == 7000
    assert power["depreciation_cents"] == 90000
    assert power["profit_cents"] == -61999
    assert power["margin_percent"] == -177.13
    assert power["band"] == "loss_making"
    assert power["mean_monthly_profit_cents"] == -20666.33
    assert power["slope_cents_per_month"] == -4000.5
    assert power["intercept_cents"] == -16665.83
    assert power["direction"] == "declining"
    assert power["first_half_profit_cents"] == -22999
    assert power["second_half_profit_cents"] == -39000
    assert power["momentum_cents"] == -16001
    assert power["momentum_percent"] == -69.57
    assert power["peak_month"] == "2026-02"
    assert power["peak_profit_cents"] == -8000
    assert power["trough_month"] == "2026-03"
    assert power["trough_profit_cents"] == -31000
    assert power["profitable_month_count"] == 0
    assert power["loss_month_count"] == 3
    assert power["net_share_percent"] == 42.8
    assert power["profit_share_percent"] is None  # fleet profit is negative
    assert power["reasons"] == ["declining", "loss_making", "depreciation_heavy"]

    tool = rows["TOOL"]
    assert [month["net_revenue_cents"] for month in tool["months"]] == [15000, 0, 31000]
    assert [month["maintenance_cents"] for month in tool["months"]] == [0, 3000, 0]
    assert [month["depreciation_cents"] for month in tool["months"]] == [6200, 5600, 6200]
    assert [month["profit_cents"] for month in tool["months"]] == [8800, -8600, 24800]
    assert tool["net_revenue_cents"] == 46000
    assert tool["profit_cents"] == 25000
    assert tool["margin_percent"] == 54.35
    assert tool["band"] == "strong"
    assert tool["mean_monthly_profit_cents"] == 8333.33
    assert tool["slope_cents_per_month"] == 8000.0
    assert tool["intercept_cents"] == 333.33
    assert tool["direction"] == "improving"
    assert tool["momentum_cents"] == 7400
    assert tool["momentum_percent"] == 84.09
    assert tool["net_share_percent"] == 56.25
    assert tool["reasons"] == ["volatile"]

    empty = rows["EMPTY"]
    assert [month["profit_cents"] for month in empty["months"]] == [0, 0, 0]
    assert empty["direction"] == "insufficient_data"
    assert empty["margin_percent"] is None
    assert empty["band"] == "no_revenue"
    assert empty["reasons"] == ["no_revenue", "empty_category"]

    unattributed = rows["unattributed"]
    assert [month["net_revenue_cents"] for month in unattributed["months"]] == [0, 0, 777]
    assert [month["writeoff_cents"] for month in unattributed["months"]] == [0, 0, 2000]
    assert [month["profit_cents"] for month in unattributed["months"]] == [0, 0, -1223]
    assert unattributed["direction"] == "insufficient_data"
    assert unattributed["reasons"] == ["loss_making", "writeoffs_unattributed"]


def test_fleet_months_and_totals_reconcile(world: Store) -> None:
    report = category_profit_trend.category_profit_trend_report(world, START, END)
    fleet = report["fleet_months"]
    assert [month["net_revenue_cents"] for month in fleet] == [30001, 20000, 31777]
    assert [month["maintenance_cents"] for month in fleet] == [7000, 3000, 0]
    assert [month["depreciation_cents"] for month in fleet] == [37200, 33600, 37200]
    assert [month["profit_cents"] for month in fleet] == [-14199, -16600, -7423]
    assert [month["cumulative_profit_cents"] for month in fleet] == [-14199, -30799, -38222]
    assert [month["active_category_count"] for month in fleet] == [2, 2, 2]

    totals = report["totals"]
    assert totals["category_count"] == 3
    assert totals["entry_count"] == 4
    assert totals["month_count"] == 3
    assert totals["net_revenue_cents"] == 81778
    assert totals["maintenance_cents"] == 10000
    assert totals["depreciation_cents"] == 108000
    assert totals["writeoff_cents"] == 2000
    assert totals["direct_cost_cents"] == 120000
    assert totals["profit_cents"] == -38222
    assert totals["margin_percent"] == -46.74
    assert totals["band"] == "loss_making"
    assert totals["capital_cents"] == 4380000
    assert totals["profitable_category_count"] == 1
    assert totals["loss_making_category_count"] == 1
    assert totals["unattributed_profit_cents"] == -1223
    assert totals["direction_counts"] == {
        "improving": 1,
        "stable": 0,
        "declining": 1,
        "insufficient_data": 2,
    }
    assert totals["top_category"] == "TOOL"
    for key in ("net_revenue_cents", "maintenance_cents", "depreciation_cents", "profit_cents"):
        assert sum(row[key] for row in report["categories"]) == totals[key]
        assert sum(month[key] for month in fleet) == totals[key]


def test_partial_months_are_not_scaled(store: Store) -> None:
    depot = insert_depot(store, "NORTH")
    category = insert_category(store, "POWER")
    insert_asset(store, "GEN-1", depot, category, replacement_cents=3650000)
    report = category_profit_trend.category_profit_trend_report(
        store,
        datetime(2026, 1, 15, tzinfo=timezone.utc),
        datetime(2026, 2, 15, tzinfo=timezone.utc),
    )
    assert [month["complete"] for month in report["months"]] == [False, False]
    power = report["categories"][0]
    # 17 January days then 14 February days at 1,000/day, no revenue.
    assert [month["depreciation_cents"] for month in power["months"]] == [17000, 14000]
    assert [month["profit_cents"] for month in power["months"]] == [-17000, -14000]
    assert power["profit_cents"] == -31000


def test_single_filter_limit_and_rows(world: Store) -> None:
    single = category_profit_trend.category_profit_trend(world, "POWER", START, END)
    assert single["category"]["rank"] == 4
    assert single["category"]["profit_cents"] == -61999
    assert single["totals"]["profit_cents"] == -38222
    with raises_code(NotFoundError, "category_not_found"):
        category_profit_trend.category_profit_trend(world, "NOPE-1", START, END)

    filtered = category_profit_trend.category_profit_trend_report(
        world, START, END, category_code="TOOL"
    )
    assert [row["category_code"] for row in filtered["categories"]] == ["TOOL"]
    assert filtered["categories"][0]["rank"] == 1
    assert filtered["totals"]["profit_cents"] == -38222

    limited = category_profit_trend.category_profit_trend_report(world, START, END, limit=2)
    assert [row["category_code"] for row in limited["categories"]] == ["TOOL", "EMPTY"]
    assert limited["truncated"] is True
    assert limited["totals"]["profit_cents"] == -38222

    report = category_profit_trend.category_profit_trend_report(world, START, END)
    rows = category_profit_trend.category_profit_trend_rows(report)
    assert len(rows) == 12
    assert rows[0]["category_code"] == "TOOL"
    assert rows[0]["month"] == "2026-01"
    assert rows[0]["profit_cents"] == 8800
    with raises_code(ValidationError, "bad_report"):
        category_profit_trend.category_profit_trend_rows({"categories": "nope"})
    with raises_code(ValidationError, "bad_report"):
        category_profit_trend.category_profit_trend_rows({})


def test_offset_text_and_read_only(world: Store) -> None:
    before = audit_count(world)
    report = category_profit_trend.category_profit_trend_report(
        world, "2026-01-01T02:00:00+02:00", "2026-04-01T02:00:00+02:00"
    )
    assert report["totals"]["profit_cents"] == -38222
    assert audit_count(world) == before


def test_empty_store(store: Store) -> None:
    report = category_profit_trend.category_profit_trend_report(store, START, END)
    assert report["categories"] == []
    assert [month["profit_cents"] for month in report["fleet_months"]] == [0, 0, 0]
    assert report["totals"]["profit_cents"] == 0
    assert report["totals"]["margin_percent"] is None
    assert report["totals"]["top_category"] is None


def test_validation(world: Store) -> None:
    report = category_profit_trend.category_profit_trend_report
    with raises_code(ValidationError, "bad_window"):
        report(world, END, START)
    with raises_code(ValidationError, "bad_window"):
        report(world, START, START)
    with raises_code(ValidationError, "bad_window"):
        report(world, START, START + timedelta(days=3661))
    with raises_code(ValidationError, "bad_time"):
        report(world, "2026-01-01T00:00:00.500Z", END)
    with raises_code(ValidationError, "bad_time"):
        report(world, datetime(2026, 1, 1), END)
    with raises_code(ValidationError, "bad_int"):
        report(world, START, END, limit=0)
    with raises_code(ValidationError, "bad_int"):
        report(world, START, END, limit=True)
    with raises_code(ValidationError, "bad_int"):
        report(world, START, END, limit=10**5000)
    with raises_code(ValidationError, "bad_int"):
        report(world, START, END, life_years=0)
    with raises_code(ValidationError, "bad_int"):
        report(world, START, END, life_years=51)
    with raises_code(ValidationError, "bad_code"):
        category_profit_trend.category_profit_trend(world, "not a code", START, END)
