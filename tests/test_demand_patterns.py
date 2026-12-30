"""Demand start/duration patterns, exact to the second and cent."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from conftest import (
    audit_count,
    insert_asset,
    insert_category,
    insert_customer,
    insert_depot,
    insert_reservation,
    raises_code,
)
from kitward.demand_patterns import demand_pattern_report, demand_pattern_rows
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

UTC = timezone.utc
DAY = 86400
START = "2026-01-01T00:00:00Z"
END = "2026-02-01T00:00:00Z"


def seed_world(store: Store) -> None:
    """Four January starts; draft/cancelled/outside starts excluded."""
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    lift = insert_category(store, "LIFT")
    insert_category(store, "EMPTY")
    cust1 = insert_customer(store, "CUST-1")
    cust2 = insert_customer(store, "CUST-2")
    gen1 = insert_asset(store, "GEN-1", north, power)
    gen2 = insert_asset(store, "GEN-2", north, power)
    saw = insert_asset(store, "SAW-1", south, lift)
    # Mon 5 Jan 09:00, two days, one asset.
    insert_reservation(
        store,
        cust1,
        [(gen1, 10000)],
        starts_at="2026-01-05T09:00:00Z",
        ends_at="2026-01-07T09:00:00Z",
        quoted_cents=20001,
    )
    # Mon 5 Jan 09:00, one day, two assets across depots/categories.
    insert_reservation(
        store,
        cust2,
        [(gen2, 10000), (saw, 5000)],
        starts_at="2026-01-05T09:00:00Z",
        ends_at="2026-01-06T09:00:00Z",
        quoted_cents=10001,
    )
    # Sat 10 Jan 18:00, fourteen days exactly.
    insert_reservation(
        store,
        cust1,
        [(gen1, 10000)],
        starts_at="2026-01-10T18:00:00Z",
        ends_at="2026-01-24T18:00:00Z",
        quoted_cents=140000,
        status="fulfilled",
    )
    # Sun 11 Jan 08:00, twelve hours.
    insert_reservation(
        store,
        cust2,
        [(saw, 5000)],
        starts_at="2026-01-11T08:00:00Z",
        ends_at="2026-01-11T20:00:00Z",
        quoted_cents=5000,
    )
    # Never demand: draft and cancelled starts inside the window.
    for status in ("draft", "cancelled", "expired"):
        insert_reservation(
            store,
            cust1,
            [(gen1, 10000)],
            starts_at="2026-01-05T09:00:00Z",
            ends_at="2026-01-20T09:00:00Z",
            quoted_cents=999999,
            status=status,
        )
    # Starts outside the half-open window belong to other cohorts.
    insert_reservation(
        store,
        cust1,
        [(gen1, 10000)],
        starts_at="2025-12-31T09:00:00Z",
        ends_at="2026-01-20T09:00:00Z",
        quoted_cents=999999,
    )
    insert_reservation(
        store,
        cust1,
        [(gen1, 10000)],
        starts_at=END,
        ends_at="2026-02-20T09:00:00Z",
        quoted_cents=999999,
    )


def by_key(rows: list[dict[str, Any]], key: str) -> dict[Any, dict[str, Any]]:
    return {row[key]: row for row in rows}


def test_totals_exact(store: Store) -> None:
    seed_world(store)
    report = demand_pattern_report(store, START, END)
    assert report["category_code"] is None
    assert report["depot_code"] is None
    assert report["peak_hour"] == 9
    assert report["peak_weekday"] == "Monday"
    assert report["modal_duration_band"] == "1_to_3d"
    assert report["totals"] == {
        "reservations": 4,
        "lines": 5,
        # 2 + 2x1 + 14 + 0.5 asset-days.
        "distinct_assets": 3,
        "distinct_customers": 2,
        "asset_seconds": 185 * DAY // 10,
        "asset_days": 18.5,
        "quoted_cents": 175002,
        # Durations 2d, 1d, 14d, 12h.
        "average_duration_seconds": 378000.0,
        "median_duration_seconds": 129600.0,
        "average_lines_per_reservation": 1.25,
        "average_quoted_cents": 43750.5,
        # 175002 / 18.5
        "quoted_cents_per_asset_day": 9459.57,
        "weekend_starts": 2,
        "weekend_start_share_percent": 50.0,
        # 09:00, 09:00 and 08:00 are business hours; 18:00 is not.
        "business_hours_starts": 3,
        "business_hours_start_share_percent": 75.0,
    }


def test_hour_and_weekday_buckets_exact(store: Store) -> None:
    seed_world(store)
    report = demand_pattern_report(store, START, END)
    assert len(report["hours"]) == 24
    hours = by_key(report["hours"], "hour")
    assert hours[9] == {
        "hour": 9,
        "reservations": 2,
        "reservation_share_percent": 50.0,
        "lines": 3,
        "asset_seconds": 4 * DAY,
        "asset_seconds_share_percent": 21.62,
        "quoted_cents": 30002,
        "quoted_share_percent": 17.14,
    }
    assert hours[8]["reservations"] == 1
    assert hours[8]["asset_seconds"] == DAY // 2
    assert hours[8]["quoted_cents"] == 5000
    assert hours[18]["reservations"] == 1
    assert hours[18]["asset_seconds"] == 14 * DAY
    assert hours[0]["reservations"] == 0
    assert hours[0]["reservation_share_percent"] == 0.0

    weekdays = by_key(report["weekdays"], "name")
    assert [row["name"] for row in report["weekdays"]] == [
        "Monday",
        "Tuesday",
        "Wednesday",
        "Thursday",
        "Friday",
        "Saturday",
        "Sunday",
    ]
    assert weekdays["Monday"]["weekday"] == 0
    assert weekdays["Monday"]["reservations"] == 2
    assert weekdays["Monday"]["quoted_cents"] == 30002
    assert weekdays["Saturday"]["reservations"] == 1
    assert weekdays["Sunday"]["asset_seconds"] == DAY // 2
    assert weekdays["Friday"]["reservations"] == 0
    for view in ("hours", "weekdays", "duration_bands"):
        rows = report[view]
        assert sum(row["reservations"] for row in rows) == 4
        assert sum(row["lines"] for row in rows) == 5
        assert sum(row["asset_seconds"] for row in rows) == 185 * DAY // 10
        assert sum(row["quoted_cents"] for row in rows) == 175002


def test_duration_bands_exact(store: Store) -> None:
    seed_world(store)
    report = demand_pattern_report(store, START, END)
    bands = by_key(report["duration_bands"], "band")
    assert [row["band"] for row in report["duration_bands"]] == [
        "under_1d",
        "1_to_3d",
        "3_to_7d",
        "7_to_14d",
        "14_to_30d",
        "over_30d",
    ]
    assert bands["under_1d"]["reservations"] == 1
    assert bands["under_1d"]["asset_seconds"] == DAY // 2
    assert bands["under_1d"]["quoted_cents"] == 5000
    # One day exactly and two days both land in 1_to_3d.
    assert bands["1_to_3d"]["reservations"] == 2
    assert bands["1_to_3d"]["lines"] == 3
    assert bands["1_to_3d"]["asset_seconds"] == 4 * DAY
    assert bands["1_to_3d"]["quoted_cents"] == 30002
    assert bands["3_to_7d"]["reservations"] == 0
    assert bands["7_to_14d"]["reservations"] == 0
    # Fourteen days exactly opens the 14_to_30d band.
    assert bands["14_to_30d"]["reservations"] == 1
    assert bands["14_to_30d"]["asset_seconds"] == 14 * DAY
    assert bands["over_30d"]["quoted_share_percent"] == 0.0


def test_category_and_depot_rollups_exact(store: Store) -> None:
    seed_world(store)
    report = demand_pattern_report(store, START, END)
    categories = by_key(report["by_category"], "category_code")
    # The 10001 quote splits 5001 to NORTH/GEN-2, 5000 to SOUTH/SAW-1.
    assert categories["POWER"] == {
        "category_code": "POWER",
        "reservations": 3,
        "reservation_share_percent": 75.0,
        "lines": 3,
        "asset_seconds": 17 * DAY,
        "asset_seconds_share_percent": 91.89,
        "quoted_cents": 165002,
        "quoted_share_percent": 94.29,
    }
    assert categories["LIFT"]["reservations"] == 2
    assert categories["LIFT"]["lines"] == 2
    assert categories["LIFT"]["asset_seconds"] == 3 * DAY // 2
    assert categories["LIFT"]["quoted_cents"] == 10000
    assert categories["EMPTY"]["reservations"] == 0
    assert categories["EMPTY"]["quoted_cents"] == 0
    depots = by_key(report["by_depot"], "depot_code")
    assert depots["NORTH"]["quoted_cents"] == 165002
    assert depots["SOUTH"]["quoted_cents"] == 10000
    for view in ("by_category", "by_depot"):
        rows = report[view]
        assert sum(row["lines"] for row in rows) == 5
        assert sum(row["asset_seconds"] for row in rows) == 185 * DAY // 10
        assert sum(row["quoted_cents"] for row in rows) == 175002


def test_category_filter_scopes_exactly(store: Store) -> None:
    seed_world(store)
    report = demand_pattern_report(store, START, END, category_code="LIFT")
    assert report["category_code"] == "LIFT"
    totals = report["totals"]
    assert totals["reservations"] == 2
    assert totals["lines"] == 2
    assert totals["distinct_assets"] == 1
    assert totals["distinct_customers"] == 1
    assert totals["asset_seconds"] == 3 * DAY // 2
    # Only the matching shares of the split quote count.
    assert totals["quoted_cents"] == 10000
    assert totals["average_duration_seconds"] == 64800.0
    assert totals["median_duration_seconds"] == 64800.0
    assert totals["weekend_starts"] == 1
    assert totals["business_hours_starts"] == 2
    # Ties break to the earliest hour, weekday and shortest band.
    assert report["peak_hour"] == 8
    assert report["peak_weekday"] == "Monday"
    assert report["modal_duration_band"] == "under_1d"
    categories = by_key(report["by_category"], "category_code")
    assert categories["POWER"]["quoted_cents"] == 0
    assert categories["LIFT"]["quoted_share_percent"] == 100.0


def test_depot_filter_and_offset_equivalence(store: Store) -> None:
    seed_world(store)
    by_depot = demand_pattern_report(store, START, END, depot_code="NORTH")
    assert by_depot["totals"]["reservations"] == 3
    assert by_depot["totals"]["quoted_cents"] == 165002
    assert by_depot["totals"]["asset_seconds"] == 17 * DAY
    offset = demand_pattern_report(
        store, "2026-01-01T02:00:00+02:00", datetime(2026, 2, 1, tzinfo=UTC)
    )
    plain = demand_pattern_report(store, START, END)
    assert offset == plain


def test_empty_store_and_rows(store: Store) -> None:
    insert_depot(store, "NORTH")
    insert_category(store, "POWER")
    report = demand_pattern_report(store, START, END)
    assert report["peak_hour"] is None
    assert report["peak_weekday"] is None
    assert report["modal_duration_band"] is None
    totals = report["totals"]
    assert totals["reservations"] == 0
    assert totals["average_duration_seconds"] is None
    assert totals["median_duration_seconds"] is None
    assert totals["quoted_cents_per_asset_day"] is None
    assert totals["weekend_start_share_percent"] is None
    assert report["hours"][9]["reservation_share_percent"] is None
    rows = demand_pattern_rows(report)
    # 24 hours + 7 weekdays + 6 bands + 1 category + 1 depot.
    assert len(rows) == 39
    assert rows[0]["dimension"] == "hour"
    assert rows[0]["bucket"] == 0
    with raises_code(ValidationError, "bad_report"):
        demand_pattern_rows({"hours": []})
    with raises_code(ValidationError, "bad_report"):
        demand_pattern_rows({})


def test_rows_flatten_seeded(store: Store) -> None:
    seed_world(store)
    rows = demand_pattern_rows(demand_pattern_report(store, START, END))
    # 24 + 7 + 6 + 3 categories + 2 depots.
    assert len(rows) == 42
    hour_nine = next(row for row in rows if row["dimension"] == "hour" and row["bucket"] == 9)
    assert hour_nine["reservations"] == 2
    assert hour_nine["quoted_cents"] == 30002
    band = next(
        row for row in rows if row["dimension"] == "duration_band" and row["bucket"] == "1_to_3d"
    )
    assert band["asset_seconds"] == 4 * DAY


def test_read_only(store: Store) -> None:
    seed_world(store)
    before = audit_count(store)
    demand_pattern_report(store, START, END)
    assert audit_count(store) == before


def test_validation_matrix(store: Store) -> None:
    seed_world(store)
    with raises_code(ValidationError, "bad_window"):
        demand_pattern_report(store, END, START)
    with raises_code(ValidationError, "bad_window"):
        demand_pattern_report(store, START, START)
    with raises_code(ValidationError, "bad_time"):
        demand_pattern_report(store, "2026-01-01T00:00:00.500Z", END)
    with raises_code(ValidationError, "bad_time"):
        demand_pattern_report(store, datetime(2026, 1, 1), END)
    with raises_code(ValidationError, "bad_time"):
        demand_pattern_report(store, datetime(2026, 1, 1, microsecond=1, tzinfo=UTC), END)
    with raises_code(ValidationError, "bad_window"):
        demand_pattern_report(store, START, "2037-01-01T00:00:00Z")
    with raises_code(NotFoundError, "category_not_found"):
        demand_pattern_report(store, START, END, category_code="NOPE")
    with raises_code(NotFoundError, "depot_not_found"):
        demand_pattern_report(store, START, END, depot_code="NOPE")
    # A window inside the cap is accepted even when empty of demand.
    far = demand_pattern_report(
        store, START, (datetime(2026, 1, 1, tzinfo=UTC) + timedelta(days=3660)).isoformat()
    )
    assert far["totals"]["reservations"] == 5
