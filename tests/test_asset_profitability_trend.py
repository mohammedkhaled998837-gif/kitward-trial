"""Asset profitability trend: exact months, split, slope and direction."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone, tzinfo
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
    insert_returned_rental,
    raises_code,
)
from kitward.asset_profitability_trend import (
    asset_profitability_trend,
    asset_profitability_trend_report,
    asset_profitability_trend_rows,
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
        deposit_held_cents=0,
    )
    for month, amount in ((1, 10000), (2, 20000), (3, 30000), (4, 40000)):
        insert_charge(store, 1, "rental", amount, f"2026-{month:02d}-05T09:00:00Z")
    insert_charge(store, 1, "damage", 5000, "2026-02-06T09:00:00Z")
    insert_charge(store, 1, "damage", -5000, "2026-02-07T09:00:00Z")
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
    for month, amount in ((1, 40000), (2, 30000), (3, 20000), (4, 10000)):
        insert_charge(store, 2, "rental", amount, f"2026-{month:02d}-05T09:00:00Z")

    # Shared hire: GEN-2 takes the odd cent (NORTH, earlier asset code).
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
    insert_charge(store, 4, "rental", -777, "2026-03-05T09:00:00Z")

    insert_maintenance_order(
        store, gen1, "2026-02-10T09:00:00Z", "done", 5000, ends_at="2026-02-11T09:00:00Z"
    )
    insert_maintenance_order(
        store,
        gen1,
        "2026-03-10T09:00:00Z",
        "scheduled",
        9999,
        ends_at="2026-03-11T09:00:00Z",
    )
    insert_maintenance_order(
        store, saw, "2026-01-10T09:00:00Z", "done", 10000, ends_at="2026-01-11T09:00:00Z"
    )
    insert_maintenance_order(
        store, old, "2026-01-12T09:00:00Z", "done", 7000, ends_at="2026-01-13T09:00:00Z"
    )
    insert_maintenance_order(
        store, gen1, "2025-12-10T09:00:00Z", "done", 4444, ends_at="2025-12-11T09:00:00Z"
    )
    return store


def _by_code(report: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {row["asset_code"]: row for row in report["assets"]}


def test_monthly_profit_slope_and_direction_exact(world: Store) -> None:
    before = audit_count(world)
    report = asset_profitability_trend_report(world, START, END)
    assert audit_count(world) == before  # read-only
    assert [segment["month"] for segment in report["months"]] == [
        "2026-01",
        "2026-02",
        "2026-03",
        "2026-04",
    ]
    assert all(segment["complete"] for segment in report["months"])
    assert [(row["rank"], row["asset_code"]) for row in report["assets"]] == [
        (1, "GEN-1"),
        (2, "SAW-1"),
        (3, "GEN-2"),
        (4, "IDLE-1"),
        (5, "OLD-1"),
    ]
    rows = _by_code(report)

    gen1 = rows["GEN-1"]
    assert [month["net_revenue_cents"] for month in gen1["months"]] == [
        10000,
        20000,
        30000,
        40000,
    ]
    assert [month["maintenance_cents"] for month in gen1["months"]] == [0, 5000, 0, 0]
    assert [month["profit_cents"] for month in gen1["months"]] == [
        10000,
        15000,
        30000,
        40000,
    ]
    assert [month["cumulative_profit_cents"] for month in gen1["months"]] == [
        10000,
        25000,
        55000,
        95000,
    ]
    assert [month["change_cents"] for month in gen1["months"]] == [None, 5000, 15000, 10000]
    assert [month["change_percent"] for month in gen1["months"]] == [None, 50.0, 100.0, 33.33]
    assert [month["share_of_fleet_profit_percent"] for month in gen1["months"]] == [
        23.26,
        28.42,
        60.95,
        80.0,
    ]
    february = gen1["months"][1]
    assert february["gross_revenue_cents"] == 25000
    assert february["credits_cents"] == 5000
    assert february["margin_percent"] == 75.0
    assert gen1["profit_cents"] == 95000
    assert gen1["rental_cents"] == 100000
    assert gen1["damage_cents"] == 0
    assert gen1["direction"] == "improving"
    assert gen1["slope_cents_per_month"] == 10500.0
    assert gen1["momentum_cents"] == 45000
    assert gen1["momentum_percent"] == 180.0
    assert gen1["peak_month"] == "2026-04"
    assert gen1["trough_month"] == "2026-01"
    assert gen1["growth_streak_months"] == 3
    assert gen1["return_on_replacement_percent"] == 9.5
    assert gen1["profit_share_percent"] == 48.72

    saw = rows["SAW-1"]
    assert [month["profit_cents"] for month in saw["months"]] == [30000, 30000, 20000, 10000]
    assert saw["profit_cents"] == 90000
    assert saw["direction"] == "declining"
    assert saw["slope_cents_per_month"] == -7000.0
    assert saw["momentum_cents"] == -30000
    assert saw["momentum_percent"] == -50.0
    assert saw["decline_streak_months"] == 2

    # One active month is insufficient however steep the line, and a
    # retired asset's historical loss still ranks.
    gen2 = rows["GEN-2"]
    assert gen2["months"][0]["net_revenue_cents"] == 5001
    assert gen2["direction"] == "insufficient_data"
    assert gen2["slope_cents_per_month"] == -1500.3
    assert gen2["active_month_count"] == 1
    old = rows["OLD-1"]
    assert old["status"] == "retired"
    assert old["months"][0]["net_revenue_cents"] == 5000
    assert old["profit_cents"] == -2000
    idle = rows["IDLE-1"]
    assert idle["profit_cents"] == 0
    assert idle["direction"] == "insufficient_data"
    assert idle["peak_month"] is None
    assert idle["return_on_replacement_percent"] is None


def test_fleet_reconciles_with_unattributed(world: Store) -> None:
    report = asset_profitability_trend_report(world, START, END)
    fleet = report["fleet_months"]
    assert [month["net_revenue_cents"] for month in fleet] == [60001, 57777, 49223, 50000]
    assert [month["maintenance_cents"] for month in fleet] == [17000, 5000, 0, 0]
    assert [month["profit_cents"] for month in fleet] == [43001, 52777, 49223, 50000]
    assert [month["cumulative_profit_cents"] for month in fleet] == [
        43001,
        95778,
        145001,
        195001,
    ]
    assert [month["unattributed_net_revenue_cents"] for month in fleet] == [0, 7777, -777, 0]
    assert [month["active_asset_count"] for month in fleet] == [4, 2, 2, 2]
    assert [month["rental_count"] for month in fleet] == [3, 3, 3, 2]

    totals = report["totals"]
    assert totals["asset_count"] == 5
    assert totals["active_asset_count"] == 4
    assert totals["gross_revenue_cents"] == 222778
    assert totals["credits_cents"] == 5777
    assert totals["net_revenue_cents"] == 217001
    assert totals["maintenance_cents"] == 22000
    assert totals["profit_cents"] == 195001
    assert totals["unattributed_net_revenue_cents"] == 7000
    assert totals["charge_count"] == 13
    assert totals["rental_count"] == 4
    assert totals["maintenance_order_count"] == 3
    assert totals["direction_counts"] == {
        "improving": 1,
        "stable": 0,
        "declining": 1,
        "insufficient_data": 3,
    }
    # Asset profit plus unattributed net is fleet profit, to the cent.
    assert (
        sum(row["profit_cents"] for row in report["assets"])
        + totals["unattributed_net_revenue_cents"]
        == totals["profit_cents"]
    )


def test_limit_single_and_rows(world: Store) -> None:
    limited = asset_profitability_trend_report(world, START, END, limit=2)
    assert [row["asset_code"] for row in limited["assets"]] == ["GEN-1", "SAW-1"]
    assert limited["truncated"] is True
    assert limited["totals"]["profit_cents"] == 195001  # totals cover everyone

    single = asset_profitability_trend(world, "SAW-1", START, END)
    assert single["asset"]["asset_code"] == "SAW-1"
    assert single["asset"]["rank"] == 2
    assert single["totals"]["profit_cents"] == 195001
    with raises_code(NotFoundError, "asset_not_found"):
        asset_profitability_trend(world, "NOPE-1", START, END)

    rows = asset_profitability_trend_rows(limited)
    assert len(rows) == 8
    assert rows[0]["asset_code"] == "GEN-1"
    assert rows[0]["month"] == "2026-01"
    assert rows[0]["profit_cents"] == 10000
    assert sum(row["profit_cents"] for row in rows) == 185000
    with raises_code(ValidationError, "bad_report"):
        asset_profitability_trend_rows({"assets": [{"asset_code": "X"}]})
    with raises_code(ValidationError, "bad_report"):
        asset_profitability_trend_rows({})


def test_partial_months_and_offset_equivalence(world: Store) -> None:
    partial = asset_profitability_trend_report(
        world, datetime(2026, 1, 15, tzinfo=timezone.utc), datetime(2026, 4, 1, tzinfo=timezone.utc)
    )
    assert [segment["complete"] for segment in partial["months"]] == [False, True, True]
    # January charges and maintenance fall before the window start.
    assert partial["fleet_months"][0]["profit_cents"] == 0
    assert partial["totals"]["profit_cents"] == 52777 + 49223

    offset = timezone(timedelta(hours=2))
    shifted = asset_profitability_trend_report(
        world, START.astimezone(offset), END.astimezone(offset)
    )
    assert shifted["totals"] == asset_profitability_trend_report(world, START, END)["totals"]
    assert shifted["starts_at"] == "2026-01-01T00:00:00Z"


def test_empty_store(store: Store) -> None:
    report = asset_profitability_trend_report(store, START, END)
    assert report["assets"] == []
    assert report["totals"]["profit_cents"] == 0
    assert report["totals"]["direction_counts"]["insufficient_data"] == 0
    assert [month["profit_cents"] for month in report["fleet_months"]] == [0, 0, 0, 0]
    assert asset_profitability_trend_rows(report) == []


class _NoOffset(tzinfo):
    def utcoffset(self, dt: datetime | None) -> timedelta | None:
        return None

    def tzname(self, dt: datetime | None) -> str | None:
        return None

    def dst(self, dt: datetime | None) -> timedelta | None:
        return None


def test_validation(world: Store) -> None:
    with raises_code(ValidationError, "bad_window"):
        asset_profitability_trend_report(world, END, START)
    with raises_code(ValidationError, "bad_window"):
        asset_profitability_trend_report(world, START, START)
    with raises_code(ValidationError, "bad_window"):
        asset_profitability_trend_report(world, START, START + timedelta(days=3661))
    with raises_code(ValidationError, "bad_time"):
        asset_profitability_trend_report(world, "2026-01-01T00:00:00.500Z", END)
    with raises_code(ValidationError, "bad_time"):
        asset_profitability_trend_report(world, datetime(2026, 1, 1), END)
    with raises_code(ValidationError, "bad_time"):
        asset_profitability_trend_report(world, datetime(2026, 1, 1, tzinfo=_NoOffset()), END)
    with raises_code(ValidationError, "bad_time"):
        asset_profitability_trend_report(world, START.replace(microsecond=1), END)
    for bad_limit in (0, -1, 1001, True):
        with raises_code(ValidationError, "bad_int"):
            asset_profitability_trend_report(world, START, END, limit=bad_limit)
    with raises_code(ValidationError, "bad_int"):
        asset_profitability_trend_report(world, START, END, limit=10**5000)
