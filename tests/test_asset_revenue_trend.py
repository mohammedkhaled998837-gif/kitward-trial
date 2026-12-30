"""Asset revenue trend: exact months, split, slope and reconciliation."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from conftest import TREND_MAY_END as END
from conftest import TREND_START as START
from conftest import (
    assert_direction_counts,
    assert_month_fields,
    assert_trend_rows_refuse_foreign,
    assert_trend_validation,
    entry_codes,
    hire_span,
    insert_charge,
    offset_trend_report,
    partial_trend_report,
    raises_code,
    read_only,
    seed_asset_trend_registry,
)
from kitward.asset_revenue_trend import (
    asset_revenue_trend,
    asset_revenue_trend_report,
    asset_revenue_trend_rows,
)
from kitward.errors import NotFoundError
from kitward.store import Store
from trend_seeders import assert_trend_limited, assert_trend_single


@pytest.fixture()
def world(store: Store) -> Store:
    customer, gen1, gen2, saw, old, _idle = seed_asset_trend_registry(store, replacement=True)

    hire_span(store, 1, customer, [gen1], "2026-01-02T09:00:00Z", "2026-04-09T09:00:00Z", 50_000)
    for month, amount in ((1, 10000), (2, 20000), (3, 30000), (4, 40000)):
        insert_charge(store, 1, "rental", amount, f"2026-{month:02d}-05T09:00:00Z")
    insert_charge(store, 1, "damage", 5000, "2026-02-06T09:00:00Z")
    insert_charge(store, 1, "damage", -5000, "2026-02-07T09:00:00Z")
    insert_charge(store, 1, "rental", 999999, "2025-12-31T23:59:59Z")  # before
    insert_charge(store, 1, "rental", 888888, "2026-05-01T00:00:00Z")  # end excluded

    hire_span(store, 2, customer, [saw], "2026-01-02T09:00:00Z", "2026-04-09T09:00:00Z")
    for month, amount in ((1, 40000), (2, 30000), (3, 20000), (4, 10000)):
        insert_charge(store, 2, "rental", amount, f"2026-{month:02d}-05T09:00:00Z")

    # Shared hire: GEN-2 takes the odd cent (NORTH, earlier asset code).
    hire_span(store, 3, customer, [old, gen2], "2026-01-03T09:00:00Z", "2026-01-09T09:00:00Z")
    insert_charge(store, 3, "rental", 10001, "2026-01-05T09:00:00Z")

    # No lines: unattributed, never guessed onto an asset.
    hire_span(store, 4, customer, [], "2026-02-02T09:00:00Z", "2026-02-09T09:00:00Z")
    insert_charge(store, 4, "rental", 7777, "2026-02-05T09:00:00Z")
    insert_charge(store, 4, "rental", -777, "2026-03-05T09:00:00Z")
    return store


def _by_code(report: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {entry["asset_code"]: entry for entry in report["assets"]}


def test_exact_months_trend_and_ranking(world: Store) -> None:
    with read_only(world):
        report = asset_revenue_trend_report(world, START, END)
    assert [m["month"] for m in report["months"]] == ["2026-01", "2026-02", "2026-03", "2026-04"]
    assert all(m["complete"] for m in report["months"])
    assert entry_codes(report, "assets", "asset_code") == [
        "GEN-1",
        "SAW-1",
        "GEN-2",
        "OLD-1",
        "IDLE-1",
    ]
    assets = _by_code(report)

    gen = assets["GEN-1"]
    assert gen["rank"] == 1
    assert [m["net_revenue_cents"] for m in gen["months"]] == [10000, 20000, 30000, 40000]
    assert [m["gross_revenue_cents"] for m in gen["months"]] == [10000, 25000, 30000, 40000]
    assert [m["credits_cents"] for m in gen["months"]] == [0, 5000, 0, 0]
    assert [m["cumulative_net_cents"] for m in gen["months"]] == [10000, 30000, 60000, 100000]
    assert [m["change_cents"] for m in gen["months"]] == [None, 10000, 10000, 10000]
    assert [m["change_percent"] for m in gen["months"]] == [None, 100.0, 50.0, 33.33]
    assert_month_fields(gen["months"], trailing_3m_average_net_cents=[None, None, 20000.0, 30000.0])
    assert gen["months"][1]["credit_rate_percent"] == 20.0
    assert gen["months"][0]["share_of_scope_net_percent"] == 16.67
    assert gen["gross_revenue_cents"] == 105000
    assert gen["credits_cents"] == 5000
    assert gen["net_revenue_cents"] == 100000
    assert gen["rental_cents"] == 100000
    assert gen["damage_cents"] == 0
    assert gen["charge_count"] == 6
    assert gen["rental_count"] == 1
    assert gen["direction"] == "growing"
    assert gen["slope_cents_per_month"] == 10000.0
    assert gen["intercept_cents"] == 10000.0
    assert gen["mean_monthly_net_cents"] == 25000.0
    assert gen["annualised_run_rate_cents"] == 300000.0
    assert gen["first_half_net_cents"] == 30000
    assert gen["second_half_net_cents"] == 70000
    assert gen["momentum_cents"] == 40000
    assert gen["momentum_percent"] == 133.33
    assert gen["peak_month"] == "2026-04"
    assert gen["peak_net_cents"] == 40000
    assert gen["trough_month"] == "2026-01"
    assert gen["growth_streak_months"] == 3
    assert gen["decline_streak_months"] == 0
    assert gen["share_of_scope_net_percent"] == 47.62
    assert gen["credit_rate_percent"] == 4.76
    assert gen["rental_share_percent"] == 100.0
    assert gen["net_per_rental_cents"] == 100000.0
    assert gen["net_per_charge_cents"] == 16666.67
    assert gen["reasons"] == []

    saw = assets["SAW-1"]
    assert saw["rank"] == 2  # same net as GEN-1, less gross
    assert saw["net_revenue_cents"] == 100000
    assert saw["direction"] == "declining"
    assert saw["slope_cents_per_month"] == -10000.0
    assert saw["momentum_cents"] == -40000
    assert saw["momentum_percent"] == -57.14
    assert saw["decline_streak_months"] == 3
    assert saw["reasons"] == ["declining_revenue"]

    assert assets["GEN-2"]["net_revenue_cents"] == 5001  # odd cent, first line
    assert assets["GEN-2"]["direction"] == "insufficient_data"
    assert assets["GEN-2"]["reasons"] == ["single_active_month"]
    assert assets["OLD-1"]["net_revenue_cents"] == 5000
    assert assets["OLD-1"]["reasons"] == ["single_active_month", "revenue_after_retirement"]
    idle = assets["IDLE-1"]
    assert idle["net_revenue_cents"] == 0
    assert idle["direction"] == "insufficient_data"
    assert idle["peak_month"] is None
    assert idle["net_per_rental_cents"] is None
    assert idle["reasons"] == ["no_revenue"]


def test_fleet_months_and_reconciliation(world: Store) -> None:
    report = asset_revenue_trend_report(world, START, END)
    fleet = report["fleet_months"]
    assert [m["net_revenue_cents"] for m in fleet] == [60001, 50000, 50000, 50000]
    assert [m["unattributed_net_revenue_cents"] for m in fleet] == [0, 7777, -777, 0]
    assert [m["rental_count"] for m in fleet] == [3, 2, 2, 2]
    assert [m["active_asset_count"] for m in fleet] == [4, 2, 2, 2]
    assert fleet[-1]["cumulative_net_cents"] == 210001
    totals = report["totals"]
    assert totals["asset_count"] == 5
    assert totals["active_asset_count"] == 4
    assert totals["month_count"] == 4
    assert totals["gross_revenue_cents"] == 215001
    assert totals["credits_cents"] == 5000
    assert totals["net_revenue_cents"] == 210001
    assert totals["unattributed_gross_revenue_cents"] == 7777
    assert totals["unattributed_credits_cents"] == 777
    assert totals["unattributed_net_revenue_cents"] == 7000
    assert totals["out_of_scope_net_revenue_cents"] == 0
    assert totals["window_gross_revenue_cents"] == 222778
    assert totals["window_credits_cents"] == 5777
    assert totals["window_net_revenue_cents"] == 217001
    assert totals["window_charge_count"] == 13
    assert totals["window_rental_count"] == 4
    for key in ("gross_revenue_cents", "credits_cents", "net_revenue_cents"):
        assert (
            totals[key] + totals[f"unattributed_{key}"] + totals[f"out_of_scope_{key}"]
            == totals[f"window_{key}"]
        )
    assert_direction_counts(totals, growing=1, stable=0, declining=1, insufficient_data=3)


def test_filters_limit_single_and_rows(world: Store) -> None:
    north = asset_revenue_trend_report(world, START, END, depot_code="NORTH")
    assert entry_codes(north, "assets", "asset_code") == ["GEN-1", "GEN-2", "OLD-1"]
    totals = north["totals"]
    assert totals["net_revenue_cents"] == 110001
    assert totals["gross_revenue_cents"] == 115001
    assert totals["out_of_scope_net_revenue_cents"] == 100000
    assert totals["out_of_scope_gross_revenue_cents"] == 100000
    assert (
        totals["net_revenue_cents"]
        + totals["unattributed_net_revenue_cents"]
        + totals["out_of_scope_net_revenue_cents"]
        == totals["window_net_revenue_cents"]
        == 217001
    )
    tool = asset_revenue_trend_report(world, START, END, category_code="TOOL")
    assert entry_codes(tool, "assets", "asset_code") == ["SAW-1", "IDLE-1"]
    assert tool["totals"]["net_revenue_cents"] == 100000
    both = asset_revenue_trend_report(world, START, END, depot_code="SOUTH", category_code="POWER")
    assert both["assets"] == []
    assert both["totals"]["net_revenue_cents"] == 0
    assert both["totals"]["out_of_scope_net_revenue_cents"] == 210001

    assert_trend_limited(
        asset_revenue_trend_report,
        world,
        START,
        END,
        "assets",
        "asset_code",
        ["GEN-1", "SAW-1"],
        limit=2,
        count_field="asset_count",
        count=2,
        totals={"net_revenue_cents": 210001},
    )

    assert_trend_single(
        asset_revenue_trend,
        world,
        "SAW-1",
        START,
        END,
        "asset",
        "asset_code",
        2,
        totals={"net_revenue_cents": 210001},
    )
    with raises_code(NotFoundError, "asset_not_found"):
        asset_revenue_trend(world, "NOPE-1", START, END)

    rows = asset_revenue_trend_rows(asset_revenue_trend_report(world, START, END))
    assert len(rows) == 20
    assert rows[0]["asset_code"] == "GEN-1"
    assert rows[0]["month"] == "2026-01"
    assert rows[0]["net_revenue_cents"] == 10000
    assert sum(r["net_revenue_cents"] for r in rows) == 210001
    assert_trend_rows_refuse_foreign(asset_revenue_trend_rows, "assets", "asset_code", "X")


def test_partial_months_offset_and_empty(world: Store, tmp_path: Path) -> None:
    partial = partial_trend_report(asset_revenue_trend_report, world)
    assert [m["month"] for m in partial["months"]] == ["2026-01", "2026-02"]
    # January charges on the 5th fall before the window; February's count.
    assert partial["totals"]["window_net_revenue_cents"] == 50000 + 7777
    offset = offset_trend_report(asset_revenue_trend_report, world)
    assert offset["totals"]["window_net_revenue_cents"] == 217001
    fresh = Store.open(tmp_path / "empty.db")
    try:
        empty = asset_revenue_trend_report(fresh, START, END)
    finally:
        fresh.close()
    assert empty["assets"] == []
    assert empty["totals"]["net_revenue_cents"] == 0
    assert empty["totals"]["window_net_revenue_cents"] == 0
    assert [m["net_revenue_cents"] for m in empty["fleet_months"]] == [0, 0, 0, 0]


def test_validation(world: Store) -> None:
    assert_trend_validation(
        asset_revenue_trend_report,
        world,
        "2026-01-01T00:00:00Z",
        "2026-05-01T00:00:00Z",
        filters={"depot_code": "EAST", "category_code": "HEAVY"},
    )
