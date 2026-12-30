"""Category and depot maintenance trend over calendar months, exact.

One parametrized suite per scope; the seeded world and every expected
number are the ones the two single-scope suites asserted.
"""

from __future__ import annotations

from typing import Any

import pytest

from conftest import (
    OffsetlessTz,
    assert_count_values,
    assert_empty_trend,
    assert_fields,
    assert_month_fields,
    assert_partial_offset_totals,
    assert_trend_filter_limit_refusals,
    audit_count,
    insert_asset,
    insert_category,
    insert_depot,
    insert_maintenance_order,
    raises_code,
    trend_bad_windows,
)
from kitward.category_maintenance_trend import (
    category_maintenance_trend,
    category_maintenance_trend_report,
    category_maintenance_trend_rows,
)
from kitward.depot_maintenance_trend import (
    depot_maintenance_trend,
    depot_maintenance_trend_report,
    depot_maintenance_trend_rows,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store
from scoped_trend_seeders import seed_scoped_maintenance_world
from trend_seeders import assert_trend_rows_refuse_foreign, scoped, trend_scopes

START = "2026-01-01T00:00:00Z"
END = "2026-07-01T00:00:00Z"
POWER_DONE = (0, 0, 1, 1, 2, 2)
TOOL_DONE = (2, 2, 1, 1, 0, 0)
NORTH_DONE = (0, 0, 1, 1, 2, 2)
SOUTH_DONE = (2, 2, 1, 1, 0, 0)

SCOPES = trend_scopes(
    (
        category_maintenance_trend_report,
        category_maintenance_trend,
        category_maintenance_trend_rows,
    ),
    (depot_maintenance_trend_report, depot_maintenance_trend, depot_maintenance_trend_rows),
)


@pytest.fixture(params=["category", "depot"])
def scope(request: pytest.FixtureRequest) -> dict[str, Any]:
    return SCOPES[request.param]


def _by_code(report: dict[str, Any], scope: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {row[scope["code"]]: row for row in report[scope["entries"]]}


def seed_world(store: Store, scope: dict[str, Any]) -> None:
    seed_scoped_maintenance_world(store, scope["name"])


def test_worsening_and_improving_scoped_exact(store: Store, scope: dict[str, Any]) -> None:
    seed_world(store, scope)
    before = audit_count(store)
    report = scope["report"](store, START, END)
    assert audit_count(store) == before
    entries = _by_code(report, scope)
    if scope["name"] == "category":
        first, second = entries["POWER"], entries["TOOL"]
        empty, lift = entries["EMPTY"], entries["LIFT"]
    else:
        first, second = entries["NORTH"], entries["SOUTH"]
        east, west = entries["EAST"], entries["WEST"]

    assert_month_fields(first["months"], done_cost_cents=[0, 0, 10000, 10000, 20000, 20000])
    assert first["orders"] == 13 and first["done"] == 6 and first["cancelled"] == 6
    if scope["name"] == "category":
        assert first["scheduled"] == 1 and first["in_progress"] == 0
        assert first["open_orders"] == 1 and first["resolved"] == 12
    else:
        assert first["scheduled"] == 1 and first["in_progress"] == 0 and first["open_orders"] == 1
        assert first["resolved"] == 12
    assert first["completion_rate_percent"] == 50.0
    assert first["cancellation_rate_percent"] == 50.0
    assert first["done_cost_cents"] == 60000 and first["average_done_cost_cents"] == 10000.0
    assert first["open_cost_cents"] == 4000 and first["cancelled_cost_cents"] == 18000
    assert first["share_of_done_cost_percent"] == 50.0 and first["rank"] == 1
    assert first["cost_per_rentable_asset_cents"] == 30000.0
    assert first["downtime_seconds"] == 7 * 2 * 86400
    assert first["max_downtime_seconds"] == 2 * 86400
    assert first["assets"] == 1 and first["kinds"] == 1
    assert first["open_overdue"] == 1 and first["open_overdue_max_seconds"] == 9 * 86400
    assert first["mean_monthly_done_cost_cents"] == 10000.0
    assert first["slope_cents_per_month"] == 4571.43
    assert first["intercept_cents"] == -1428.57
    assert first["slope_percent_of_mean"] == 45.71
    assert first["direction"] == "strong_worsening"
    assert first["first_half_mean_done_cost_cents"] == 3333.33
    assert first["second_half_mean_done_cost_cents"] == 16666.67
    assert first["half_change_cents"] == 13333.33 and first["half_change_percent"] == 400.0
    assert first["recent_momentum_cents"] == 13333.33
    assert first["peak_month"] == "2026-05" and first["peak_done_cost_cents"] == 20000
    assert first["trough_month"] == "2026-01" and first["trough_done_cost_cents"] == 0
    assert first["active_months"] == 6 and first["months_with_done"] == 4
    assert first["longest_active_streak"] == 6 and first["longest_quiet_streak"] == 0
    assert first["fleet_assets"] == 2 and first["rentable_assets"] == 2
    if scope["name"] == "category":
        assert first["empty"] is False
    assert_fields(
        first, reasons=["cost_worsening", "high_cancellation", "single_asset", "open_overdue"]
    )

    assert_month_fields(second["months"], done_cost_cents=[20000, 20000, 10000, 10000, 0, 0])
    assert second["orders"] == 12 and second["done"] == 6 and second["cancelled"] == 6
    assert second["done_cost_cents"] == 60000 and second["open_cost_cents"] == 0
    assert second["slope_cents_per_month"] == -4571.43
    assert second["slope_percent_of_mean"] == -45.71
    assert second["direction"] == "strong_improvement"
    assert second["half_change_cents"] == -13333.33 and second["half_change_percent"] == -80.0
    assert second["peak_month"] == "2026-01" and second["trough_month"] == "2026-05"
    assert second["cost_per_rentable_asset_cents"] == 60000.0 and second["rank"] == 2
    assert second["reasons"] == ["cost_improving", "high_cancellation", "single_asset"]
    if scope["name"] == "category":
        assert empty["empty"] is True and empty["direction"] == "no_orders"
        assert empty["reasons"] == ["no_orders", "no_rentable_assets", "empty"]
        assert empty["completion_rate_percent"] is None and empty["rank"] == 3
        assert lift["fleet_assets"] == 1 and lift["rentable_assets"] == 0 and lift["rank"] == 4
        assert lift["empty"] is False
        assert lift["reasons"] == ["no_orders", "no_rentable_assets"]
        assert lift["cost_per_rentable_asset_cents"] is None
    else:
        assert east["active"] is False and east["direction"] == "no_orders"
        assert east["reasons"] == ["inactive_depot", "no_orders", "no_rentable_assets"]
        assert east["completion_rate_percent"] is None and east["rank"] == 3
        assert west["fleet_assets"] == 1 and west["rentable_assets"] == 0 and west["rank"] == 4
        assert west["reasons"] == ["no_orders", "no_rentable_assets"]
        assert west["cost_per_rentable_asset_cents"] is None

    totals = report["totals"]
    assert totals["orders"] == 25 and totals["done"] == 12 and totals["cancelled"] == 12
    assert totals["scheduled"] == 1 and totals["resolved"] == 24
    assert totals["completion_rate_percent"] == 50.0
    assert totals["done_cost_cents"] == 120000 and totals["open_cost_cents"] == 4000
    assert totals["cancelled_cost_cents"] == 36000
    assert totals["downtime_seconds"] == 13 * 2 * 86400 and totals["open_overdue"] == 1
    if scope["name"] == "category":
        assert totals[scope["entries"]] == 4 and totals["categories_with_orders"] == 2
        assert totals["empty_categories"] == 1
    else:
        assert totals[scope["entries"]] == 4 and totals["active_depots"] == 3
        assert totals["depots_with_orders"] == 2
    assert totals["fleet_direction"] == "stable"
    assert totals["fleet_slope_cents_per_month"] == 0.0
    if scope["name"] == "category":
        assert totals["fastest_worsening_category"] == "POWER"
        assert totals["highest_cost_category"] == "POWER"
    else:
        assert totals["fastest_worsening_depot"] == "NORTH"
        assert totals["highest_cost_depot"] == "NORTH"
    assert_count_values(
        totals, "direction_counts", strong_worsening=1, strong_improvement=1, no_orders=2
    )
    assert [m["done_cost_cents"] for m in report["months"]] == [20000] * 6
    assert all(m["complete"] for m in report["months"])


def test_scoped_limit_single_and_rows(store: Store, scope: dict[str, Any]) -> None:
    seed_world(store, scope)
    if scope["name"] == "category":
        north = scope["report"](store, START, END, depot_code="NORTH")
        entries = _by_code(north, scope)
        assert entries["POWER"]["orders"] == 13 and entries["POWER"]["done_cost_cents"] == 60000
        assert entries["TOOL"]["direction"] == "no_orders"
        assert north["totals"]["orders"] == 13 and north["totals"]["done_cost_cents"] == 60000
        assert north["totals"]["open_overdue"] == 1
    else:
        power = scope["report"](store, START, END, category_code="POWER")
        entries = _by_code(power, scope)
        assert entries["NORTH"]["orders"] == 13 and entries["NORTH"]["done_cost_cents"] == 60000
        assert entries["SOUTH"]["direction"] == "no_orders"
        assert power["totals"]["orders"] == 13 and power["totals"]["done_cost_cents"] == 60000
        assert power["totals"]["open_overdue"] == 1
    limited = scope["report"](store, START, END, limit=1)
    assert [e[scope["code"]] for e in limited[scope["entries"]]] == scoped(
        scope, ["POWER"], ["NORTH"]
    )
    assert limited["totals"]["done_cost_cents"] == 120000
    single = scope["trend"](store, scoped(scope, "TOOL", "SOUTH"), START, END)
    assert single["rank"] == 2 and single["fleet_done_cost_cents"] == 120000
    with raises_code(NotFoundError, scope["not_found"]):
        scope["trend"](store, "NOPE", START, END)

    rows = scope["rows"](scope["report"](store, START, END))
    assert len(rows) == 24
    assert sum(int(row["orders"]) for row in rows) == 25
    assert sum(int(row["done_cost_cents"]) for row in rows) == 120000
    if scope["name"] == "category":
        assert rows[0][scope["code"]] == "POWER" and rows[0]["label"] == "2026-01"
    else:
        assert rows[0][scope["code"]] == "NORTH" and rows[0]["label"] == "2026-01"
    assert_trend_rows_refuse_foreign(scope["rows"], scope["entries"], scope["code"])


def test_open_overdue_before_window_and_no_done_cost(store: Store, scope: dict[str, Any]) -> None:
    if scope["name"] == "category":
        north = insert_depot(store, "NORTH")
        first = insert_category(store, "POWER")
        gen = insert_asset(store, "GEN-1", north, first)
    else:
        first = insert_depot(store, "NORTH")
        power = insert_category(store, "POWER")
        gen = insert_asset(store, "GEN-1", first, power)
    # Open since December, booked to end 20 December: overdue at the
    # window end, but its start is outside the cohort months.
    insert_maintenance_order(
        store, gen, "2025-12-18T00:00:00Z", "in_progress", 9000, ends_at="2025-12-20T00:00:00Z"
    )
    # Two ordered months, nothing finished: no done cost to trend.
    insert_maintenance_order(
        store, gen, "2026-01-10T00:00:00Z", "cancelled", 3000, ends_at="2026-01-12T00:00:00Z"
    )
    insert_maintenance_order(
        store, gen, "2026-02-10T00:00:00Z", "scheduled", 5000, ends_at="2026-02-25T00:00:00Z"
    )
    store.connection.commit()
    report = scope["report"](store, START, "2026-03-01T00:00:00Z")
    if scope["name"] == "category":
        power_entry = _by_code(report, scope)["POWER"]
        assert power_entry["orders"] == 2 and power_entry["done"] == 0
        assert power_entry["direction"] == "no_done_cost"
        assert power_entry["slope_cents_per_month"] == 0.0
        assert power_entry["slope_percent_of_mean"] is None
        assert power_entry["peak_month"] is None and power_entry["average_done_cost_cents"] is None
        # The February order runs fifteen days: severe downtime, and both
        # open orders are overdue at 1 March (71 and 4 days).
        assert power_entry["max_downtime_seconds"] == 15 * 86400
        assert power_entry["open_overdue"] == 2
        assert power_entry["open_overdue_max_seconds"] == 71 * 86400
        assert power_entry["reasons"] == ["no_done_cost", "severe_downtime", "open_overdue"]
        assert report["totals"]["highest_cost_category"] is None
    else:
        north_entry = _by_code(report, scope)["NORTH"]
        assert north_entry["orders"] == 2 and north_entry["done"] == 0
        assert north_entry["direction"] == "no_done_cost"
        assert north_entry["slope_cents_per_month"] == 0.0
        assert north_entry["slope_percent_of_mean"] is None
        assert north_entry["peak_month"] is None and north_entry["average_done_cost_cents"] is None
        # The February order runs fifteen days: severe downtime, and both
        # open orders are overdue at 1 March (71 and 4 days).
        assert north_entry["max_downtime_seconds"] == 15 * 86400
        assert north_entry["open_overdue"] == 2
        assert north_entry["open_overdue_max_seconds"] == 71 * 86400
        assert north_entry["reasons"] == ["no_done_cost", "severe_downtime", "open_overdue"]
        assert report["totals"]["highest_cost_depot"] is None


def test_partial_months_and_offset_equivalence(store: Store, scope: dict[str, Any]) -> None:
    seed_world(store, scope)
    # February and early-March starts: first done 0+1, second done 2+1.
    assert_partial_offset_totals(
        scope["report"], store, START, END, orders=8, done=4, done_cost_cents=40000
    )


def test_empty_store(store: Store, scope: dict[str, Any]) -> None:
    assert_empty_trend(
        scope["report"],
        store,
        START,
        END,
        scope["entries"],
        orders=0,
        completion_rate_percent=None,
        **{f"fastest_worsening_{scope['name']}": None, f"highest_cost_{scope['name']}": None},
    )


@pytest.mark.parametrize("starts,ends,code", trend_bad_windows(START, END, OffsetlessTz()))
def test_validation(store: Store, scope: dict[str, Any], starts: Any, ends: Any, code: str) -> None:
    with raises_code(ValidationError, code):
        scope["report"](store, starts, ends)


def test_validation_filters_and_limit(store: Store, scope: dict[str, Any]) -> None:
    seed_world(store, scope)
    assert_trend_filter_limit_refusals(scope["report"], store, START, END, scope["other"])
