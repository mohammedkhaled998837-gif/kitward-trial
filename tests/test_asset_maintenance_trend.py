"""Asset maintenance trend over calendar months, exact."""

from __future__ import annotations

from datetime import timezone
from typing import Any

import pytest

from conftest import TREND_JUL_END_TEXT as END
from conftest import TREND_START_TEXT as START
from conftest import (
    OffsetlessTz,
    assert_count_values,
    assert_empty_trend,
    assert_month_fields,
    assert_partial_offset_totals,
    assert_rows_sum,
    assert_trend_filter_limit_refusals,
    assert_trend_rows_refuse_foreign,
    entry_codes,
    insert_asset,
    insert_category,
    insert_depot,
    maintenance_span,
    raises_code,
    read_only,
    seed_trend_registry,
    trend_bad_windows,
    trend_world,
)
from kitward.asset_maintenance_trend import (
    asset_maintenance_trend,
    asset_maintenance_trend_report,
    asset_maintenance_trend_rows,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

UTC = timezone.utc
GEN_DONE = (0, 0, 1, 1, 2, 2)
SAW_DONE = (2, 2, 1, 1, 0, 0)


def order(store: Store, asset: int, month: int, day: int, status: str, cost_cents: int) -> None:
    """One one-day order starting on the given day."""
    maintenance_span(
        store,
        asset,
        f"2026-{month:02d}-{day:02d}T00:00:00Z",
        f"2026-{month:02d}-{day + 1:02d}T00:00:00Z",
        status,
        cost_cents,
    )


def seed_world(store: Store) -> None:
    ids = seed_trend_registry(
        store,
        ("NORTH", "SOUTH"),
        ("POWER", "TOOL"),
        (),
        (("GEN-1", "NORTH", "POWER"), ("SAW-1", "SOUTH", "TOOL"), ("IDLE-1", "NORTH", "POWER")),
    )
    _north, _tool, gen, saw = ids["NORTH"], ids["TOOL"], ids["GEN-1"], ids["SAW-1"]
    for month in range(1, 7):
        for index in range(GEN_DONE[month - 1]):
            order(store, gen, month, 10 + index, "done", 10000)
        for index in range(SAW_DONE[month - 1]):
            order(store, saw, month, 10 + index, "done", 5000)
    # Cancelled money never enters done or committed cost.
    order(store, gen, 2, 20, "cancelled", 9999)
    # Scheduled in June, planned end passed by the window end: open
    # and overdue, its cost committed in June.
    maintenance_span(store, gen, "2026-06-20T00:00:00Z", "2026-06-22T00:00:00Z", "scheduled", 7000)
    # Future in-progress work: open beside the trend, not in it.
    maintenance_span(
        store, gen, "2026-07-02T00:00:00Z", "2026-07-04T00:00:00Z", "in_progress", 8000
    )
    store.connection.commit()


world = trend_world(seed_world)


def by_code(report: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {entry["asset_code"]: entry for entry in report["assets"]}


def test_rising_and_falling_assets_exact(world: Store) -> None:
    with read_only(world):
        report = asset_maintenance_trend_report(world, START, END)
    assert report["expensive_cost_cents"] == 50000
    entries = by_code(report)
    gen, saw, idle = entries["GEN-1"], entries["SAW-1"], entries["IDLE-1"]

    assert [m["done_cost_cents"] for m in gen["months"]] == [0, 0, 10000, 10000, 20000, 20000]
    assert gen["orders"] == 8 and gen["done"] == 6
    assert gen["cancelled"] == 1 and gen["scheduled"] == 1
    assert gen["done_cost_cents"] == 60000
    assert gen["committed_cost_cents"] == 7000
    assert gen["average_cost_per_done_cents"] == 10000.0
    assert gen["max_cost_cents"] == 10000
    assert gen["share_of_done_cost_percent"] == 66.67 and gen["rank"] == 1
    assert gen["kinds"] == {"service": 6}
    assert gen["slope_cents_per_month"] == 4571.43
    assert gen["intercept_cents"] == -1428.57
    assert gen["slope_percent_of_mean"] == 45.71
    assert gen["mean_monthly_done_cost_cents"] == 10000.0
    assert gen["direction"] == "strong_rising"
    assert gen["first_half_done_cost_cents"] == 10000
    assert gen["second_half_done_cost_cents"] == 50000
    assert gen["half_cost_change_percent"] == 400.0
    assert gen["recent_momentum_percent"] == 400.0
    assert gen["peak_month"] == "2026-05" and gen["peak_done_cost_cents"] == 20000
    assert gen["trough_month"] == "2026-01" and gen["trough_done_cost_cents"] == 0
    assert gen["longest_active_streak"] == 4 and gen["longest_quiet_streak"] == 2
    assert gen["downtime_seconds"] == 6 * 86400 and gen["downtime_days"] == 6.0
    assert gen["downtime_percent"] == 3.31
    assert gen["months"][2]["downtime_percent"] == 3.23
    assert gen["months"][4]["downtime_percent"] == 6.45
    assert gen["open_orders"] == 2 and gen["open_overdue"] == 1
    assert gen["open_committed_cents"] == 15000
    assert gen["reasons"] == ["cost_rising", "cancelled_present", "open_overdue"]

    assert [m["done_cost_cents"] for m in saw["months"]] == [10000, 10000, 5000, 5000, 0, 0]
    assert saw["done_cost_cents"] == 30000 and saw["rank"] == 2
    assert saw["slope_cents_per_month"] == -2285.71
    assert saw["intercept_cents"] == 10714.29
    assert saw["slope_percent_of_mean"] == -45.71
    assert saw["direction"] == "strong_falling"
    assert saw["half_cost_change_percent"] == -80.0
    assert saw["recent_momentum_percent"] == -80.0
    assert saw["share_of_done_cost_percent"] == 33.33
    assert saw["downtime_seconds"] == 6 * 86400
    assert saw["months"][1]["downtime_percent"] == 7.14
    assert saw["reasons"] == ["cost_falling"]

    assert idle["direction"] == "no_maintenance"
    assert idle["reasons"] == ["no_maintenance"]
    assert idle["average_cost_per_done_cents"] is None
    assert idle["slope_cents_per_month"] is None
    assert idle["share_of_done_cost_percent"] == 0.0
    assert idle["peak_month"] is None

    totals = report["totals"]
    assert totals["orders"] == 14 and totals["done"] == 12
    assert totals["scheduled"] == 1 and totals["cancelled"] == 1
    assert totals["done_cost_cents"] == 90000
    assert totals["committed_cost_cents"] == 7000
    assert totals["downtime_seconds"] == 12 * 86400
    assert totals["open_orders"] == 2 and totals["open_overdue"] == 1
    assert totals["open_committed_cents"] == 15000
    assert totals["fleet_direction"] == "strong_rising"
    assert totals["fleet_slope_cents_per_month"] == 2285.71
    assert totals["fleet_slope_percent_of_mean"] == 15.24
    assert totals["fastest_rising_asset"] == "GEN-1"
    assert_count_values(
        totals, "direction_counts", strong_rising=1, strong_falling=1, no_maintenance=1
    )
    assert_month_fields(
        report["months"], done_cost_cents=[10000, 10000, 15000, 15000, 20000, 20000]
    )
    assert all(m["complete"] for m in report["months"])


def test_filters_limit_single_and_rows(world: Store) -> None:
    north = asset_maintenance_trend_report(world, START, END, depot_code="NORTH")
    assert entry_codes(north, "assets", "asset_code") == ["GEN-1", "IDLE-1"]
    assert north["totals"]["done_cost_cents"] == 60000
    tool = asset_maintenance_trend_report(world, START, END, category_code="TOOL")
    assert entry_codes(tool, "assets", "asset_code") == ["SAW-1"]
    limited = asset_maintenance_trend_report(world, START, END, limit=1)
    assert entry_codes(limited, "assets", "asset_code") == ["GEN-1"]
    assert limited["totals"]["done_cost_cents"] == 90000

    single = asset_maintenance_trend(world, "SAW-1", START, END)
    assert single["rank"] == 2 and single["fleet_done_cost_cents"] == 90000
    with raises_code(NotFoundError, "asset_not_found"):
        asset_maintenance_trend(world, "NOPE-1", START, END)

    rows = asset_maintenance_trend_rows(asset_maintenance_trend_report(world, START, END))
    assert len(rows) == 18
    assert_rows_sum(rows, "done", 12)
    assert_rows_sum(rows, "done_cost_cents", 90000)
    assert_rows_sum(rows, "downtime_seconds", 12 * 86400)
    assert rows[0]["asset_code"] == "GEN-1" and rows[0]["label"] == "2026-01"
    assert_trend_rows_refuse_foreign(asset_maintenance_trend_rows, "assets", "asset_code", "X")


def test_downtime_merges_and_splits_across_months(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    category = insert_category(store, "POWER")
    asset = insert_asset(store, "AAA-1", north, category)
    # Started before the window: downtime inside counts, the order
    # and its cost do not.
    maintenance_span(store, asset, "2025-12-31T00:00:00Z", "2026-01-02T00:00:00Z", "done", 5000)
    # Two overlapping done orders across the month boundary.
    maintenance_span(store, asset, "2026-01-30T00:00:00Z", "2026-02-02T00:00:00Z", "done", 30000)
    maintenance_span(store, asset, "2026-01-31T00:00:00Z", "2026-02-01T00:00:00Z", "done", 10000)
    order(store, asset, 2, 10, "scheduled", 4000)
    order(store, asset, 2, 12, "cancelled", 999)
    store.connection.commit()

    report = asset_maintenance_trend_report(store, START, "2026-03-01T00:00:00Z")
    entry = by_code(report)["AAA-1"]
    assert entry["orders"] == 4 and entry["done"] == 2
    assert entry["done_cost_cents"] == 40000
    assert entry["average_cost_per_done_cents"] == 20000.0
    assert entry["max_cost_cents"] == 30000
    assert entry["committed_cost_cents"] == 4000
    # January: one day from the December order plus two merged days
    # at the boundary; February: one merged day. Overlap once.
    assert [m["downtime_seconds"] for m in entry["months"]] == [3 * 86400, 86400]
    assert entry["downtime_seconds"] == 4 * 86400
    assert entry["direction"] == "insufficient_data"
    assert entry["slope_cents_per_month"] is None
    assert entry["reasons"] == ["cancelled_present", "open_overdue"]
    assert entry["open_orders"] == 1 and entry["open_overdue"] == 1
    assert report["totals"]["done_cost_cents"] == 40000
    assert [m["complete"] for m in report["months"]] == [True, True]


def test_partial_months_and_offset_equivalence(world: Store) -> None:
    # Orders starting in the window: SAW Feb/Mar done, GEN Mar
    # done plus the February cancellation; January orders predate it.
    assert_partial_offset_totals(
        asset_maintenance_trend_report, world, START, END, orders=5, done=4, done_cost_cents=25000
    )


def test_empty_store(store: Store) -> None:
    assert_empty_trend(
        asset_maintenance_trend_report,
        store,
        START,
        END,
        "assets",
        done=0,
        done_cost_cents=0,
        fastest_rising_asset=None,
    )


@pytest.mark.parametrize("starts,ends,code", trend_bad_windows(START, END, OffsetlessTz()))
def test_validation(store: Store, starts: Any, ends: Any, code: str) -> None:
    with raises_code(ValidationError, code):
        asset_maintenance_trend_report(store, starts, ends)


def test_validation_filters_and_limit(world: Store) -> None:
    assert_trend_filter_limit_refusals(
        asset_maintenance_trend_report, world, START, END, "depot", "category"
    )
