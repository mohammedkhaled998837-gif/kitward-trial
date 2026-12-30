"""Category profitability: exact split, costs, capital and ranking."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from conftest import (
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
from kitward import category_profitability, revenue_by_category
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

START = datetime(2026, 2, 1, tzinfo=timezone.utc)
END = datetime(2026, 3, 1, tzinfo=timezone.utc)


@pytest.fixture()
def world(store: Store) -> Store:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    tool = insert_category(store, "TOOL")
    insert_category(store, "EMPTY")
    customer = insert_customer(store, "CUST-1")
    # Replacement values are exact multiples of a 10-year daily charge:
    # GEN-1 1,000/day, GEN-2 500/day, DRILL-1 200/day over 28 days.
    gen1 = insert_asset(store, "GEN-1", north, power, replacement_cents=3650000)
    gen2 = insert_asset(store, "GEN-2", north, power, replacement_cents=1825000)
    drill = insert_asset(store, "DRILL-1", south, tool, replacement_cents=730000)
    insert_asset(store, "SAW-1", south, tool, replacement_cents=365000, status="retired")
    future = insert_asset(store, "FUTURE-1", north, power, replacement_cents=999000)
    store.connection.execute(
        "UPDATE assets SET created_at = '2026-03-15T00:00:00Z' WHERE id = ?", (future,)
    )

    # Cross-category hire: charges split evenly, remainder cent to the
    # first line by depot then asset code (GEN-1 in NORTH).
    insert_returned_rental(
        store,
        1,
        customer,
        [gen1, drill],
        checked_out_at="2026-02-02T09:00:00Z",
        due_at="2026-02-09T09:00:00Z",
        deposit_held_cents=50000,
    )
    insert_charge(store, 1, "rental", 30001, "2026-02-02T09:00:00Z")
    insert_charge(store, 1, "damage", 5000, "2026-02-09T09:00:00Z")
    insert_charge(store, 1, "damage", -1000, "2026-02-10T09:00:00Z")
    insert_charge(store, 1, "rental", 888888, "2026-03-01T00:00:00Z")  # excluded

    insert_returned_rental(
        store,
        2,
        customer,
        [gen2],
        checked_out_at="2026-02-02T09:00:00Z",
        due_at="2026-02-04T09:00:00Z",
        deposit_held_cents=50000,
    )
    insert_charge(store, 2, "rental", 20000, "2026-02-02T09:00:00Z")

    # A rental with no lines: its charge is unattributed, not dropped.
    insert_returned_rental(
        store,
        3,
        customer,
        [],
        checked_out_at="2026-02-05T09:00:00Z",
        due_at="2026-02-06T09:00:00Z",
        deposit_held_cents=0,
    )
    insert_charge(store, 3, "other", 777, "2026-02-05T09:00:00Z")
    insert_payment(store, customer, 1, "writeoff", 2000, "2026-02-20T09:00:00Z")
    insert_payment(store, customer, 1, "deposit", 50000, "2026-02-02T09:00:00Z")

    insert_maintenance_order(
        store, gen1, "2026-02-05T09:00:00Z", "done", 7000, ends_at="2026-02-07T09:00:00Z"
    )
    insert_maintenance_order(
        store, gen2, "2026-02-05T09:00:00Z", "scheduled", 999, ends_at="2026-02-06T09:00:00Z"
    )
    insert_maintenance_order(
        store, drill, "2026-02-10T09:00:00Z", "done", 3000, ends_at="2026-02-11T09:00:00Z"
    )
    # Done, but starting before the window: recognised in January.
    insert_maintenance_order(
        store, gen1, "2026-01-31T09:00:00Z", "done", 555, ends_at="2026-02-01T09:00:00Z"
    )
    return store


def _by_code(report: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {row["category_code"]: row for row in report["categories"]}


def test_exact_figures_and_ranking(world: Store) -> None:
    report = category_profitability.category_profitability_report(world, START, END)
    assert report["starts_at"] == "2026-02-01T00:00:00Z"
    assert report["ends_at"] == "2026-03-01T00:00:00Z"
    assert report["window_days"] == 28.0
    assert report["life_years"] == 10
    assert report["truncated"] is False
    assert [(row["rank"], row["category_code"]) for row in report["categories"]] == [
        (1, "TOOL"),
        (2, "EMPTY"),
        (3, "unattributed"),
        (4, "POWER"),
    ]
    rows = _by_code(report)

    power = rows["POWER"]
    assert power["asset_count"] == 2
    assert power["charge_count"] == 4
    assert power["rental_count"] == 2
    assert power["gross_revenue_cents"] == 37501
    assert power["credits_cents"] == 500
    assert power["net_revenue_cents"] == 37001
    assert power["by_kind_cents"]["rental"] == 35001
    assert power["by_kind_cents"]["damage"] == 2000
    assert power["maintenance_cents"] == 7000
    assert power["maintenance_orders"] == 1
    assert power["downtime_days"] == 2.0
    assert power["depreciation_cents"] == 42000
    assert power["writeoff_cents"] == 0
    assert power["direct_cost_cents"] == 49000
    assert power["profit_cents"] == -11999
    assert power["margin_percent"] == -32.43
    assert power["band"] == "loss_making"
    assert power["capital_cents"] == 5475000
    assert power["weighted_capital_cents"] == 5475000
    assert power["annualised_return_on_capital_percent"] == -2.86
    assert power["exposure_days"] == 56.0
    assert power["booked_days"] == 9.0
    assert power["utilisation_percent"] == 16.07
    assert power["net_revenue_per_available_day_cents"] == 660.73
    assert power["profit_per_booked_day_cents"] == -1333.22
    assert power["net_share_percent"] == 67.55
    assert power["capital_share_percent"] == 88.24
    assert power["profit_share_percent"] is None  # fleet profit is negative
    assert power["reasons"] == ["loss_making", "depreciation_heavy", "low_utilisation"]

    tool = rows["TOOL"]
    assert tool["asset_count"] == 1  # retired SAW-1 excluded
    assert tool["gross_revenue_cents"] == 17500
    assert tool["net_revenue_cents"] == 17000
    assert tool["maintenance_cents"] == 3000
    assert tool["depreciation_cents"] == 5600
    assert tool["profit_cents"] == 8400
    assert tool["margin_percent"] == 49.41
    assert tool["band"] == "strong"
    assert tool["capital_cents"] == 730000
    assert tool["annualised_return_on_capital_percent"] == 15.0
    assert tool["utilisation_percent"] == 25.0
    assert tool["net_share_percent"] == 31.03
    assert tool["reasons"] == []

    empty = rows["EMPTY"]
    assert empty["profit_cents"] == 0
    assert empty["margin_percent"] is None
    assert empty["band"] == "no_revenue"
    assert empty["annualised_return_on_capital_percent"] is None
    assert empty["reasons"] == []

    unattributed = rows["unattributed"]
    assert unattributed["net_revenue_cents"] == 777
    assert unattributed["writeoff_cents"] == 2000
    assert unattributed["profit_cents"] == -1223
    assert unattributed["margin_percent"] == -157.4
    assert unattributed["reasons"] == ["loss_making", "writeoffs_unattributed"]


def test_totals_reconcile(world: Store) -> None:
    report = category_profitability.category_profitability_report(world, START, END)
    totals = report["totals"]
    assert totals["category_count"] == 3
    assert totals["asset_count"] == 3
    assert totals["charge_count"] == 5
    assert totals["rental_count"] == 3
    assert totals["gross_revenue_cents"] == 55778
    assert totals["credits_cents"] == 1000
    assert totals["net_revenue_cents"] == 54778
    assert totals["maintenance_cents"] == 10000
    assert totals["depreciation_cents"] == 47600
    assert totals["writeoff_cents"] == 2000
    assert totals["writeoff_count"] == 1
    assert totals["profit_cents"] == -4822
    assert totals["margin_percent"] == -8.8
    assert totals["band"] == "loss_making"
    assert totals["capital_cents"] == 6205000
    assert totals["annualised_return_on_capital_percent"] == -1.01
    assert totals["exposure_days"] == 84.0
    assert totals["booked_days"] == 16.0
    assert totals["utilisation_percent"] == 19.05
    assert totals["profitable_category_count"] == 1
    assert totals["loss_making_category_count"] == 1
    assert totals["retired_lost_count"] == 1
    assert totals["retired_lost_cents"] == 365000
    assert totals["not_in_service_count"] == 1
    # Rows sum to totals; revenue agrees with the breakdown underneath.
    for key in ("net_revenue_cents", "maintenance_cents", "depreciation_cents", "profit_cents"):
        assert sum(row[key] for row in report["categories"]) == totals[key]
    breakdown = revenue_by_category.revenue_breakdown(world, START, END)
    assert breakdown["totals"]["total_cents"] == totals["net_revenue_cents"]
    assert breakdown["totals"]["gross_cents"] == totals["gross_revenue_cents"]


def test_single_limit_and_rows(world: Store) -> None:
    single = category_profitability.category_profitability(world, "POWER", START, END)
    assert single["rank"] == 4
    assert single["profit_cents"] == -11999
    assert single["fleet_profit_cents"] == -4822
    assert single["fleet_margin_percent"] == -8.8
    with raises_code(NotFoundError, "category_not_found"):
        category_profitability.category_profitability(world, "NOPE-1", START, END)

    limited = category_profitability.category_profitability_report(world, START, END, limit=2)
    assert [row["category_code"] for row in limited["categories"]] == ["TOOL", "EMPTY"]
    assert limited["truncated"] is True
    assert limited["totals"]["profit_cents"] == -4822

    report = category_profitability.category_profitability_report(world, START, END)
    rows = category_profitability.category_profitability_rows(report)
    assert [row["category_code"] for row in rows] == [
        "TOOL",
        "EMPTY",
        "unattributed",
        "POWER",
    ]
    with raises_code(ValidationError, "bad_report"):
        category_profitability.category_profitability_rows({"categories": "nope"})
    with raises_code(ValidationError, "bad_report"):
        category_profitability.category_profitability_rows({})


def test_mid_window_asset_exposure_is_weighted(store: Store) -> None:
    depot = insert_depot(store, "NORTH")
    category = insert_category(store, "POWER")
    asset = insert_asset(store, "GEN-1", depot, category, replacement_cents=3650000)
    store.connection.execute(
        "UPDATE assets SET created_at = '2026-02-15T00:00:00Z' WHERE id = ?", (asset,)
    )
    report = category_profitability.category_profitability_report(store, START, END)
    row = report["categories"][0]
    assert row["exposure_days"] == 14.0
    assert row["depreciation_cents"] == 14000
    assert row["capital_cents"] == 3650000
    assert row["weighted_capital_cents"] == 1825000
    assert row["profit_cents"] == -14000
    assert row["annualised_return_on_capital_percent"] == -10.0
    assert row["reasons"] == ["loss_making", "idle_capital"]


def test_offset_text_and_read_only(world: Store) -> None:
    before = world.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert before is not None
    report = category_profitability.category_profitability_report(
        world, "2026-02-01T02:00:00+02:00", "2026-03-01T02:00:00+02:00"
    )
    assert report["totals"]["profit_cents"] == -4822
    after = world.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert after is not None
    assert after["n"] == before["n"]


def test_empty_store(store: Store) -> None:
    report = category_profitability.category_profitability_report(store, START, END)
    assert report["categories"] == []
    assert report["totals"]["profit_cents"] == 0
    assert report["totals"]["margin_percent"] is None


def test_validation(world: Store) -> None:
    report = category_profitability.category_profitability_report
    with raises_code(ValidationError, "bad_window"):
        report(world, END, START)
    with raises_code(ValidationError, "bad_window"):
        report(world, START, START)
    with raises_code(ValidationError, "bad_window"):
        report(world, START, START + timedelta(days=3661))
    with raises_code(ValidationError, "bad_time"):
        report(world, "2026-02-01T00:00:00.500Z", END)
    with raises_code(ValidationError, "bad_time"):
        report(world, datetime(2026, 2, 1), END)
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
        category_profitability.category_profitability(world, "not a code", START, END)
