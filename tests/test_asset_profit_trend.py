"""Asset profit trend: exact economic profit, wear, write-offs, slope."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import pytest

from conftest import TREND_MAY_END as END
from conftest import TREND_START as START
from conftest import (
    assert_direction_counts,
    assert_empty_trend,
    assert_month_fields,
    assert_profit_partial_offset,
    assert_rows_sum,
    assert_trend_rows_refuse_foreign,
    assert_trend_validation,
    assert_unknown_trend_filters,
    hire_span,
    insert_asset,
    insert_category,
    insert_charge,
    insert_customer,
    insert_depot,
    insert_payment,
    maintenance_span,
    raises_code,
    read_only,
    seed_discount_registry,
)
from kitward.asset_profit_trend import (
    asset_profit_trend,
    asset_profit_trend_report,
    asset_profit_trend_rows,
)
from kitward.errors import NotFoundError
from kitward.store import Store
from trend_seeders import assert_trend_limited, assert_trend_single


@pytest.fixture()
def world(store: Store) -> Store:
    # life_years=1 below: GEN-1/NEW-1 wear 1000/day, SAW-1 500/day,
    # IDLE-1 100/day; retired OLD-1 and zero-value GEN-2 wear nothing.
    north, south, power, tool = seed_discount_registry(store)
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

    hire_span(store, 1, customer, [gen1], "2026-01-02T09:00:00Z", "2026-04-09T09:00:00Z")
    for month, amount in ((1, 10000), (2, 20000), (3, 30000), (4, 40000)):
        insert_charge(store, 1, "rental", amount, f"2026-{month:02d}-05T09:00:00Z")
    insert_charge(store, 1, "damage", 5000, "2026-02-06T09:00:00Z")
    insert_charge(store, 1, "damage", -5000, "2026-02-07T09:00:00Z")
    insert_charge(store, 1, "rental", 999999, "2025-12-31T23:59:59Z")  # before
    insert_charge(store, 1, "rental", 888888, "2026-05-01T00:00:00Z")  # end excluded
    insert_payment(store, customer, 1, "writeoff", 3000, "2026-02-08T09:00:00Z")
    insert_payment(store, customer, 1, "payment", 777777, "2026-02-09T09:00:00Z")  # cash, ignored

    hire_span(store, 2, customer, [saw], "2026-01-02T09:00:00Z", "2026-04-09T09:00:00Z")
    for month, amount in ((1, 40000), (2, 30000), (3, 20000), (4, 10000)):
        insert_charge(store, 2, "rental", amount, f"2026-{month:02d}-05T09:00:00Z")

    # Shared hire: GEN-2 takes both odd cents (NORTH, earlier asset code).
    hire_span(store, 3, customer, [old, gen2], "2026-01-03T09:00:00Z", "2026-01-09T09:00:00Z")
    insert_charge(store, 3, "rental", 10001, "2026-01-05T09:00:00Z")
    insert_payment(store, customer, 3, "writeoff", 1001, "2026-01-06T09:00:00Z")

    # No lines: unattributed, never guessed onto an asset.
    hire_span(store, 4, customer, [], "2026-02-02T09:00:00Z", "2026-02-09T09:00:00Z")
    insert_charge(store, 4, "rental", 7777, "2026-02-05T09:00:00Z")
    insert_charge(store, 4, "rental", -777, "2026-03-05T09:00:00Z")
    insert_payment(store, customer, 4, "writeoff", 777, "2026-03-06T09:00:00Z")

    maintenance_span(store, gen1, "2026-02-10T09:00:00Z", "2026-02-11T09:00:00Z", "done", 5000)
    maintenance_span(store, gen1, "2026-03-10T09:00:00Z", "2026-03-11T09:00:00Z", "scheduled", 9999)
    maintenance_span(store, saw, "2026-01-10T09:00:00Z", "2026-01-11T09:00:00Z", "done", 10000)
    maintenance_span(store, old, "2026-01-12T09:00:00Z", "2026-01-13T09:00:00Z", "done", 7000)
    return store


def _by_code(report: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {row["asset_code"]: row for row in report["assets"]}


def test_economic_profit_slope_and_direction_exact(world: Store) -> None:
    with read_only(world):
        report = asset_profit_trend_report(world, START, END, life_years=1)
    assert report["life_years"] == 1
    assert_month_fields(report["months"], month=["2026-01", "2026-02", "2026-03", "2026-04"])
    assert [(row["rank"], row["asset_code"]) for row in report["assets"]] == [
        (1, "SAW-1"),
        (2, "GEN-2"),
        (3, "OLD-1"),
        (4, "IDLE-1"),
        (5, "GEN-1"),
        (6, "NEW-1"),
    ]
    rows = _by_code(report)

    gen1 = rows["GEN-1"]
    assert [m["depreciation_cents"] for m in gen1["months"]] == [31000, 28000, 31000, 30000]
    assert [m["writeoff_cents"] for m in gen1["months"]] == [0, 3000, 0, 0]
    assert [m["operating_profit_cents"] for m in gen1["months"]] == [10000, 12000, 30000, 40000]
    assert [m["profit_cents"] for m in gen1["months"]] == [-21000, -16000, -1000, 10000]
    assert_month_fields(gen1["months"], cumulative_profit_cents=[-21000, -37000, -38000, -28000])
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
    assert_direction_counts(totals, improving=1, stable=0, declining=1, insufficient_data=4)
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
    assert [row["asset_code"] for row in north["assets"]] == ["GEN-2", "OLD-1", "GEN-1", "NEW-1"]
    totals = north["totals"]
    # Scope (incl. unattributed) plus out-of-scope is the whole window.
    assert totals["net_revenue_cents"] + totals["out_of_scope_net_revenue_cents"] == 217001
    assert totals["writeoff_cents"] + totals["out_of_scope_writeoff_cents"] == 4778
    assert totals["profit_cents"] + totals["out_of_scope_profit_cents"] == -76777
    assert totals["out_of_scope_depreciation_cents"] == 72000  # SAW-1 + IDLE-1
    assert_unknown_trend_filters(asset_profit_trend_report, world, START, END, "depot", "category")

    limited = assert_trend_limited(
        asset_profit_trend_report,
        world,
        START,
        END,
        "assets",
        "asset_code",
        ["SAW-1", "GEN-2"],
        life_years=1,
        limit=2,
        totals={"profit_cents": -76777},
    )

    assert_trend_single(
        asset_profit_trend,
        world,
        "GEN-1",
        START,
        END,
        "asset",
        "asset_code",
        5,
        life_years=1,
        totals={"profit_cents": -76777},
    )
    with raises_code(NotFoundError, "asset_not_found"):
        asset_profit_trend(world, "NOPE-1", START, END)

    rows = asset_profit_trend_rows(limited)
    assert len(rows) == 8
    assert rows[0]["asset_code"] == "SAW-1"
    assert rows[0]["band"] == "profitable"
    assert_rows_sum(rows, "profit_cents", 34500)
    assert_trend_rows_refuse_foreign(asset_profit_trend_rows, "assets", "asset_code", "X")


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
    # January billing is before the window.
    assert_profit_partial_offset(
        asset_profit_trend_report, world, START, END, "net_revenue_cents", life_years=1
    )


def test_empty_store(store: Store) -> None:
    empty = assert_empty_trend(
        asset_profit_trend_report, store, START, END, "assets", profit_cents=0
    )
    assert asset_profit_trend_rows(empty) == []


def test_validation(world: Store) -> None:
    assert_trend_validation(
        asset_profit_trend_report,
        world,
        "2026-01-01T00:00:00Z",
        "2026-05-01T00:00:00Z",
        option=("life_years", (0, 101, True, 10**5000)),
        microsecond=True,
    )
