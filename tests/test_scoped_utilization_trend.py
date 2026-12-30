"""Category and depot utilisation trend: exact asset-seconds, points, splits.

One parametrized suite per scope; the seeded world and every expected
number are the ones the two single-scope suites asserted.
"""

from __future__ import annotations

from typing import Any

import pytest

from conftest import (
    assert_counts,
    assert_direction_counts,
    assert_month_fields,
    assert_trend_validation,
    entry_codes,
    raises_code,
)
from kitward.category_utilization_trend import (
    category_utilization_trend,
    category_utilization_trend_report,
    category_utilization_trend_rows,
)
from kitward.depot_utilization_trend import (
    depot_utilization_trend,
    depot_utilization_trend_report,
    depot_utilization_trend_rows,
)
from kitward.errors import ValidationError
from kitward.store import Store
from scoped_trend_seeders import seed_scoped_utilization_world
from trend_seeders import assert_trend_unknown, scoped, trend_scopes

DAY = 86_400
START = "2026-01-01T00:00:00Z"
END = "2026-04-01T00:00:00Z"

SCOPES = trend_scopes(
    (
        category_utilization_trend_report,
        category_utilization_trend,
        category_utilization_trend_rows,
    ),
    (depot_utilization_trend_report, depot_utilization_trend, depot_utilization_trend_rows),
)


@pytest.fixture(params=["category", "depot"])
def scope(request: pytest.FixtureRequest) -> dict[str, Any]:
    return SCOPES[request.param]


def _entry(report: dict, code: str, scope: dict[str, Any]) -> dict:
    return next(row for row in report[scope["entries"]] if row[scope["code"]] == code)


def _seed(store: Store, scope: dict[str, Any]) -> None:
    seed_scoped_utilization_world(store, scope["name"], START, END)


def test_scoped_trend_is_exact(store: Store, scope: dict[str, Any]) -> None:
    _seed(store, scope)
    before = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    report = scope["report"](store, START, END)
    after = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert before is not None and after is not None and before["n"] == after["n"]
    assert [row[scope["code"]] for row in report[scope["entries"]]] == scoped(
        scope, ["TOOL", "POWER", "EMPTY"], ["SOUTH", "NORTH", "EAST", "WEST"]
    )
    assert report[scope["count"]] == scoped(scope, 3, 4)
    assert report["truncated"] is False
    first = _entry(report, scoped(scope, "POWER", "NORTH"), scope)
    assert first["rank"] == 2
    assert first["asset_count"] == 3
    if scope["name"] == "category":
        assert first["depot_count"] == 1
    assert [m["month"] for m in first["months"]] == ["2026-01", "2026-02", "2026-03"]
    assert all(m["complete"] for m in first["months"])
    assert [m["exposure_seconds"] for m in first["months"]] == [62 * DAY, 70 * DAY, 93 * DAY]
    assert_month_fields(first["months"], booked_seconds=[int(15.5 * DAY), 28 * DAY, 31 * DAY])
    assert [m["maintenance_seconds"] for m in first["months"]] == [31 * DAY, 0, 0]
    assert [m["transfer_seconds"] for m in first["months"]] == [0, 7 * DAY, 0]
    assert [m["idle_seconds"] for m in first["months"]] == [int(15.5 * DAY), 35 * DAY, 62 * DAY]
    assert [m["utilization_percent"] for m in first["months"]] == [25.0, 40.0, 33.33]
    assert [m["delta_percentage_points"] for m in first["months"]] == [None, 15.0, -6.67]
    assert [m["share_of_fleet_booked_percent"] for m in first["months"]] == [33.33, 50.0, 66.67]
    assert [m["asset_count"] for m in first["months"]] == [2, 3, 3]
    assert [m["active_assets"] for m in first["months"]] == [1, 2, 1]
    assert [m["idle_assets"] for m in first["months"]] == [1, 1, 2]
    assert [m["reservation_lines"] for m in first["months"]] == [2, 2, 1]
    assert first["exposure_seconds"] == 225 * DAY
    assert first["booked_seconds"] == int(74.5 * DAY)
    assert first["idle_seconds"] == int(112.5 * DAY)
    assert first["utilization_percent"] == 33.11
    assert first["band"] == "moderate"
    assert first["first_month_percent"] == 25.0
    assert first["last_month_percent"] == 33.33
    assert first["change_percentage_points"] == 8.33
    assert first["slope_percentage_points_per_month"] == 4.17
    assert first["momentum_percentage_points"] == 11.2
    assert first["direction"] == "improving"
    assert first["peak_month"] == "2026-02"
    assert first["trough_month"] == "2026-01"
    assert first["active_months"] == 3
    assert first["idle_months"] == 0
    assert first["reasons"] == []
    second = _entry(report, scoped(scope, "TOOL", "SOUTH"), scope)
    assert second["rank"] == 1
    if scope["name"] == "category":
        assert second["asset_count"] == 2
        assert second["depot_count"] == 1
    assert [m["exposure_seconds"] for m in second["months"]] == [62 * DAY, 56 * DAY, 62 * DAY]
    assert [m["booked_seconds"] for m in second["months"]] == [31 * DAY, 28 * DAY, int(15.5 * DAY)]
    assert [m["idle_seconds"] for m in second["months"]] == [31 * DAY, 28 * DAY, int(46.5 * DAY)]
    assert [m["utilization_percent"] for m in second["months"]] == [50.0, 50.0, 25.0]
    assert [m["delta_percentage_points"] for m in second["months"]] == [None, 0.0, -25.0]
    assert [m["share_of_fleet_booked_percent"] for m in second["months"]] == [66.67, 50.0, 33.33]
    assert [m["reservation_lines"] for m in second["months"]] == [1, 1, 1]
    assert second["exposure_seconds"] == 180 * DAY
    assert second["booked_seconds"] == int(74.5 * DAY)
    assert second["utilization_percent"] == 41.39
    assert second["band"] == "moderate"
    assert second["change_percentage_points"] == -25.0
    assert second["slope_percentage_points_per_month"] == -12.5
    assert second["momentum_percentage_points"] == -13.14
    assert second["direction"] == "declining"
    assert second["peak_month"] == "2026-01"
    assert second["trough_month"] == "2026-03"
    assert second["reasons"] == ["declining"]
    if scope["name"] == "category":
        empty = _entry(report, "EMPTY", scope)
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
    else:
        east = _entry(report, "EAST", scope)
        assert east["rank"] == 3
        assert east["asset_count"] == 0
        assert east["exposure_seconds"] == 0
        assert east["utilization_percent"] is None
        assert east["band"] == "unrated"
        assert east["direction"] == "insufficient_data"
        assert east["peak_month"] is None
        assert [m["utilization_percent"] for m in east["months"]] == [None, None, None]
        assert [m["share_of_fleet_booked_percent"] for m in east["months"]] == [0.0, 0.0, 0.0]
        assert east["reasons"] == ["no_rentable_assets"]
        west = _entry(report, "WEST", scope)
        assert west["rank"] == 4
        assert west["active"] is False
        assert west["reasons"] == ["inactive_depot", "no_rentable_assets"]

    for entry in report[scope["entries"]]:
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
            entry["months"][index]["booked_seconds"] for entry in report[scope["entries"]]
        )
        assert month["exposure_seconds"] == sum(
            entry["months"][index]["exposure_seconds"] for entry in report[scope["entries"]]
        )

    totals = report["totals"]
    assert totals[scope["count"]] == scoped(scope, 3, 4)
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
    if scope["name"] == "category":
        assert_counts(
            totals, "band_counts", high=0, healthy=0, moderate=2, low=0, idle=0, unrated=1
        )
        assert_direction_counts(totals, improving=1, stable=0, declining=1, insufficient_data=1)
        assert totals["best_category"] == "TOOL"
        assert totals["worst_category"] == "POWER"
    else:
        assert_counts(
            totals, "band_counts", high=0, healthy=0, moderate=2, low=0, idle=0, unrated=2
        )
        assert_direction_counts(totals, improving=1, stable=0, declining=1, insufficient_data=2)
        assert totals["best_depot"] == "SOUTH"
        assert totals["worst_depot"] == "NORTH"


def test_partial_months_filters_limit_and_single(store: Store, scope: dict[str, Any]) -> None:
    _seed(store, scope)
    partial = scope["report"](store, "2026-01-15T00:00:00Z", "2026-02-15T00:00:00Z")
    first = _entry(partial, scoped(scope, "POWER", "NORTH"), scope)
    assert [m["complete"] for m in first["months"]] == [False, False]
    assert [m["exposure_seconds"] for m in first["months"]] == [34 * DAY, 28 * DAY]
    assert [m["booked_seconds"] for m in first["months"]] == [int(1.5 * DAY), 14 * DAY]
    assert [m["utilization_percent"] for m in first["months"]] == [4.41, 50.0]
    assert [m["asset_count"] for m in first["months"]] == [2, 2]
    assert first["change_percentage_points"] == 45.59
    second = _entry(partial, scoped(scope, "TOOL", "SOUTH"), scope)
    assert [m["utilization_percent"] for m in second["months"]] == [50.0, 50.0]
    assert second["direction"] == "stable"
    assert second["slope_percentage_points_per_month"] == 0.0
    if scope["name"] == "category":
        filtered = scope["report"](store, START, END, category_code="TOOL")
        assert [row[scope["code"]] for row in filtered[scope["entries"]]] == ["TOOL"]
    else:
        filtered = scope["report"](store, START, END, depot_code="SOUTH")
        assert [row[scope["code"]] for row in filtered[scope["entries"]]] == ["SOUTH"]
    assert filtered[scope["entries"]][0]["rank"] == 1
    assert filtered["totals"]["booked_seconds"] == 149 * DAY
    if scope["name"] == "category":
        assert filtered["totals"][scope["count"]] == 3

        north = scope["report"](store, START, END, depot_code="NORTH")
        assert [row[scope["code"]] for row in north[scope["entries"]]] == ["POWER", "EMPTY", "TOOL"]
        assert _entry(north, "POWER", scope)["booked_seconds"] == int(74.5 * DAY)
        assert _entry(north, "TOOL", scope)["asset_count"] == 0
        assert _entry(north, "TOOL", scope)["utilization_percent"] is None
        assert north["totals"]["asset_count"] == 3
        assert north["totals"]["exposure_seconds"] == 225 * DAY
        assert north["totals"]["utilization_percent"] == 33.11
        assert north["totals"]["best_category"] == "POWER"
        assert north["totals"]["worst_category"] == "POWER"
    else:
        assert filtered["totals"][scope["count"]] == 4

        power = scope["report"](store, START, END, category_code="POWER")
        assert entry_codes(power, scope["entries"], scope["code"]) == [
            "NORTH",
            "EAST",
            "SOUTH",
            "WEST",
        ]
        assert _entry(power, "NORTH", scope)["booked_seconds"] == int(74.5 * DAY)
        assert _entry(power, "SOUTH", scope)["asset_count"] == 0
        assert _entry(power, "SOUTH", scope)["utilization_percent"] is None
        assert power["totals"]["asset_count"] == 3
        assert power["totals"]["exposure_seconds"] == 225 * DAY
        assert power["totals"]["utilization_percent"] == 33.11
        assert power["totals"]["best_depot"] == "NORTH"
        assert power["totals"]["worst_depot"] == "NORTH"

    limited = scope["report"](store, START, END, limit=1)
    assert [row[scope["code"]] for row in limited[scope["entries"]]] == scoped(
        scope, ["TOOL"], ["SOUTH"]
    )
    assert limited[scope["count"]] == 1
    assert limited["truncated"] is True
    assert limited["totals"]["booked_seconds"] == 149 * DAY
    assert len(limited["fleet_months"]) == 3
    if scope["name"] == "category":
        single = scope["trend"](store, "POWER", START, END)
        assert single["category"]["rank"] == 2
        assert single["category"]["utilization_percent"] == 33.11
    else:
        single = scope["trend"](store, "NORTH", START, END)
        assert single["depot"]["rank"] == 2
        assert single["depot"]["utilization_percent"] == 33.11
    assert single["totals"]["booked_seconds"] == 149 * DAY
    if scope["name"] == "category":
        empty = scope["trend"](store, "EMPTY", START, END)
        assert empty["category"]["rank"] == 3
        assert empty["category"]["band"] == "unrated"
    else:
        empty = scope["trend"](store, "EAST", START, END)
        assert empty["depot"]["rank"] == 3
        assert empty["depot"]["band"] == "unrated"

    rows = scope["rows"](scope["report"](store, START, END))
    assert len(rows) == scoped(scope, 9, 12)
    assert rows[0][scope["code"]] == scoped(scope, "TOOL", "SOUTH")
    assert rows[0]["rank"] == 1
    assert rows[0]["month"] == "2026-01"
    assert sum(row["booked_seconds"] for row in rows) == 149 * DAY
    assert sum(row["exposure_seconds"] for row in rows) == 405 * DAY
    with raises_code(ValidationError, "bad_report"):
        scope["rows"]({scope["entries"]: "nope"})
    code = "POWER" if scope["name"] == "category" else "NORTH"
    with raises_code(ValidationError, "bad_report"):
        scope["rows"]({scope["entries"]: [{scope["code"]: code}]})


def test_offset_equivalence_and_empty_store(store: Store, scope: dict[str, Any]) -> None:
    _seed(store, scope)
    offset = scope["report"](store, "2026-01-01T02:00:00+02:00", "2026-04-01T02:00:00+02:00")
    assert offset["starts_at"] == START
    assert offset["ends_at"] == END
    assert offset["totals"]["booked_seconds"] == 149 * DAY


def test_empty_store(store: Store, scope: dict[str, Any]) -> None:
    report = scope["report"](store, START, END)
    assert report[scope["entries"]] == []
    assert report[scope["count"]] == 0
    assert report["totals"][scope["count"]] == 0
    assert report["totals"]["asset_count"] == 0
    assert report["totals"]["utilization_percent"] is None
    assert report["totals"][f"best_{scope['name']}"] is None
    assert report["totals"][f"worst_{scope['name']}"] is None
    assert [m["utilization_percent"] for m in report["fleet_months"]] == [None, None, None]
    assert_month_fields(report["fleet_months"], share_of_fleet_booked_percent=[None, None, None])


def test_validation(store: Store, scope: dict[str, Any]) -> None:
    _seed(store, scope)
    assert_trend_validation(scope["report"], store, START, END)
    assert_trend_unknown(
        store,
        START,
        END,
        "NOWHERE",
        single=scope["trend"],
        entity=scope["singular"],
        report=scope["report"],
        filters=(scope["name"], scope["other"]),
    )
