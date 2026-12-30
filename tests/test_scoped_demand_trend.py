"""Category and depot demand trend over calendar months, exact.

One parametrized suite per scope; the seeded world and every expected
number are the ones the two single-scope suites asserted.
"""

from __future__ import annotations

from typing import Any

import pytest

from conftest import (
    assert_demand_partial_insufficient,
    assert_entry_month_sums,
    assert_month_fields,
    assert_trend_limit_bounds,
    assert_trend_validation_and_offset,
    audit_count,
    entry_codes,
    insert_asset,
    insert_category,
    insert_customer,
    insert_depot,
)
from kitward.category_demand_trend import (
    category_demand_trend,
    category_demand_trend_report,
    category_demand_trend_rows,
)
from kitward.depot_demand_trend import (
    depot_demand_trend,
    depot_demand_trend_report,
    depot_demand_trend_rows,
)
from kitward.store import Store
from scoped_trend_seeders import scoped_direction_counts, seed_scoped_demand_world
from trend_seeders import (
    assert_trend_rows_refuse_foreign,
    assert_trend_unknown,
    scoped,
    trend_scopes,
)

DAY = 86400
START = "2026-01-01T00:00:00Z"
END = "2026-07-01T00:00:00Z"
MONTH_DAYS = (31, 28, 31, 30, 31, 30)

SCOPES = trend_scopes(
    (category_demand_trend_report, category_demand_trend, category_demand_trend_rows),
    (depot_demand_trend_report, depot_demand_trend, depot_demand_trend_rows),
)


@pytest.fixture(params=["category", "depot"])
def scope(request: pytest.FixtureRequest) -> dict[str, Any]:
    return SCOPES[request.param]


def _by_code(rows: list[dict[str, Any]], scope: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {str(row[scope["code"]]): row for row in rows}


def seed_world(store: Store, scope: dict[str, Any]) -> None:
    seed_scoped_demand_world(store, scope["name"])


def test_trend_exact(store: Store, scope: dict[str, Any]) -> None:
    seed_world(store, scope)
    before = audit_count(store)
    report = scope["report"](store, START, END)
    assert audit_count(store) == before  # read-only proof
    assert report["totals"] == scoped(
        scope,
        {
            "demand_seconds": 84 * DAY,
            "demand_asset_days": 84.0,
            "months_touched": 6,
            "complete_months": 6,
            scope["entries"]: 3,
            "categories_with_demand": 2,
            "fleet_direction": "stable",
            "fleet_slope_rate_per_month": -0.0016,
            "fleet_slope_percent_of_mean": -0.34,
            "direction_counts": scoped_direction_counts("no_demand"),
            "fastest_growing_category": "POWER",
            "steepest_declining_category": "LIFT",
        },
        {
            "demand_seconds": 84 * DAY,
            "demand_asset_days": 84.0,
            "months_touched": 6,
            "complete_months": 6,
            scope["entries"]: 4,
            "active_depots": 3,
            "depots_with_demand": 2,
            "fleet_direction": "stable",
            "fleet_slope_rate_per_month": -0.0016,
            "fleet_slope_percent_of_mean": -0.34,
            "direction_counts": scoped_direction_counts("no_demand", 2),
            "fastest_growing_depot": "NORTH",
            "steepest_declining_depot": "SOUTH",
        },
    )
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

    entries = _by_code(report[scope["entries"]], scope)
    if scope["name"] == "category":
        # Equal totals rank by code, so LIFT precedes POWER.
        assert entry_codes(report, scope["entries"], scope["code"]) == ["LIFT", "POWER", "EMPTY"]
        first = entries["POWER"]
        assert first["rank"] == 2
    else:
        # Equal totals rank by code, so NORTH precedes SOUTH.
        assert entry_codes(report, scope["entries"], scope["code"]) == [
            "NORTH",
            "SOUTH",
            "EAST",
            "WEST",
        ]
        first = entries["NORTH"]
        assert first["rank"] == 1
        assert first["active"] is True
        assert first["fleet_assets"] == 1
        assert first["rentable_assets"] == 1
        assert first["demand_per_rentable_asset_days"] == 42.0
    assert first["demand_seconds"] == 42 * DAY
    assert first["demand_asset_days"] == 42.0
    assert first["share_percent"] == 50.0
    assert first["reservations"] == 6
    assert first["mean_rate"] == 0.232  # 42/181
    assert first["slope_rate_per_month"] == 0.0654
    assert first["intercept_rate"] == 0.0681
    assert first["slope_percent_of_mean"] == 28.19
    assert first["direction"] == "strong_growth"
    assert first["active_months"] == 6
    assert first["longest_active_streak"] == 6
    assert first["longest_silent_streak"] == 0
    assert first["first_half_rate"] == 0.1333  # 12/90
    assert first["second_half_rate"] == 0.3297  # 30/91
    assert first["half_rate_change_percent"] == 147.25
    assert first["first_half_share_percent"] == 28.57  # 12/42
    assert first["second_half_share_percent"] == 71.43  # 30/42
    assert first["share_shift_points"] == 42.86
    assert first["recent_momentum_percent"] == 147.25
    assert first["volatility_rate"] == 0.1119
    assert first["coefficient_of_variation_percent"] == 48.29
    assert first["peak_month"] == "2026-06"
    assert first["peak_rate"] == 0.4  # 12/30
    assert first["trough_month"] == "2026-01"
    assert first["trough_rate"] == 0.0645  # 2/31
    assert first["reasons"] == ["demand_growing", "share_gaining", "recent_surge"]
    assert [month["demand_seconds"] for month in first["months"]] == [
        d * DAY for d in (2, 4, 6, 8, 10, 12)
    ]
    assert first["months"][0]["share_percent"] == 14.29  # 2/14
    assert first["months"][5]["share_percent"] == 85.71  # 12/14
    assert [month["reservations"] for month in first["months"]] == [1] * 6
    if scope["name"] == "category":
        lift = entries["LIFT"]
        assert lift["rank"] == 1
        assert lift["demand_seconds"] == 42 * DAY
        assert lift["slope_rate_per_month"] == -0.067
        assert lift["intercept_rate"] == 0.4005
        assert lift["slope_percent_of_mean"] == -28.87
        assert lift["direction"] == "strong_decline"
        assert lift["first_half_rate"] == 0.3333  # 30/90
        assert lift["second_half_rate"] == 0.1319  # 12/91
        assert lift["half_rate_change_percent"] == -60.44
        assert lift["share_shift_points"] == -42.86
        assert lift["recent_momentum_percent"] == -60.44
        assert lift["volatility_rate"] == 0.115
        assert lift["coefficient_of_variation_percent"] == 49.36
        assert lift["peak_month"] == "2026-01"
        assert lift["peak_rate"] == 0.3871  # 12/31
        assert lift["trough_month"] == "2026-06"
        assert lift["trough_rate"] == 0.0667  # 2/30
        assert lift["reasons"] == ["demand_declining", "share_losing", "recent_drop"]

        empty = entries["EMPTY"]
        assert empty["rank"] == 3
        assert empty["demand_seconds"] == 0
        assert empty["share_percent"] == 0.0
        assert empty["direction"] == "no_demand"
        assert empty["slope_rate_per_month"] == 0.0
        assert empty["slope_percent_of_mean"] is None
        assert empty["half_rate_change_percent"] is None
        assert empty["recent_momentum_percent"] is None
        assert empty["coefficient_of_variation_percent"] is None
        assert empty["peak_month"] is None
        assert empty["reasons"] == ["no_demand"]
        # Category months reconcile to the fleet month and the total.
        assert_entry_month_sums(entries, "demand_seconds", 14 * DAY)
    else:
        second = entries["SOUTH"]
        assert second["rank"] == 2
        assert second["demand_seconds"] == 42 * DAY
        assert second["demand_per_rentable_asset_days"] == 42.0
        assert second["slope_rate_per_month"] == -0.067
        assert second["intercept_rate"] == 0.4005
        assert second["slope_percent_of_mean"] == -28.87
        assert second["direction"] == "strong_decline"
        assert second["first_half_rate"] == 0.3333  # 30/90
        assert second["second_half_rate"] == 0.1319  # 12/91
        assert second["half_rate_change_percent"] == -60.44
        assert second["share_shift_points"] == -42.86
        assert second["recent_momentum_percent"] == -60.44
        assert second["volatility_rate"] == 0.115
        assert second["coefficient_of_variation_percent"] == 49.36
        assert second["peak_month"] == "2026-01"
        assert second["peak_rate"] == 0.3871  # 12/31
        assert second["trough_month"] == "2026-06"
        assert second["trough_rate"] == 0.0667  # 2/30
        assert second["reasons"] == ["demand_declining", "share_losing", "recent_drop"]

        east = entries["EAST"]
        assert east["rank"] == 3
        assert east["active"] is False
        assert east["fleet_assets"] == 0
        assert east["rentable_assets"] == 0
        assert east["demand_per_rentable_asset_days"] is None
        assert east["demand_seconds"] == 0
        assert east["share_percent"] == 0.0
        assert east["direction"] == "no_demand"
        assert east["slope_rate_per_month"] == 0.0
        assert east["slope_percent_of_mean"] is None
        assert east["half_rate_change_percent"] is None
        assert east["recent_momentum_percent"] is None
        assert east["coefficient_of_variation_percent"] is None
        assert east["peak_month"] is None
        assert east["reasons"] == ["inactive_depot", "no_demand", "no_rentable_assets"]

        west = entries["WEST"]
        assert west["rank"] == 4
        assert west["active"] is True
        assert west["fleet_assets"] == 1  # the retired asset still homes here
        assert west["rentable_assets"] == 0
        assert west["demand_per_rentable_asset_days"] is None
        assert west["direction"] == "no_demand"
        assert west["reasons"] == ["no_demand", "no_rentable_assets"]
        # Depot months reconcile to the fleet month and the total.
        assert_entry_month_sums(entries, "demand_seconds", 14 * DAY)
    assert sum(entry["demand_seconds"] for entry in entries.values()) == 84 * DAY


def test_scoped_filter_limit_and_single(store: Store, scope: dict[str, Any]) -> None:
    seed_world(store, scope)
    if scope["name"] == "category":
        north = scope["report"](store, START, END, depot_code="NORTH")
        assert north[scope["cross_code"]] == "NORTH"
        assert north["totals"]["demand_seconds"] == 42 * DAY
        assert north["totals"]["fastest_growing_category"] == "POWER"
        entries = _by_code(north[scope["entries"]], scope)
        assert entries["POWER"]["share_percent"] == 100.0
        assert entries["POWER"]["share_shift_points"] == 0.0
        assert entries["LIFT"]["direction"] == "no_demand"
        assert entries["LIFT"]["demand_seconds"] == 0
    else:
        power = scope["report"](store, START, END, category_code="POWER")
        assert power[scope["cross_code"]] == "POWER"
        assert power["totals"]["demand_seconds"] == 42 * DAY
        assert power["totals"]["fastest_growing_depot"] == "NORTH"
        entries = _by_code(power[scope["entries"]], scope)
        assert entries["NORTH"]["share_percent"] == 100.0
        assert entries["NORTH"]["share_shift_points"] == 0.0
        assert entries["SOUTH"]["direction"] == "no_demand"
        assert entries["SOUTH"]["demand_seconds"] == 0

    limited = scope["report"](store, START, END, limit=1)
    assert [entry[scope["code"]] for entry in limited[scope["entries"]]] == scoped(
        scope, ["LIFT"], ["NORTH"]
    )
    assert limited["totals"]["demand_seconds"] == 84 * DAY
    assert limited["totals"][scope["entries"]] == scoped(scope, 3, 4)
    single = scope["trend"](store, scoped(scope, "POWER", "NORTH"), START, END)
    assert single["rank"] == scoped(scope, 2, 1)
    assert single["direction"] == "strong_growth"
    assert single["fleet_demand_seconds"] == 84 * DAY
    quiet = scope["trend"](store, scoped(scope, "EMPTY", "EAST"), START, END)
    assert quiet["direction"] == "no_demand"
    if scope["name"] == "category":
        assert_trend_unknown(
            store,
            START,
            END,
            "NOPE",
            single=scope["trend"],
            entity=scope["singular"],
            report=scope["report"],
            filters=("depot",),
        )
    else:
        assert quiet["active"] is False
        assert_trend_unknown(
            store,
            START,
            END,
            "NOPE",
            single=scope["trend"],
            entity=scope["singular"],
            report=scope["report"],
            filters=("category",),
        )

    rows = scope["rows"](scope["report"](store, START, END))
    assert len(rows) == scoped(scope, 18, 24)
    assert rows[0] == scoped(
        scope,
        {
            scope["code"]: "LIFT",
            "rank": 1,
            "direction": "strong_decline",
            "label": "2026-01",
            "demand_seconds": 12 * DAY,
            "demand_asset_days": 12.0,
            "rate": 0.3871,
            "share_percent": 85.71,
            "reservations": 1,
        },
        {
            scope["code"]: "NORTH",
            "rank": 1,
            "direction": "strong_growth",
            "label": "2026-01",
            "demand_seconds": 2 * DAY,
            "demand_asset_days": 2.0,
            "rate": 0.0645,
            "share_percent": 14.29,
            "reservations": 1,
        },
    )
    assert sum(row["demand_seconds"] for row in rows) == 84 * DAY
    assert_trend_rows_refuse_foreign(scope["rows"], scope["entries"], scope["code"])


def test_partial_months_and_insufficient_data(store: Store, scope: dict[str, Any]) -> None:
    depot = insert_depot(store, "NORTH")
    category = insert_category(store, "POWER")
    customer = insert_customer(store, "CUST-1")
    gen = insert_asset(store, "GEN-1", depot, category)
    assert_demand_partial_insufficient(scope["report"], store, customer, gen, scope["entries"])


def test_empty_store(store: Store, scope: dict[str, Any]) -> None:
    report = scope["report"](store, START, "2026-04-01T00:00:00Z")
    assert report[scope["entries"]] == []
    assert report["totals"]["demand_seconds"] == 0
    assert report["totals"]["months_touched"] == 3
    assert report["totals"]["fleet_direction"] == "no_demand"
    assert report["totals"][f"fastest_growing_{scope['name']}"] is None
    assert report["totals"][f"steepest_declining_{scope['name']}"] is None
    assert scope["rows"](report) == []


def test_validation(store: Store, scope: dict[str, Any]) -> None:
    seed_world(store, scope)
    assert_trend_validation_and_offset(scope["report"], store, START, END)


@pytest.mark.parametrize(
    "scope,limit",
    [
        (SCOPES["category"], 1),
        (SCOPES["category"], 2),
        (SCOPES["category"], 3),
        (SCOPES["depot"], 1),
        (SCOPES["depot"], 2),
        (SCOPES["depot"], 4),
    ],
)
def test_limit_bounds(store: Store, scope: dict[str, Any], limit: int) -> None:
    seed_world(store, scope)
    assert_trend_limit_bounds(
        scope["report"], store, START, END, scope["entries"], limit, limit, demand_seconds=84 * DAY
    )
