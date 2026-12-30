"""Asset demand trend over calendar months, exact."""

from __future__ import annotations

from datetime import timezone
from typing import Any

import pytest

from conftest import TREND_JUL_END_TEXT as END
from conftest import TREND_START_TEXT as START
from conftest import (
    assert_demand_partial_insufficient,
    assert_empty_trend,
    assert_entry_month_sums,
    assert_month_fields,
    assert_rows_sum,
    assert_trend_limit_bounds,
    assert_trend_rows_refuse_foreign,
    assert_trend_validation_and_offset,
    assert_unknown_trend_filters,
    audit_count,
    direction_counts,
    insert_reservation,
    raises_code,
    seed_demand_reservations,
    seed_trend_registry,
    trend_world,
)
from kitward.asset_demand_trend import (
    asset_demand_trend,
    asset_demand_trend_report,
    asset_demand_trend_rows,
)
from kitward.errors import NotFoundError
from kitward.store import Store

UTC = timezone.utc
DAY = 86400
MONTH_DAYS = (31, 28, 31, 30, 31, 30)


def seed_world(store: Store) -> None:
    """Jan-Jun 2026: GEN-1 2..12 demand days, SAW-1 12..2, IDLE-1 none."""
    ids = seed_trend_registry(
        store,
        ("NORTH", "SOUTH"),
        ("POWER", "LIFT"),
        ("CUST-1",),
        (("GEN-1", "NORTH", "POWER"), ("SAW-1", "SOUTH", "LIFT"), ("IDLE-1", "NORTH", "POWER")),
    )
    _north, _power, customer, gen, saw = (
        ids["NORTH"],
        ids["POWER"],
        ids["CUST-1"],
        ids["GEN-1"],
        ids["SAW-1"],
    )
    seed_demand_reservations(store, customer, gen, customer, saw)


world = trend_world(seed_world)


def by_code(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {str(row["asset_code"]): row for row in rows}


def test_trend_exact(world: Store) -> None:
    before = audit_count(world)
    report = asset_demand_trend_report(world, START, END)
    assert audit_count(world) == before  # read-only proof
    assert report["depot_code"] is None
    assert report["category_code"] is None
    assert report["totals"] == {
        "demand_seconds": 84 * DAY,
        "demand_asset_days": 84.0,
        "months_touched": 6,
        "complete_months": 6,
        "assets": 3,
        "assets_with_demand": 2,
        "overbooked_assets": 0,
        "fleet_direction": "stable",
        "fleet_slope_rate_per_month": -0.0016,
        "fleet_slope_percent_of_mean": -0.34,
        "direction_counts": direction_counts(
            strong_growth=1,
            growing=0,
            stable=0,
            declining=0,
            strong_decline=1,
            insufficient_data=0,
            no_demand=1,
        ),
        "fastest_growing_asset": "GEN-1",
        "steepest_declining_asset": "SAW-1",
    }
    months = report["months"]
    assert_month_fields(
        months, label=["2026-01", "2026-02", "2026-03", "2026-04", "2026-05", "2026-06"]
    )
    assert [month["exposure_seconds"] for month in months] == [d * DAY for d in MONTH_DAYS]
    assert all(month["complete"] for month in months)
    assert [month["demand_seconds"] for month in months] == [14 * DAY] * 6
    assert [month["reservations"] for month in months] == [2] * 6
    assert months[0]["name"] == "January"
    assert months[0]["rate"] == 0.4516  # 14/31
    assert months[1]["rate"] == 0.5  # 14/28

    entries = by_code(report["assets"])
    # Equal totals rank by code, so GEN-1 precedes SAW-1.
    assert [entry["asset_code"] for entry in report["assets"]] == ["GEN-1", "SAW-1", "IDLE-1"]
    gen = entries["GEN-1"]
    assert gen["rank"] == 1
    assert gen["depot_code"] == "NORTH"
    assert gen["category_code"] == "POWER"
    assert gen["status"] == "available"
    assert gen["demand_seconds"] == 42 * DAY
    assert gen["demand_asset_days"] == 42.0
    assert gen["share_percent"] == 50.0
    assert gen["reservations"] == 6
    assert gen["overbooked_months"] == 0
    assert gen["mean_rate"] == 0.232  # 42/181
    assert gen["slope_rate_per_month"] == 0.0654
    assert gen["intercept_rate"] == 0.0681
    assert gen["slope_percent_of_mean"] == 28.19
    assert gen["direction"] == "strong_growth"
    assert gen["active_months"] == 6
    assert gen["longest_active_streak"] == 6
    assert gen["longest_silent_streak"] == 0
    assert gen["first_half_rate"] == 0.1333  # 12/90
    assert gen["second_half_rate"] == 0.3297  # 30/91
    assert gen["half_rate_change_percent"] == 147.25
    assert gen["first_half_share_percent"] == 28.57  # 12/42
    assert gen["second_half_share_percent"] == 71.43  # 30/42
    assert gen["share_shift_points"] == 42.86
    assert gen["recent_momentum_percent"] == 147.25
    assert gen["volatility_rate"] == 0.1119
    assert gen["coefficient_of_variation_percent"] == 48.29
    assert gen["peak_month"] == "2026-06"
    assert gen["peak_rate"] == 0.4  # 12/30
    assert gen["trough_month"] == "2026-01"
    assert gen["trough_rate"] == 0.0645  # 2/31
    assert gen["reasons"] == ["demand_growing", "share_gaining", "recent_surge"]
    assert [month["demand_seconds"] for month in gen["months"]] == [
        d * DAY for d in (2, 4, 6, 8, 10, 12)
    ]
    assert gen["months"][0]["share_percent"] == 14.29  # 2/14
    assert gen["months"][5]["share_percent"] == 85.71  # 12/14
    assert [month["reservations"] for month in gen["months"]] == [1] * 6
    assert not any(month["overbooked"] for month in gen["months"])

    saw = entries["SAW-1"]
    assert saw["rank"] == 2
    assert saw["depot_code"] == "SOUTH"
    assert saw["category_code"] == "LIFT"
    assert saw["demand_seconds"] == 42 * DAY
    assert saw["slope_rate_per_month"] == -0.067
    assert saw["intercept_rate"] == 0.4005
    assert saw["slope_percent_of_mean"] == -28.87
    assert saw["direction"] == "strong_decline"
    assert saw["first_half_rate"] == 0.3333  # 30/90
    assert saw["second_half_rate"] == 0.1319  # 12/91
    assert saw["half_rate_change_percent"] == -60.44
    assert saw["share_shift_points"] == -42.86
    assert saw["recent_momentum_percent"] == -60.44
    assert saw["volatility_rate"] == 0.115
    assert saw["coefficient_of_variation_percent"] == 49.36
    assert saw["peak_month"] == "2026-01"
    assert saw["peak_rate"] == 0.3871  # 12/31
    assert saw["trough_month"] == "2026-06"
    assert saw["trough_rate"] == 0.0667  # 2/30
    assert saw["reasons"] == ["demand_declining", "share_losing", "recent_drop"]

    idle = entries["IDLE-1"]
    assert idle["rank"] == 3
    assert idle["demand_seconds"] == 0
    assert idle["share_percent"] == 0.0
    assert idle["direction"] == "no_demand"
    assert idle["slope_rate_per_month"] == 0.0
    assert idle["slope_percent_of_mean"] is None
    assert idle["half_rate_change_percent"] is None
    assert idle["recent_momentum_percent"] is None
    assert idle["coefficient_of_variation_percent"] is None
    assert idle["peak_month"] is None
    assert idle["reasons"] == ["no_demand"]
    # Asset months reconcile to the fleet month and the total.
    assert_entry_month_sums(entries, "demand_seconds", 14 * DAY)
    assert sum(entry["demand_seconds"] for entry in entries.values()) == 84 * DAY


def test_filters_limit_and_single(world: Store) -> None:
    north = asset_demand_trend_report(world, START, END, depot_code="NORTH")
    assert north["depot_code"] == "NORTH"
    assert north["totals"]["demand_seconds"] == 42 * DAY
    assert north["totals"]["assets"] == 2
    assert north["totals"]["fastest_growing_asset"] == "GEN-1"
    entries = by_code(north["assets"])
    assert set(entries) == {"GEN-1", "IDLE-1"}
    assert entries["GEN-1"]["share_percent"] == 100.0
    assert entries["GEN-1"]["share_shift_points"] == 0.0

    power = asset_demand_trend_report(world, START, END, category_code="POWER")
    assert power["category_code"] == "POWER"
    assert power["totals"]["demand_seconds"] == 42 * DAY
    assert [entry["asset_code"] for entry in power["assets"]] == ["GEN-1", "IDLE-1"]

    both = asset_demand_trend_report(world, START, END, depot_code="SOUTH", category_code="POWER")
    assert both["assets"] == []
    assert both["totals"]["demand_seconds"] == 0
    assert both["totals"]["fleet_direction"] == "no_demand"

    limited = asset_demand_trend_report(world, START, END, limit=1)
    assert [entry["asset_code"] for entry in limited["assets"]] == ["GEN-1"]
    assert limited["totals"]["demand_seconds"] == 84 * DAY
    assert limited["totals"]["assets"] == 3

    single = asset_demand_trend(world, "SAW-1", START, END)
    assert single["rank"] == 2
    assert single["direction"] == "strong_decline"
    assert single["fleet_demand_seconds"] == 84 * DAY
    quiet = asset_demand_trend(world, "IDLE-1", START, END)
    assert quiet["direction"] == "no_demand"
    with raises_code(NotFoundError, "asset_not_found"):
        asset_demand_trend(world, "NOPE", START, END)
    assert_unknown_trend_filters(asset_demand_trend_report, world, START, END, "depot", "category")

    rows = asset_demand_trend_rows(asset_demand_trend_report(world, START, END))
    assert len(rows) == 18  # three assets by six months
    assert rows[0] == {
        "asset_code": "GEN-1",
        "depot_code": "NORTH",
        "category_code": "POWER",
        "status": "available",
        "rank": 1,
        "direction": "strong_growth",
        "label": "2026-01",
        "demand_seconds": 2 * DAY,
        "demand_asset_days": 2.0,
        "rate": 0.0645,
        "share_percent": 14.29,
        "reservations": 1,
        "overbooked": False,
    }
    assert_rows_sum(rows, "demand_seconds", 84 * DAY)
    assert_trend_rows_refuse_foreign(asset_demand_trend_rows, "assets", "asset_code", "X")


def test_overbooked_and_retired(store: Store) -> None:
    ids = seed_trend_registry(
        store, ("NORTH",), ("POWER",), ("CUST-1",), (("OLD-1", "NORTH", "POWER", "retired"),)
    )
    _depot, _category, customer, old = ids["NORTH"], ids["POWER"], ids["CUST-1"], ids["OLD-1"]
    # Two overlapping 20-day lines in January: gross demand is 40 days,
    # more than the month holds. Overlaps both count, never capped.
    for _ in range(2):
        insert_reservation(
            store,
            customer,
            [(old, 10000)],
            starts_at="2026-01-01T00:00:00Z",
            ends_at="2026-01-21T00:00:00Z",
            quoted_cents=200000,
        )
    report = asset_demand_trend_report(store, START, "2026-04-01T00:00:00Z")
    assert report["totals"]["demand_seconds"] == 40 * DAY
    assert report["totals"]["overbooked_assets"] == 1
    entry = report["assets"][0]
    assert entry["status"] == "retired"
    assert entry["demand_seconds"] == 40 * DAY
    assert entry["reservations"] == 2
    assert entry["overbooked_months"] == 1
    assert entry["months"][0]["demand_seconds"] == 40 * DAY
    assert entry["months"][0]["rate"] == 1.2903  # 40/31, above a full month
    assert entry["months"][0]["overbooked"] is True
    assert entry["months"][1]["overbooked"] is False
    assert entry["mean_rate"] == 0.4444  # 40/90
    assert entry["slope_rate_per_month"] == -0.6452
    assert entry["direction"] == "strong_decline"
    assert entry["reasons"] == ["demand_declining", "volatile", "sparse", "overbooked", "retired"]


def test_partial_months_and_insufficient_data(store: Store) -> None:
    ids = seed_trend_registry(
        store, ("NORTH",), ("POWER",), ("CUST-1",), (("GEN-1", "NORTH", "POWER"),)
    )
    customer, gen = ids["CUST-1"], ids["GEN-1"]
    assert_demand_partial_insufficient(asset_demand_trend_report, store, customer, gen, "assets")


def test_empty_store(store: Store) -> None:
    report = assert_empty_trend(
        asset_demand_trend_report,
        store,
        START,
        "2026-04-01T00:00:00Z",
        "assets",
        demand_seconds=0,
        months_touched=3,
        fleet_direction="no_demand",
        fastest_growing_asset=None,
        steepest_declining_asset=None,
    )
    assert asset_demand_trend_rows(report) == []


def test_validation(world: Store) -> None:
    assert_trend_validation_and_offset(asset_demand_trend_report, world, START, END)


@pytest.mark.parametrize("limit", [1, 2, 3])
def test_limit_bounds(world: Store, limit: int) -> None:
    assert_trend_limit_bounds(
        asset_demand_trend_report,
        world,
        START,
        END,
        "assets",
        limit,
        limit,
        demand_seconds=84 * DAY,
    )
