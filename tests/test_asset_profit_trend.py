"""Asset profit trend: exact economic profit, wear, write-offs, slope."""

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
    insert_payment,
    insert_returned_rental,
    raises_code,
)
from kitward.asset_profit_trend import (
    asset_profit_trend,
    asset_profit_trend_report,
    asset_profit_trend_rows,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
END = datetime(2026, 5, 1, tzinfo=timezone.utc)


@pytest.fixture()
def world(store: Store) -> Store:
    # life_years=1 below: GEN-1/NEW-1 wear 1000/day, SAW-1 500/day,
    # IDLE-1 100/day; retired OLD-1 and zero-value GEN-2 wear nothing.
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    tool = insert_category(store, "TOOL")
    customer = insert_customer(store, "CUST-1")
    gen1 = insert_asset(store, "GEN-1", north, power, replacement_cents=365000)
    gen2 = insert_asset(store, "GEN-2", north, power, replacement_cents=0)
    saw = insert_asset(store, "SAW-1", south, tool, replacement_cents=182500)
    old = insert_asset(store, "OLD-1", north, power, replacement_cents=900000, status="retired")
    insert_asset(store, "IDLE-1", south, tool, replacement_cents=36500)
    new = insert_asset(store, "NEW-1", north, power, replacement_cents=365000)
    store.connection.execute(
        "UPDATE assets SET created_at = '2026-02-15T00:00:00Z' WHERE id = ?", (new,)
    )

    insert_returned_rental(
        store, 1, customer, [gen1], checked_out_at="2026-01-02T09:00:00Z",
        due_at="2026-04-09T09:00:00Z", deposit_held_cents=0,
    )  # fmt: skip
    for month, amount in ((1, 10000), (2, 20000), (3, 30000), (4, 40000)):
        insert_charge(store, 1, "rental", amount, f"2026-{month:02d}-05T09:00:00Z")
    insert_charge(store, 1, "damage", 5000, "2026-02-06T09:00:00Z")
    insert_charge(store, 1, "damage", -5000, "2026-02-07T09:00:00Z")
    insert_charge(store, 1, "rental", 999999, "2025-12-31T23:59:59Z")  # before
    insert_charge(store, 1, "rental", 888888, "2026-05-01T00:00:00Z")  # end excluded
    insert_payment(store, customer, 1, "writeoff", 3000, "2026-02-08T09:00:00Z")
    insert_payment(store, customer, 1, "payment", 777777, "2026-02-09T09:00:00Z")  # cash, ignored

    insert_returned_rental(
        store, 2, customer, [saw], checked_out_at="2026-01-02T09:00:00Z",
        due_at="2026-04-09T09:00:00Z", deposit_held_cents=0,
    )  # fmt: skip
    for month, amount in ((1, 40000), (2, 30000), (3, 20000), (4, 10000)):
        insert_charge(store, 2, "rental", amount, f"2026-{month:02d}-05T09:00:00Z")

    # Shared hire: GEN-2 takes both odd cents (NORTH, earlier asset code).
    insert_returned_rental(
        store, 3, customer, [old, gen2], checked_out_at="2026-01-03T09:00:00Z",
        due_at="2026-01-09T09:00:00Z", deposit_held_cents=0,
    )  # fmt: skip
    insert_charge(store, 3, "rental", 10001, "2026-01-05T09:00:00Z")
    insert_payment(store, customer, 3, "writeoff", 1001, "2026-01-06T09:00:00Z")

    # No lines: unattributed, never guessed onto an asset.
    insert_returned_rental(
        store, 4, customer, [], checked_out_at="2026-02-02T09:00:00Z",
        due_at="2026-02-09T09:00:00Z", deposit_held_cents=0,
    )  # fmt: skip
    insert_charge(store, 4, "rental", 7777, "2026-02-05T09:00:00Z")
    insert_charge(store, 4, "rental", -777, "2026-03-05T09:00:00Z")
    insert_payment(store, customer, 4, "writeoff", 777, "2026-03-06T09:00:00Z")

    insert_maintenance_order(
        store, gen1, "2026-02-10T09:00:00Z", "done", 5000, ends_at="2026-02-11T09:00:00Z"
    )
    insert_maintenance_order(
        store, gen1, "2026-03-10T09:00:00Z", "scheduled", 9999, ends_at="2026-03-11T09:00:00Z"
    )
    insert_maintenance_order(
        store, saw, "2026-01-10T09:00:00Z", "done", 10000, ends_at="2026-01-11T09:00:00Z"
    )
    insert_maintenance_order(
        store, old, "2026-01-12T09:00:00Z", "done", 7000, ends_at="2026-01-13T09:00:00Z"
    )
    return store


def _by_code(report: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {row["asset_code"]: row for row in report["assets"]}


def test_economic_profit_slope_and_direction_exact(world: Store) -> None:
    before = audit_count(world)
    report = asset_profit_trend_report(world, START, END, life_years=1)
    assert audit_count(world) == before  # read-only
    assert report["life_years"] == 1
    assert [segment["month"] for segment in report["months"]] == [
        "2026-01", "2026-02", "2026-03", "2026-04",
    ]  # fmt: skip
    assert [(row["rank"], row["asset_code"]) for row in report["assets"]] == [
        (1, "SAW-1"), (2, "GEN-2"), (3, "OLD-1"),
        (4, "IDLE-1"), (5, "GEN-1"), (6, "NEW-1"),
    ]  # fmt: skip
    rows = _by_code(report)

    gen1 = rows["GEN-1"]
    assert [m["depreciation_cents"] for m in gen1["months"]] == [31000, 28000, 31000, 30000]
    assert [m["writeoff_cents"] for m in gen1["months"]] == [0, 3000, 0, 0]
    assert [m["operating_profit_cents"] for m in gen1["months"]] == [10000, 12000, 30000, 40000]
    assert [m["profit_cents"] for m in gen1["months"]] == [-21000, -16000, -1000, 10000]
    assert [m["cumulative_profit_cents"] for m in gen1["months"]] == [
        -21000, -37000, -38000, -28000,
    ]  # fmt: skip
    assert gen1["operating_profit_cents"] == 92000
    assert gen1["depreciation_cents"] == 120000
    assert gen1["profit_cents"] == -28000
    assert gen1["band"] == "loss_making"
    assert gen1["reasons"] == ["loss_making", "depreciation_heavy", "writeoffs_present"]
    assert gen1["direction"] == "improving"
    assert gen1["slope_cents_per_month"] == 10800.0
    assert gen1["momentum_cents"] == 46000
    assert gen1["peak_month"] == "2026-04"
    assert gen1["trough_month"] == "2026-01"
    assert gen1["margin_percent"] == -28.0
    assert gen1["operating_margin_percent"] == 92.0

    saw = rows["SAW-1"]
    assert [m["profit_cents"] for m in saw["months"]] == [14500, 16000, 4500, -5000]
    assert saw["profit_cents"] == 30000
    assert saw["band"] == "profitable"
    assert saw["direction"] == "declining"
    assert saw["slope_cents_per_month"] == -7000.0
    assert saw["reasons"] == ["declining"]

    # Shared write-off splits like the charge; retired wear is excluded.
    gen2, old = rows["GEN-2"], rows["OLD-1"]
    assert gen2["months"][0]["net_revenue_cents"] == 5001
    assert gen2["months"][0]["writeoff_cents"] == 501
    assert gen2["profit_cents"] == 4500
    assert gen2["direction"] == "insufficient_data"
    assert old["depreciation_excluded"] is True
    assert old["depreciation_cents"] == 0
    assert old["profit_cents"] == -2500

    # Depreciation alone is not activity; mid-window registration
    # wears only from its creation instant (14 February days).
    idle, new = rows["IDLE-1"], rows["NEW-1"]
    assert [m["profit_cents"] for m in idle["months"]] == [-3100, -2800, -3100, -3000]
    assert idle["band"] == "no_revenue"
    assert idle["reasons"] == ["no_revenue", "loss_making", "idle_capital"]
    assert idle["direction"] == "insufficient_data"
    assert idle["peak_month"] is None
    assert [m["depreciation_cents"] for m in new["months"]] == [0, 14000, 31000, 30000]
    assert new["profit_cents"] == -75000


def test_fleet_reconciles_with_unattributed(world: Store) -> None:
    report = asset_profit_trend_report(world, START, END, life_years=1)
    fleet = report["fleet_months"]
    assert [m["net_revenue_cents"] for m in fleet] == [60001, 57777, 49223, 50000]
    assert [m["writeoff_cents"] for m in fleet] == [1001, 3000, 777, 0]
    assert [m["depreciation_cents"] for m in fleet] == [49600, 58800, 80600, 78000]
    assert [m["operating_profit_cents"] for m in fleet] == [42000, 49777, 48446, 50000]
    assert [m["profit_cents"] for m in fleet] == [-7600, -9023, -32154, -28000]
    assert [m["unattributed_net_revenue_cents"] for m in fleet] == [0, 7777, -777, 0]
    assert [m["unattributed_writeoff_cents"] for m in fleet] == [0, 0, 777, 0]
    assert [m["active_asset_count"] for m in fleet] == [4, 2, 2, 2]

    totals = report["totals"]
    assert totals["asset_count"] == 6
    assert totals["active_asset_count"] == 4
    assert totals["depreciation_excluded_count"] == 1
    assert totals["gross_revenue_cents"] == 222778
    assert totals["credits_cents"] == 5777
    assert totals["net_revenue_cents"] == 217001
    assert totals["maintenance_cents"] == 22000
    assert totals["writeoff_cents"] == 4778
    assert totals["depreciation_cents"] == 267000
    assert totals["operating_profit_cents"] == 190223
    assert totals["profit_cents"] == -76777
    assert totals["unattributed_net_revenue_cents"] == 7000
    assert totals["unattributed_writeoff_cents"] == 777
    assert totals["out_of_scope_profit_cents"] == 0
    assert totals["direction_counts"] == {
        "improving": 1, "stable": 0, "declining": 1, "insufficient_data": 4,
    }  # fmt: skip
    # Asset profit plus unattributed net less unattributed write-offs
    # is fleet profit, to the cent.
    assert (
        sum(row["profit_cents"] for row in report["assets"])
        + totals["unattributed_net_revenue_cents"]
        - totals["unattributed_writeoff_cents"]
        == totals["profit_cents"]
    )


def test_filter_limit_single_and_rows(world: Store) -> None:
    north = asset_profit_trend_report(world, START, END, life_years=1, depot_code="NORTH")
    assert [row["asset_code"] for row in north["assets"]] == [
        "GEN-2", "OLD-1", "GEN-1", "NEW-1",
    ]  # fmt: skip
    totals = north["totals"]
    # Scope (incl. unattributed) plus out-of-scope is the whole window.
    assert totals["net_revenue_cents"] + totals["out_of_scope_net_revenue_cents"] == 217001
    assert totals["writeoff_cents"] + totals["out_of_scope_writeoff_cents"] == 4778
    assert totals["profit_cents"] + totals["out_of_scope_profit_cents"] == -76777
    assert totals["out_of_scope_depreciation_cents"] == 72000  # SAW-1 + IDLE-1
    with raises_code(NotFoundError, "depot_not_found"):
        asset_profit_trend_report(world, START, END, depot_code="NOPE")
    with raises_code(NotFoundError, "category_not_found"):
        asset_profit_trend_report(world, START, END, category_code="NOPE")

    limited = asset_profit_trend_report(world, START, END, life_years=1, limit=2)
    assert [row["asset_code"] for row in limited["assets"]] == ["SAW-1", "GEN-2"]
    assert limited["truncated"] is True
    assert limited["totals"]["profit_cents"] == -76777  # totals cover everyone

    single = asset_profit_trend(world, "GEN-1", START, END, life_years=1)
    assert single["asset"]["asset_code"] == "GEN-1"
    assert single["asset"]["rank"] == 5
    assert single["totals"]["profit_cents"] == -76777
    with raises_code(NotFoundError, "asset_not_found"):
        asset_profit_trend(world, "NOPE-1", START, END)

    rows = asset_profit_trend_rows(limited)
    assert len(rows) == 8
    assert rows[0]["asset_code"] == "SAW-1"
    assert rows[0]["band"] == "profitable"
    assert sum(row["profit_cents"] for row in rows) == 34500
    with raises_code(ValidationError, "bad_report"):
        asset_profit_trend_rows({"assets": [{"asset_code": "X"}]})
    with raises_code(ValidationError, "bad_report"):
        asset_profit_trend_rows({})


def test_depreciation_largest_remainder(store: Store) -> None:
    depot = insert_depot(store, "NORTH")
    category = insert_category(store, "POWER")
    insert_asset(store, "TINY-1", depot, category, replacement_cents=100)
    report = asset_profit_trend_report(
        store, START, datetime(2026, 4, 1, tzinfo=timezone.utc), life_years=1
    )
    asset = report["assets"][0]
    # Exact wear 8.49/7.67/8.49 rounds to 25; cents go to February's
    # largest remainder, then January on the tie.
    assert [m["depreciation_cents"] for m in asset["months"]] == [9, 8, 8]
    assert asset["depreciation_cents"] == 25
    assert asset["profit_cents"] == -25


def test_partial_months_and_offset(world: Store) -> None:
    partial = asset_profit_trend_report(
        world, datetime(2026, 1, 15, tzinfo=timezone.utc),
        datetime(2026, 4, 1, tzinfo=timezone.utc), life_years=1,
    )  # fmt: skip
    assert [segment["complete"] for segment in partial["months"]] == [False, True, True]
    assert partial["fleet_months"][0]["net_revenue_cents"] == 0  # January billing is before

    offset = timezone(timedelta(hours=2))
    shifted = asset_profit_trend_report(
        world, START.astimezone(offset), END.astimezone(offset), life_years=1
    )
    assert shifted["totals"] == asset_profit_trend_report(world, START, END, life_years=1)["totals"]
    assert shifted["starts_at"] == "2026-01-01T00:00:00Z"


def test_empty_store(store: Store) -> None:
    empty = asset_profit_trend_report(store, START, END)
    assert empty["assets"] == []
    assert empty["totals"]["profit_cents"] == 0
    assert asset_profit_trend_rows(empty) == []


class _NoOffset(tzinfo):
    def utcoffset(self, dt: datetime | None) -> timedelta | None:
        return None

    def tzname(self, dt: datetime | None) -> str | None:
        return None

    def dst(self, dt: datetime | None) -> timedelta | None:
        return None


def test_validation(world: Store) -> None:
    with raises_code(ValidationError, "bad_window"):
        asset_profit_trend_report(world, END, START)
    with raises_code(ValidationError, "bad_window"):
        asset_profit_trend_report(world, START, START)
    with raises_code(ValidationError, "bad_window"):
        asset_profit_trend_report(world, START, START + timedelta(days=3661))
    with raises_code(ValidationError, "bad_time"):
        asset_profit_trend_report(world, "2026-01-01T00:00:00.500Z", END)
    with raises_code(ValidationError, "bad_time"):
        asset_profit_trend_report(world, datetime(2026, 1, 1), END)
    with raises_code(ValidationError, "bad_time"):
        asset_profit_trend_report(world, datetime(2026, 1, 1, tzinfo=_NoOffset()), END)
    with raises_code(ValidationError, "bad_time"):
        asset_profit_trend_report(world, START.replace(microsecond=1), END)
    for bad in (0, -1, 1001, True, 10**5000):
        with raises_code(ValidationError, "bad_int"):
            asset_profit_trend_report(world, START, END, limit=bad)
    for bad_life in (0, 101, True, 10**5000):
        with raises_code(ValidationError, "bad_int"):
            asset_profit_trend_report(world, START, END, life_years=bad_life)
