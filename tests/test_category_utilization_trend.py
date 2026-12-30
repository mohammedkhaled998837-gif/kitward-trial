"""Category utilisation trend: exact asset-seconds, points, splits.

Window 2026-01-01 to 2026-04-01 (31 + 28 + 31 = 90 days).
POWER holds GEN-1, GEN-2 and NEW-1 (registered 2026-02-15), all
at NORTH: booked 15.5 / 28 / 31 asset-days on 62 / 70 / 93
exposed (25 / 40 / 33.33 percent). TOOL holds DRILL-1 and SAW-1
at SOUTH: booked 31 / 28 / 15.5 on 62 / 56 / 62 (50 / 50 / 25
percent). EMPTY has no assets, so it is unrated. OLD-1 is retired
and FUTURE-1 registers after the window.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone, tzinfo

import pytest

from conftest import (
    insert_asset,
    insert_category,
    insert_customer,
    insert_depot,
    insert_maintenance,
    insert_reservation,
    insert_transfer,
)
from kitward import category_utilization_trend as trend
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

UTC = timezone.utc
DAY = 86_400
START = "2026-01-01T00:00:00Z"
END = "2026-04-01T00:00:00Z"


def _book(
    store: Store,
    customer: int,
    asset: int,
    starts_at: str,
    ends_at: str,
    *,
    status: str = "confirmed",
) -> None:
    insert_reservation(
        store,
        customer,
        [(asset, 10_000)],
        starts_at=starts_at,
        ends_at=ends_at,
        status=status,
        quoted_cents=10_000,
    )


def _seed(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    tool = insert_category(store, "TOOL")
    insert_category(store, "EMPTY")
    customer = insert_customer(store, "CUST-1")
    gen1 = insert_asset(store, "GEN-1", north, power)
    gen2 = insert_asset(store, "GEN-2", north, power)
    drill = insert_asset(store, "DRILL-1", south, tool)
    saw = insert_asset(store, "SAW-1", south, tool)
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
        _book(store, customer, saw, "2026-02-01T00:00:00Z", "2026-03-01T00:00:00Z")
        _book(store, customer, new, "2026-02-15T00:00:00Z", "2026-03-01T00:00:00Z")
        _book(store, customer, old, START, "2026-02-01T00:00:00Z")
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


def _category(report: dict, code: str) -> dict:
    return next(row for row in report["categories"] if row["category_code"] == code)


def test_category_trend_is_exact(store: Store) -> None:
    _seed(store)
    before = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    report = trend.category_utilization_trend_report(store, START, END)
    after = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert before is not None and after is not None and before["n"] == after["n"]

    assert [row["category_code"] for row in report["categories"]] == ["TOOL", "POWER", "EMPTY"]
    assert report["category_count"] == 3
    assert report["truncated"] is False

    power = _category(report, "POWER")
    assert power["rank"] == 2
    assert power["asset_count"] == 3
    assert power["depot_count"] == 1
    assert [m["month"] for m in power["months"]] == ["2026-01", "2026-02", "2026-03"]
    assert all(m["complete"] for m in power["months"])
    assert [m["exposure_seconds"] for m in power["months"]] == [62 * DAY, 70 * DAY, 93 * DAY]
    assert [m["booked_seconds"] for m in power["months"]] == [
        int(15.5 * DAY),
        28 * DAY,
        31 * DAY,
    ]
    assert [m["maintenance_seconds"] for m in power["months"]] == [31 * DAY, 0, 0]
    assert [m["transfer_seconds"] for m in power["months"]] == [0, 7 * DAY, 0]
    assert [m["idle_seconds"] for m in power["months"]] == [int(15.5 * DAY), 35 * DAY, 62 * DAY]
    assert [m["utilization_percent"] for m in power["months"]] == [25.0, 40.0, 33.33]
    assert [m["delta_percentage_points"] for m in power["months"]] == [None, 15.0, -6.67]
    assert [m["share_of_fleet_booked_percent"] for m in power["months"]] == [33.33, 50.0, 66.67]
    assert [m["asset_count"] for m in power["months"]] == [2, 3, 3]
    assert [m["active_assets"] for m in power["months"]] == [1, 2, 1]
    assert [m["idle_assets"] for m in power["months"]] == [1, 1, 2]
    assert [m["reservation_lines"] for m in power["months"]] == [2, 2, 1]
    assert power["exposure_seconds"] == 225 * DAY
    assert power["booked_seconds"] == int(74.5 * DAY)
    assert power["idle_seconds"] == int(112.5 * DAY)
    assert power["utilization_percent"] == 33.11
    assert power["band"] == "moderate"
    assert power["first_month_percent"] == 25.0
    assert power["last_month_percent"] == 33.33
    assert power["change_percentage_points"] == 8.33
    assert power["slope_percentage_points_per_month"] == 4.17
    assert power["momentum_percentage_points"] == 11.2
    assert power["direction"] == "improving"
    assert power["peak_month"] == "2026-02"
    assert power["trough_month"] == "2026-01"
    assert power["active_months"] == 3
    assert power["idle_months"] == 0
    assert power["reasons"] == []

    tool = _category(report, "TOOL")
    assert tool["rank"] == 1
    assert tool["asset_count"] == 2
    assert tool["depot_count"] == 1
    assert [m["exposure_seconds"] for m in tool["months"]] == [62 * DAY, 56 * DAY, 62 * DAY]
    assert [m["booked_seconds"] for m in tool["months"]] == [31 * DAY, 28 * DAY, int(15.5 * DAY)]
    assert [m["idle_seconds"] for m in tool["months"]] == [31 * DAY, 28 * DAY, int(46.5 * DAY)]
    assert [m["utilization_percent"] for m in tool["months"]] == [50.0, 50.0, 25.0]
    assert [m["delta_percentage_points"] for m in tool["months"]] == [None, 0.0, -25.0]
    assert [m["share_of_fleet_booked_percent"] for m in tool["months"]] == [66.67, 50.0, 33.33]
    assert [m["reservation_lines"] for m in tool["months"]] == [1, 1, 1]
    assert tool["exposure_seconds"] == 180 * DAY
    assert tool["booked_seconds"] == int(74.5 * DAY)
    assert tool["utilization_percent"] == 41.39
    assert tool["band"] == "moderate"
    assert tool["change_percentage_points"] == -25.0
    assert tool["slope_percentage_points_per_month"] == -12.5
    assert tool["momentum_percentage_points"] == -13.14
    assert tool["direction"] == "declining"
    assert tool["peak_month"] == "2026-01"
    assert tool["trough_month"] == "2026-03"
    assert tool["reasons"] == ["declining"]

    empty = _category(report, "EMPTY")
    assert empty["rank"] == 3
    assert empty["asset_count"] == 0
    assert empty["depot_count"] == 0
    assert empty["exposure_seconds"] == 0
    assert empty["utilization_percent"] is None
    assert empty["band"] == "unrated"
    assert empty["direction"] == "insufficient_data"
    assert empty["peak_month"] is None
    assert [m["utilization_percent"] for m in empty["months"]] == [None, None, None]
    assert [m["share_of_fleet_booked_percent"] for m in empty["months"]] == [0.0, 0.0, 0.0]
    assert empty["reasons"] == ["no_rentable_assets"]

    for entry in report["categories"]:
        for month in entry["months"]:
            assert (
                month["booked_seconds"]
                + month["maintenance_seconds"]
                + month["transfer_seconds"]
                + month["idle_seconds"]
                == month["exposure_seconds"]
            )

    fleet = report["fleet_months"]
    assert [m["exposure_seconds"] for m in fleet] == [124 * DAY, 126 * DAY, 155 * DAY]
    assert [m["booked_seconds"] for m in fleet] == [int(46.5 * DAY), 56 * DAY, int(46.5 * DAY)]
    assert [m["maintenance_seconds"] for m in fleet] == [31 * DAY, 0, 0]
    assert [m["transfer_seconds"] for m in fleet] == [0, 7 * DAY, 0]
    assert [m["idle_seconds"] for m in fleet] == [int(46.5 * DAY), 63 * DAY, int(108.5 * DAY)]
    assert [m["utilization_percent"] for m in fleet] == [37.5, 44.44, 30.0]
    assert [m["delta_percentage_points"] for m in fleet] == [None, 6.94, -14.44]
    assert [m["share_of_fleet_booked_percent"] for m in fleet] == [100.0, 100.0, 100.0]
    assert [m["asset_count"] for m in fleet] == [4, 5, 5]
    assert [m["active_assets"] for m in fleet] == [2, 3, 2]
    assert [m["idle_assets"] for m in fleet] == [2, 2, 3]
    assert [m["reservation_lines"] for m in fleet] == [3, 3, 2]
    for index, month in enumerate(fleet):
        assert month["booked_seconds"] == sum(
            entry["months"][index]["booked_seconds"] for entry in report["categories"]
        )
        assert month["exposure_seconds"] == sum(
            entry["months"][index]["exposure_seconds"] for entry in report["categories"]
        )

    totals = report["totals"]
    assert totals["category_count"] == 3
    assert totals["asset_count"] == 5
    assert totals["excluded_retired_or_lost"] == 1
    assert totals["excluded_not_in_service"] == 1
    assert totals["month_count"] == 3
    assert totals["exposure_seconds"] == 405 * DAY
    assert totals["booked_seconds"] == 149 * DAY
    assert totals["maintenance_seconds"] == 31 * DAY
    assert totals["transfer_seconds"] == 7 * DAY
    assert totals["idle_seconds"] == 218 * DAY
    assert totals["utilization_percent"] == 36.79
    assert totals["band_counts"] == {
        "high": 0,
        "healthy": 0,
        "moderate": 2,
        "low": 0,
        "idle": 0,
        "unrated": 1,
    }
    assert totals["direction_counts"] == {
        "improving": 1,
        "stable": 0,
        "declining": 1,
        "insufficient_data": 1,
    }
    assert totals["best_category"] == "TOOL"
    assert totals["worst_category"] == "POWER"


def test_partial_months_filters_limit_and_single(store: Store) -> None:
    _seed(store)
    partial = trend.category_utilization_trend_report(
        store, "2026-01-15T00:00:00Z", "2026-02-15T00:00:00Z"
    )
    power = _category(partial, "POWER")
    assert [m["complete"] for m in power["months"]] == [False, False]
    assert [m["exposure_seconds"] for m in power["months"]] == [34 * DAY, 28 * DAY]
    assert [m["booked_seconds"] for m in power["months"]] == [int(1.5 * DAY), 14 * DAY]
    assert [m["utilization_percent"] for m in power["months"]] == [4.41, 50.0]
    assert [m["asset_count"] for m in power["months"]] == [2, 2]
    assert power["change_percentage_points"] == 45.59
    tool = _category(partial, "TOOL")
    assert [m["utilization_percent"] for m in tool["months"]] == [50.0, 50.0]
    assert tool["direction"] == "stable"
    assert tool["slope_percentage_points_per_month"] == 0.0

    filtered = trend.category_utilization_trend_report(store, START, END, category_code="TOOL")
    assert [row["category_code"] for row in filtered["categories"]] == ["TOOL"]
    assert filtered["categories"][0]["rank"] == 1
    assert filtered["totals"]["booked_seconds"] == 149 * DAY
    assert filtered["totals"]["category_count"] == 3

    north = trend.category_utilization_trend_report(store, START, END, depot_code="NORTH")
    assert [row["category_code"] for row in north["categories"]] == ["POWER", "EMPTY", "TOOL"]
    assert _category(north, "POWER")["booked_seconds"] == int(74.5 * DAY)
    assert _category(north, "TOOL")["asset_count"] == 0
    assert _category(north, "TOOL")["utilization_percent"] is None
    assert north["totals"]["asset_count"] == 3
    assert north["totals"]["exposure_seconds"] == 225 * DAY
    assert north["totals"]["utilization_percent"] == 33.11
    assert north["totals"]["best_category"] == "POWER"
    assert north["totals"]["worst_category"] == "POWER"

    limited = trend.category_utilization_trend_report(store, START, END, limit=1)
    assert [row["category_code"] for row in limited["categories"]] == ["TOOL"]
    assert limited["category_count"] == 1
    assert limited["truncated"] is True
    assert limited["totals"]["booked_seconds"] == 149 * DAY
    assert len(limited["fleet_months"]) == 3

    single = trend.category_utilization_trend(store, "POWER", START, END)
    assert single["category"]["rank"] == 2
    assert single["category"]["utilization_percent"] == 33.11
    assert single["totals"]["booked_seconds"] == 149 * DAY
    empty = trend.category_utilization_trend(store, "EMPTY", START, END)
    assert empty["category"]["rank"] == 3
    assert empty["category"]["band"] == "unrated"

    rows = trend.category_utilization_trend_rows(
        trend.category_utilization_trend_report(store, START, END)
    )
    assert len(rows) == 9
    assert rows[0]["category_code"] == "TOOL"
    assert rows[0]["rank"] == 1
    assert rows[0]["month"] == "2026-01"
    assert sum(row["booked_seconds"] for row in rows) == 149 * DAY
    assert sum(row["exposure_seconds"] for row in rows) == 405 * DAY
    with pytest.raises(ValidationError) as excinfo:
        trend.category_utilization_trend_rows({"categories": "nope"})
    assert excinfo.value.code == "bad_report"
    with pytest.raises(ValidationError) as excinfo:
        trend.category_utilization_trend_rows({"categories": [{"category_code": "POWER"}]})
    assert excinfo.value.code == "bad_report"


def test_offset_equivalence_and_empty_store(store: Store) -> None:
    _seed(store)
    offset = trend.category_utilization_trend_report(
        store, "2026-01-01T02:00:00+02:00", "2026-04-01T02:00:00+02:00"
    )
    assert offset["starts_at"] == START
    assert offset["ends_at"] == END
    assert offset["totals"]["booked_seconds"] == 149 * DAY


def test_empty_store(store: Store) -> None:
    report = trend.category_utilization_trend_report(store, START, END)
    assert report["categories"] == []
    assert report["category_count"] == 0
    assert report["totals"]["category_count"] == 0
    assert report["totals"]["asset_count"] == 0
    assert report["totals"]["utilization_percent"] is None
    assert report["totals"]["best_category"] is None
    assert report["totals"]["worst_category"] is None
    assert [m["utilization_percent"] for m in report["fleet_months"]] == [None, None, None]
    assert [m["share_of_fleet_booked_percent"] for m in report["fleet_months"]] == [
        None,
        None,
        None,
    ]


def test_validation(store: Store) -> None:
    _seed(store)
    with pytest.raises(ValidationError) as excinfo:
        trend.category_utilization_trend_report(store, END, START)
    assert excinfo.value.code == "bad_window"
    with pytest.raises(ValidationError) as excinfo:
        trend.category_utilization_trend_report(store, START, "2037-01-01T00:00:00Z")
    assert excinfo.value.code == "bad_window"
    with pytest.raises(ValidationError) as excinfo:
        trend.category_utilization_trend_report(store, "2026-01-01T00:00:00.500Z", END)
    assert excinfo.value.code == "bad_time"
    with pytest.raises(ValidationError) as excinfo:
        trend.category_utilization_trend_report(store, datetime(2026, 1, 1), END)
    assert excinfo.value.code == "bad_time"

    class OffsetLess(tzinfo):
        def utcoffset(self, dt: datetime | None) -> timedelta | None:
            return None

        def tzname(self, dt: datetime | None) -> str | None:
            return None

        def dst(self, dt: datetime | None) -> timedelta | None:
            return None

    with pytest.raises(ValidationError) as excinfo:
        trend.category_utilization_trend_report(
            store, datetime(2026, 1, 1, tzinfo=OffsetLess()), END
        )
    assert excinfo.value.code == "bad_time"
    for bad_limit in (0, True):
        with pytest.raises(ValidationError) as excinfo:
            trend.category_utilization_trend_report(store, START, END, limit=bad_limit)
        assert excinfo.value.code == "bad_int"
    with pytest.raises(ValidationError) as excinfo:
        trend.category_utilization_trend_report(store, START, END, limit=10**5000)
    assert excinfo.value.code == "bad_int"
    with pytest.raises(NotFoundError) as excinfo:
        trend.category_utilization_trend_report(store, START, END, category_code="NOWHERE")
    assert excinfo.value.code == "category_not_found"
    with pytest.raises(NotFoundError) as excinfo:
        trend.category_utilization_trend_report(store, START, END, depot_code="NOWHERE")
    assert excinfo.value.code == "depot_not_found"
    with pytest.raises(NotFoundError) as excinfo:
        trend.category_utilization_trend(store, "NOWHERE", START, END)
    assert excinfo.value.code == "category_not_found"
