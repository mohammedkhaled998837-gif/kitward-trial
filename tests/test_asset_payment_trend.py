"""Asset payment trend: exact cash months, split, slope and reconciliation."""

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
from kitward.asset_payment_trend import (
    asset_payment_trend,
    asset_payment_trend_report,
    asset_payment_trend_rows,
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

    # Shared hire [old, gen2]: GEN-2 takes the odd cent (earlier code).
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
    report = asset_payment_trend_report(world, START, END)
    assert audit_count(world) == before  # read-only
    assert month_field(report["months"], "month") == ["2026-01", "2026-02", "2026-03", "2026-04"]
    assert all(month_field(report["months"], "complete"))
    assert [e["asset_code"] for e in report["assets"]] == [
        "SAW-1",
        "GEN-1",
        "GEN-2",
        "OLD-1",
        "IDLE-1",
    ]
    assets = by_code(report["assets"], "asset_code")

    gen = assets["GEN-1"]
    assert gen["rank"] == 2
    assert month_field(gen["months"], "net_cash_cents") == [10000, 15000, 30000, 40000]
    assert month_field(gen["months"], "payments_cents") == [10000, 20000, 30000, 40000]
    assert month_field(gen["months"], "refunds_cents") == [0, 5000, 0, 0]
    # Write-off and deposit custody sit beside cash, never inside it.
    assert month_field(gen["months"], "writeoff_cents") == [0, 0, 7000, 0]
    assert month_field(gen["months"], "deposit_cents") == [50000, 0, 0, 0]
    assert month_field(gen["months"], "deposit_refund_cents") == [0, 0, 0, 50000]
    assert month_field(gen["months"], "settlement_count") == [1, 2, 1, 1]
    assert month_field(gen["months"], "cumulative_net_cash_cents") == [10000, 25000, 55000, 95000]
    assert month_field(gen["months"], "change_cents") == [None, 5000, 15000, 10000]
    assert month_field(gen["months"], "change_percent") == [None, 50.0, 100.0, 33.33]
    assert month_field(gen["months"], "trailing_3m_average_net_cash_cents") == [
        None,
        None,
        18333.33,
        28333.33,
    ]
    assert gen["months"][1]["refund_rate_percent"] == 25.0
    assert gen["months"][0]["share_of_scope_net_cash_percent"] == 16.67
    assert gen["payments_cents"] == 100000
    assert gen["refunds_cents"] == 5000
    assert gen["net_cash_cents"] == 95000
    assert gen["writeoff_cents"] == 7000
    assert gen["deposit_cents"] == 50000
    assert gen["deposit_refund_cents"] == 50000
    assert gen["settlement_count"] == 5
    assert gen["rental_count"] == 1
    assert gen["methods"] == {"": 75000, "card": 20000}
    assert gen["direction"] == "growing"
    assert gen["slope_cents_per_month"] == 10500.0
    assert gen["intercept_cents"] == 8000.0
    assert gen["mean_monthly_net_cash_cents"] == 23750.0
    assert gen["annualised_run_rate_cents"] == 285000.0
    assert gen["first_half_net_cash_cents"] == 25000
    assert gen["second_half_net_cash_cents"] == 70000
    assert gen["momentum_cents"] == 45000
    assert gen["momentum_percent"] == 180.0
    assert gen["peak_month"] == "2026-04"
    assert gen["peak_net_cash_cents"] == 40000
    assert gen["trough_month"] == "2026-01"
    assert gen["growth_streak_months"] == 3
    assert gen["decline_streak_months"] == 0
    assert gen["share_of_scope_net_cash_percent"] == 46.34
    assert gen["refund_rate_percent"] == 5.0
    assert gen["net_cash_per_rental_cents"] == 95000.0
    assert gen["net_cash_per_settlement_cents"] == 19000.0
    assert gen["reasons"] == ["writeoffs_present"]

    saw = assets["SAW-1"]
    assert saw["rank"] == 1
    assert saw["net_cash_cents"] == 100000
    assert saw["methods"] == {"": 100000}
    assert saw["direction"] == "declining"
    assert saw["slope_cents_per_month"] == -10000.0
    assert saw["momentum_cents"] == -40000
    assert saw["momentum_percent"] == -57.14
    assert saw["decline_streak_months"] == 3
    assert saw["share_of_scope_net_cash_percent"] == 48.78
    assert saw["reasons"] == ["declining_cash"]

    assert assets["GEN-2"]["net_cash_cents"] == 5001  # odd cent, first line
    assert assets["GEN-2"]["direction"] == "insufficient_data"
    assert assets["GEN-2"]["reasons"] == ["single_active_month"]
    assert assets["OLD-1"]["net_cash_cents"] == 5000
    assert assets["OLD-1"]["reasons"] == ["single_active_month", "cash_after_retirement"]
    idle = assets["IDLE-1"]
    assert idle["net_cash_cents"] == 0
    assert idle["direction"] == "insufficient_data"
    assert idle["peak_month"] is None
    assert idle["net_cash_per_rental_cents"] is None
    assert idle["methods"] == {}
    assert idle["reasons"] == ["no_cash_collected"]


def test_fleet_months_and_reconciliation(world: Store) -> None:
    report = asset_payment_trend_report(world, START, END)
    fleet = report["fleet_months"]
    assert month_field(fleet, "net_cash_cents") == [60001, 45000, 50000, 50000]
    assert month_field(fleet, "unattributed_net_cash_cents") == [0, 7777, 2556, 0]
    assert month_field(fleet, "rental_count") == [3, 2, 2, 2]
    assert month_field(fleet, "active_asset_count") == [4, 2, 2, 2]
    assert fleet[-1]["cumulative_net_cash_cents"] == 205001
    totals = report["totals"]
    assert totals["asset_count"] == 5
    assert totals["active_asset_count"] == 4
    assert totals["month_count"] == 4
    assert totals["payments_cents"] == 210001
    assert totals["refunds_cents"] == 5000
    assert totals["net_cash_cents"] == 205001
    assert totals["writeoff_cents"] == 7000
    assert totals["deposit_cents"] == 50000
    assert totals["deposit_refund_cents"] == 50000
    assert totals["settlement_count"] == 11
    assert totals["unattributed_payments_cents"] == 11110
    assert totals["unattributed_refunds_cents"] == 777
    assert totals["unattributed_net_cash_cents"] == 10333
    assert totals["out_of_scope_net_cash_cents"] == 0
    assert totals["window_payments_cents"] == 221111
    assert totals["window_refunds_cents"] == 5777
    assert totals["window_net_cash_cents"] == 215334
    # 13 settlement rows; the scope count of 11 counts the shared hire
    # once per asset, so counts are incidences, not rows.
    assert totals["window_settlement_count"] == 13
    assert totals["window_rental_count"] == 4
    assert_payment_totals_reconcile(totals, "", "unattributed_", "out_of_scope_")
    assert totals["direction_counts"] == {
        "growing": 1,
        "stable": 0,
        "declining": 1,
        "insufficient_data": 3,
    }


def test_filters_limit_single_and_rows(world: Store) -> None:
    north = asset_payment_trend_report(world, START, END, depot_code="NORTH")
    assert [e["asset_code"] for e in north["assets"]] == ["GEN-1", "GEN-2", "OLD-1"]
    totals = north["totals"]
    assert totals["net_cash_cents"] == 105001
    assert totals["payments_cents"] == 110001
    assert totals["out_of_scope_net_cash_cents"] == 100000
    assert totals["out_of_scope_payments_cents"] == 100000
    assert (
        totals["net_cash_cents"]
        + totals["unattributed_net_cash_cents"]
        + totals["out_of_scope_net_cash_cents"]
        == totals["window_net_cash_cents"]
        == 215334
    )
    tool = asset_payment_trend_report(world, START, END, category_code="TOOL")
    assert [e["asset_code"] for e in tool["assets"]] == ["SAW-1", "IDLE-1"]
    assert tool["totals"]["net_cash_cents"] == 100000
    both = asset_payment_trend_report(world, START, END, depot_code="SOUTH", category_code="POWER")
    assert both["assets"] == []
    assert both["totals"]["net_cash_cents"] == 0
    assert both["totals"]["out_of_scope_net_cash_cents"] == 205001

    limited = asset_payment_trend_report(world, START, END, limit=2)
    assert [e["asset_code"] for e in limited["assets"]] == ["SAW-1", "GEN-1"]
    assert limited["truncated"] is True
    assert limited["asset_count"] == 2
    assert limited["totals"]["net_cash_cents"] == 205001  # totals cover all

    single = asset_payment_trend(world, "GEN-1", START, END)
    assert single["asset"]["asset_code"] == "GEN-1"
    assert single["asset"]["rank"] == 2
    assert single["totals"]["net_cash_cents"] == 205001
    with raises_code(NotFoundError, "asset_not_found"):
        asset_payment_trend(world, "NOPE-1", START, END)

    rows = asset_payment_trend_rows(asset_payment_trend_report(world, START, END))
    assert len(rows) == 20
    assert rows[0]["asset_code"] == "SAW-1"
    assert rows[0]["month"] == "2026-01"
    assert rows[0]["net_cash_cents"] == 40000
    assert sum(r["net_cash_cents"] for r in rows) == 205001
    with raises_code(ValidationError, "bad_report"):
        asset_payment_trend_rows({"assets": [{"asset_code": "X"}]})
    with raises_code(ValidationError, "bad_report"):
        asset_payment_trend_rows({})


def test_partial_months_offset_and_empty(world: Store, tmp_path: Path) -> None:
    partial = asset_payment_trend_report(world, "2026-01-15T00:00:00Z", "2026-02-15T00:00:00Z")
    assert month_field(partial["months"], "month") == ["2026-01", "2026-02"]
    assert month_field(partial["months"], "complete") == [False, False]
    # January settlements on the 5th fall before the window; February's count.
    assert partial["totals"]["window_payments_cents"] == 57777
    assert partial["totals"]["window_net_cash_cents"] == 52777
    offset = asset_payment_trend_report(
        world, "2026-01-01T02:00:00+02:00", "2026-05-01T02:00:00+02:00"
    )
    assert offset["totals"]["window_net_cash_cents"] == 215334
    fresh = Store.open(tmp_path / "empty.db")
    try:
        empty = asset_payment_trend_report(fresh, START, END)
    finally:
        fresh.close()
    assert empty["assets"] == []
    assert empty["totals"]["net_cash_cents"] == 0
    assert empty["totals"]["window_net_cash_cents"] == 0
    assert month_field(empty["fleet_months"], "net_cash_cents") == [0, 0, 0, 0]


def test_validation(world: Store) -> None:
    assert_trend_validation(
        asset_payment_trend_report, world, "2026-01-01T00:00:00Z", "2026-05-01T00:00:00Z"
    )
    with raises_code(NotFoundError, "depot_not_found"):
        asset_payment_trend_report(world, START, END, depot_code="EAST")
    with raises_code(NotFoundError, "category_not_found"):
        asset_payment_trend_report(world, START, END, category_code="HEAVY")
