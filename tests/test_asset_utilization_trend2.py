"""Monthly utilisation trend: exact seconds, points and splits.

Window 2026-01-01 to 2026-04-01 (31 + 28 + 31 = 90 days).
GEN-1 books 15.5 / 14 / 31 days (50 / 50 / 100 percent) with a
7-day February service order; GEN-2 never books, spends January
in maintenance and a February week in transit; DRILL-1 books
31 / 0 / 15.5 days; NEW-1 registers 2026-02-15 and books its
first fortnight whole. OLD-1 is retired and FUTURE-1 registers
after the window, so both leave the fleet figures.
"""

from __future__ import annotations

from datetime import datetime, timezone

from conftest import TREND_APR_END_TEXT as END
from conftest import TREND_START_TEXT as START
from conftest import (
    assert_counts,
    assert_direction_counts,
    assert_rows_sum,
    assert_trend_validation,
    insert_asset,
    insert_category,
    insert_customer,
    insert_depot,
    insert_maintenance,
    insert_transfer,
    raises_code,
    trend_world,
)
from kitward import asset_utilization_trend2 as trend
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store
from trend_seeders import book_asset_span as _book

UTC = timezone.utc
DAY = 86_400


def _seed(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    insert_depot(store, "EAST")
    power = insert_category(store, "POWER")
    tool = insert_category(store, "TOOL")
    insert_category(store, "EMPTY")
    customer = insert_customer(store, "CUST-1")
    gen1 = insert_asset(store, "GEN-1", north, power)
    gen2 = insert_asset(store, "GEN-2", north, power)
    drill = insert_asset(store, "DRILL-1", south, tool)
    new = insert_asset(store, "NEW-1", north, power)
    old = insert_asset(store, "OLD-1", north, power, status="retired")
    future = insert_asset(store, "FUTURE-1", north, power)
    with store.transaction() as conn:
        conn.execute("UPDATE assets SET created_at = '2026-02-15T00:00:00Z' WHERE id = ?", (new,))
        conn.execute(
            "UPDATE assets SET created_at = '2026-05-01T00:00:00Z' WHERE id = ?", (future,)
        )
    with store.transaction():
        _book(store, customer, gen1, START, "2026-01-16T12:00:00Z")
        # Overlapping second line: seconds merge, lines count both.
        _book(store, customer, gen1, "2026-01-02T00:00:00Z", "2026-01-03T00:00:00Z")
        _book(
            store,
            customer,
            gen1,
            "2026-02-01T00:00:00Z",
            "2026-02-15T00:00:00Z",
            status="fulfilled",
        )
        _book(store, customer, gen1, "2026-03-01T00:00:00Z", END)
        _book(store, customer, gen2, "2026-02-01T00:00:00Z", "2026-03-01T00:00:00Z", status="draft")
        _book(store, customer, drill, START, "2026-02-01T00:00:00Z")
        _book(store, customer, drill, "2026-03-01T00:00:00Z", "2026-03-16T12:00:00Z")
        _book(store, customer, new, "2026-02-15T00:00:00Z", "2026-03-01T00:00:00Z")
        _book(store, customer, old, START, "2026-02-01T00:00:00Z")
    insert_maintenance(
        store, gen1, datetime(2026, 2, 15, tzinfo=UTC), datetime(2026, 2, 22, tzinfo=UTC), "done"
    )
    insert_maintenance(
        store, gen2, datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 2, 1, tzinfo=UTC), "done"
    )
    insert_maintenance(
        store, gen1, datetime(2026, 3, 5, tzinfo=UTC), datetime(2026, 3, 6, tzinfo=UTC), "scheduled"
    )
    insert_transfer(
        store, gen2, datetime(2026, 2, 1, tzinfo=UTC), datetime(2026, 2, 8, tzinfo=UTC), "received"
    )
    # A transfer inside GEN-1's booked March attributes nothing.
    insert_transfer(
        store,
        gen1,
        datetime(2026, 3, 10, tzinfo=UTC),
        datetime(2026, 3, 12, tzinfo=UTC),
        "received",
    )
    insert_transfer(
        store, gen1, datetime(2026, 3, 20, tzinfo=UTC), datetime(2026, 3, 21, tzinfo=UTC), "planned"
    )


world = trend_world(_seed)


def _asset(report: dict, code: str) -> dict:
    return next(row for row in report["assets"] if row["asset_code"] == code)


def test_monthly_trend_is_exact(world: Store) -> None:
    before = world.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    report = trend.monthly_utilization_trend_report(world, START, END)
    after = world.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert before is not None and after is not None and before["n"] == after["n"]

    assert [row["asset_code"] for row in report["assets"]] == ["GEN-1", "DRILL-1", "NEW-1", "GEN-2"]
    gen1 = _asset(report, "GEN-1")
    assert gen1["rank"] == 1
    assert [m["month"] for m in gen1["months"]] == ["2026-01", "2026-02", "2026-03"]
    assert all(m["complete"] for m in gen1["months"])
    assert [m["booked_seconds"] for m in gen1["months"]] == [int(15.5 * DAY), 14 * DAY, 31 * DAY]
    assert [m["utilization_percent"] for m in gen1["months"]] == [50.0, 50.0, 100.0]
    assert [m["delta_percentage_points"] for m in gen1["months"]] == [None, 0.0, 50.0]
    assert [m["reservation_lines"] for m in gen1["months"]] == [2, 1, 1]
    assert gen1["months"][1]["maintenance_seconds"] == 7 * DAY
    assert gen1["months"][1]["idle_seconds"] == 7 * DAY
    assert gen1["months"][2]["transfer_seconds"] == 0
    assert gen1["exposure_seconds"] == 90 * DAY
    assert gen1["booked_seconds"] == int(60.5 * DAY)
    assert gen1["booked_days"] == 60.5
    assert gen1["utilization_percent"] == 67.22
    assert gen1["band"] == "healthy"
    assert gen1["change_percentage_points"] == 50.0
    assert gen1["slope_percentage_points_per_month"] == 25.0
    assert gen1["momentum_percentage_points"] == 26.27
    assert gen1["direction"] == "improving"
    assert gen1["peak_month"] == "2026-03"
    assert gen1["trough_month"] == "2026-01"
    assert gen1["scheduled_maintenance_orders"] == 1
    assert gen1["planned_transfers"] == 1

    gen2 = _asset(report, "GEN-2")
    assert gen2["booked_seconds"] == 0
    assert gen2["maintenance_seconds"] == 31 * DAY
    assert gen2["transfer_seconds"] == 7 * DAY
    assert gen2["idle_seconds"] == 52 * DAY
    assert gen2["utilization_percent"] == 0.0
    assert gen2["band"] == "idle"
    assert gen2["direction"] == "stable"
    assert gen2["idle_months"] == 3
    assert gen2["longest_idle_streak_months"] == 3
    assert gen2["reasons"] == ["never_booked", "mostly_idle", "maintenance_heavy"]

    drill = _asset(report, "DRILL-1")
    assert [m["utilization_percent"] for m in drill["months"]] == [100.0, 0.0, 50.0]
    assert drill["utilization_percent"] == 51.67
    assert drill["change_percentage_points"] == -50.0
    assert drill["slope_percentage_points_per_month"] == -25.0
    assert drill["momentum_percentage_points"] == -73.73
    assert drill["direction"] == "declining"

    new = _asset(report, "NEW-1")
    assert new["months"][0]["exposure_seconds"] == 0
    assert new["months"][0]["utilization_percent"] is None
    assert [m["utilization_percent"] for m in new["months"][1:]] == [100.0, 0.0]
    assert new["exposure_seconds"] == 45 * DAY
    assert new["utilization_percent"] == 31.11
    assert new["band"] == "moderate"
    assert new["slope_percentage_points_per_month"] == -100.0
    assert "registered_mid_window" in new["reasons"]

    for entry in report["assets"]:
        for month in entry["months"]:
            assert (
                month["booked_seconds"]
                + month["maintenance_seconds"]
                + month["transfer_seconds"]
                + month["idle_seconds"]
                == month["exposure_seconds"]
            )

    fleet = report["fleet_months"]
    assert [m["exposure_seconds"] for m in fleet] == [93 * DAY, 98 * DAY, 124 * DAY]
    assert [m["booked_seconds"] for m in fleet] == [int(46.5 * DAY), 28 * DAY, int(46.5 * DAY)]
    assert [m["utilization_percent"] for m in fleet] == [50.0, 28.57, 37.5]
    assert [m["delta_percentage_points"] for m in fleet] == [None, -21.43, 8.93]
    assert [m["active_assets"] for m in fleet] == [2, 2, 2]
    assert [m["idle_assets"] for m in fleet] == [1, 2, 2]
    assert [m["reservation_lines"] for m in fleet] == [3, 2, 2]

    totals = report["totals"]
    assert totals["asset_count"] == 4
    assert totals["excluded_retired_or_lost"] == 1
    assert totals["excluded_not_in_service"] == 1
    assert totals["exposure_seconds"] == 315 * DAY
    assert totals["booked_seconds"] == 121 * DAY
    assert totals["maintenance_seconds"] == 38 * DAY
    assert totals["transfer_seconds"] == 7 * DAY
    assert totals["idle_seconds"] == 149 * DAY
    assert totals["utilization_percent"] == 38.41
    assert_counts(totals, "band_counts", high=0, healthy=2, moderate=1, low=0, idle=1, unrated=0)
    assert_direction_counts(totals, improving=1, stable=1, declining=2, insufficient_data=0)
    assert totals["best_asset"] == "GEN-1"
    assert totals["worst_asset"] == "GEN-2"

    north = next(row for row in report["by_depot"] if row["depot_code"] == "NORTH")
    assert north["asset_count"] == 3
    assert north["monthly_utilization_percent"] == [25.0, 40.0, 33.33]
    east = next(row for row in report["by_depot"] if row["depot_code"] == "EAST")
    assert east["asset_count"] == 0
    assert east["utilization_percent"] is None
    tool = next(row for row in report["by_category"] if row["category_code"] == "TOOL")
    assert tool["monthly_utilization_percent"] == [100.0, 0.0, 50.0]
    assert sum(row["booked_seconds"] for row in report["by_depot"]) == totals["booked_seconds"]
    assert sum(row["booked_seconds"] for row in report["by_category"]) == totals["booked_seconds"]


def test_partial_months_filters_limit_and_single(world: Store) -> None:
    partial = trend.monthly_utilization_trend_report(
        world, "2026-01-15T00:00:00Z", "2026-02-15T00:00:00Z"
    )
    gen1 = _asset(partial, "GEN-1")
    assert [m["complete"] for m in gen1["months"]] == [False, False]
    assert [m["exposure_seconds"] for m in gen1["months"]] == [17 * DAY, 14 * DAY]
    assert [m["utilization_percent"] for m in gen1["months"]] == [8.82, 100.0]
    assert gen1["change_percentage_points"] == 91.18

    south = trend.monthly_utilization_trend_report(world, START, END, depot_code="SOUTH")
    assert [row["asset_code"] for row in south["assets"]] == ["DRILL-1"]
    assert south["totals"]["asset_count"] == 1
    assert [row["depot_code"] for row in south["by_depot"]] == ["SOUTH"]

    limited = trend.monthly_utilization_trend_report(world, START, END, limit=1)
    assert [row["asset_code"] for row in limited["assets"]] == ["GEN-1"]
    assert limited["totals"]["booked_seconds"] == 121 * DAY

    single = trend.asset_monthly_utilization(world, "DRILL-1", START, END)
    assert single["rank"] == 2
    assert single["utilization_percent"] == 51.67
    retired = trend.asset_monthly_utilization(world, "OLD-1", START, END)
    assert retired["rank"] is None
    assert retired["rentable"] is False
    assert retired["utilization_percent"] == 34.44

    rows = trend.monthly_utilization_trend_rows(
        trend.monthly_utilization_trend_report(world, START, END)
    )
    assert len(rows) == 12
    assert_rows_sum(rows, "booked_seconds", 121 * DAY)
    with raises_code(ValidationError, "bad_report"):
        trend.monthly_utilization_trend_rows({"assets": "nope"})


def test_offset_equivalence_and_empty_store(world: Store) -> None:
    offset = trend.monthly_utilization_trend_report(
        world, "2026-01-01T02:00:00+02:00", "2026-04-01T02:00:00+02:00"
    )
    assert offset["starts_at"] == START
    assert offset["totals"]["booked_seconds"] == 121 * DAY


def test_empty_store(store: Store) -> None:
    report = trend.monthly_utilization_trend_report(store, START, END)
    assert report["assets"] == []
    assert report["totals"]["asset_count"] == 0
    assert report["totals"]["utilization_percent"] is None
    assert [m["utilization_percent"] for m in report["fleet_months"]] == [None, None, None]
    assert report["by_depot"] == []


def test_validation(world: Store) -> None:
    assert_trend_validation(
        trend.monthly_utilization_trend_report,
        world,
        "2026-01-01T00:00:00Z",
        "2026-04-01T00:00:00Z",
    )

    with raises_code(NotFoundError, "depot_not_found"):
        trend.monthly_utilization_trend_report(world, START, END, depot_code="NOWHERE")
    with raises_code(NotFoundError, "category_not_found"):
        trend.monthly_utilization_trend_report(world, START, END, category_code="NOWHERE")
    with raises_code(NotFoundError, "asset_not_found"):
        trend.asset_monthly_utilization(world, "NOPE-1", START, END)
    with raises_code(ValidationError, "bad_time"):
        trend.asset_monthly_utilization(world, "FUTURE-1", START, END)
