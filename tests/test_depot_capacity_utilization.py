"""Depot capacity utilisation: exact yard occupancy over a window."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from conftest import (
    insert_asset,
    insert_category,
    insert_customer,
    insert_depot,
    insert_reservation,
    insert_transfer,
    raises_code,
)
from kitward import depot_capacity_utilization as utilization
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

UTC = timezone.utc
START = "2026-07-01T00:00:00Z"
END = "2026-07-11T00:00:00Z"
DAY = 86_400
LIMITS = {"NORTH": {"POWER": 1, "TOOL": 2}, "SOUTH": {"POWER": 2}, "EAST": {"POWER": 0}}


def _rental(
    store: Store, customer_id: int, asset_id: int, *, out: str, due: str, returned: str | None
) -> None:
    reservation_id = insert_reservation(
        store,
        customer_id,
        [(asset_id, 10000)],
        starts_at=out,
        ends_at=due,
        status="fulfilled",
        quoted_cents=10000,
    )
    store.connection.execute(
        "INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, status, "
        "created_at) VALUES (?, ?, ?, ?, ?, '2026-01-01T00:00:00Z')",
        (reservation_id, out, due, returned, "returned" if returned else "out"),
    )


def _world(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    insert_depot(store, "EAST")
    power = insert_category(store, "POWER")
    tool = insert_category(store, "TOOL")
    customer = insert_customer(store, "CUST-1")
    insert_asset(store, "GEN-1", north, power)
    gen2 = insert_asset(store, "GEN-2", north, power)
    gen3 = insert_asset(store, "GEN-3", north, power)
    drill = insert_asset(store, "DRILL-1", north, tool)
    insert_asset(store, "PUMP-1", south, power)
    lift = insert_asset(store, "LIFT-1", south, power)
    insert_asset(store, "SAW-1", south, tool, status="maintenance")
    insert_asset(store, "OLD-1", north, tool, status="retired")
    insert_asset(store, "FUTURE-1", north, power)
    store.connection.execute(
        "UPDATE assets SET created_at = '2026-07-06T00:00:00Z' WHERE id = ?", (lift,)
    )
    store.connection.execute(
        "UPDATE assets SET created_at = '2026-08-01T00:00:00Z' WHERE code = 'FUTURE-1'"
    )
    # GEN-2 returns mid-window; GEN-3 is out for the whole window.
    _rental(
        store,
        customer,
        gen2,
        out=START,
        due="2026-07-06T00:00:00Z",
        returned="2026-07-06T00:00:00Z",
    )
    _rental(
        store,
        customer,
        gen3,
        out="2026-06-25T00:00:00Z",
        due="2026-07-03T00:00:00Z",
        returned=None,
    )
    # DRILL-1 is in transit away from NORTH for two days, then received.
    insert_transfer(
        store,
        drill,
        datetime(2026, 7, 3, tzinfo=UTC),
        datetime(2026, 7, 5, tzinfo=UTC),
        "received",
        from_depot_id=north,
        to_depot_id=south,
    )


def _depot(report: dict[str, Any], code: str) -> dict[str, Any]:
    return next(row for row in report["depots"] if row["code"] == code)


def _cell(report: dict[str, Any], depot: str, category: str) -> dict[str, Any]:
    rows = _depot(report, depot)["categories"]
    return next(row for row in rows if row["category_code"] == category)


def test_yard_occupancy_exact(store: Store) -> None:
    _world(store)
    audit_before = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    report = utilization.capacity_utilization_report(store, START, END, LIMITS)
    audit_after = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert audit_before is not None and audit_after is not None
    assert audit_after["n"] == audit_before["n"]

    north_power = _cell(report, "NORTH", "POWER")
    assert north_power["asset_count"] == 3
    assert north_power["exposure_seconds"] == 30 * DAY
    assert north_power["occupied_seconds"] == 15 * DAY
    assert north_power["occupied_days"] == 15.0
    assert north_power["absent_seconds"] == 15 * DAY
    assert north_power["capacity_asset_seconds"] == 10 * DAY
    assert north_power["average_occupancy"] == 1.5
    assert north_power["peak_occupancy"] == 2
    assert north_power["peak_at"] == "2026-07-06T00:00:00Z"
    assert north_power["utilization_percent"] == 150.0
    assert north_power["peak_utilization_percent"] == 200.0
    assert north_power["over_limit_seconds"] == 5 * DAY
    assert north_power["over_limit_days"] == 5.0
    assert north_power["headroom_asset_days"] == -5.0
    assert north_power["band"] == "over_capacity"

    north_tool = _cell(report, "NORTH", "TOOL")
    assert north_tool["occupied_seconds"] == 8 * DAY
    assert north_tool["utilization_percent"] == 40.0
    assert north_tool["peak_occupancy"] == 1
    assert north_tool["peak_at"] == START
    assert north_tool["peak_utilization_percent"] == 50.0
    assert north_tool["band"] == "moderate"

    south_power = _cell(report, "SOUTH", "POWER")
    assert south_power["exposure_seconds"] == 15 * DAY
    assert south_power["occupied_seconds"] == 15 * DAY
    assert south_power["utilization_percent"] == 75.0
    assert south_power["peak_occupancy"] == 2
    assert south_power["peak_at"] == "2026-07-06T00:00:00Z"
    assert south_power["peak_utilization_percent"] == 100.0
    assert south_power["over_limit_seconds"] == 0
    assert south_power["band"] == "critical"

    south_tool = _cell(report, "SOUTH", "TOOL")
    assert south_tool["limit"] is None
    assert south_tool["occupied_seconds"] == 10 * DAY
    assert south_tool["utilization_percent"] is None
    assert south_tool["peak_utilization_percent"] is None
    assert south_tool["over_limit_seconds"] is None
    assert south_tool["band"] == "unlimited"

    east_power = _cell(report, "EAST", "POWER")
    assert east_power["asset_count"] == 0
    assert east_power["occupied_seconds"] == 0
    assert east_power["peak_occupancy"] == 0
    assert east_power["peak_at"] is None
    assert east_power["utilization_percent"] is None
    assert east_power["band"] == "zero_limit"
    assert [row["category_code"] for row in _depot(report, "EAST")["categories"]] == ["POWER"]


def test_depot_and_fleet_pools_reconcile(store: Store) -> None:
    _world(store)
    report = utilization.capacity_utilization_report(store, START, END, LIMITS)

    assert [row["code"] for row in report["depots"]] == ["NORTH", "SOUTH", "EAST"]
    north = _depot(report, "NORTH")
    assert north["rank"] == 1
    assert north["limited"]["limit"] == 3
    assert north["limited"]["occupied_seconds"] == 23 * DAY
    assert north["limited"]["utilization_percent"] == 76.67
    assert north["limited"]["peak_occupancy"] == 3
    assert north["limited"]["peak_at"] == "2026-07-06T00:00:00Z"
    assert north["limited"]["peak_utilization_percent"] == 100.0
    assert north["band"] == "critical"
    assert north["reasons"] == ["near_capacity"]

    south = _depot(report, "SOUTH")
    assert south["rank"] == 2
    assert south["limited"]["occupied_seconds"] == 15 * DAY
    assert south["total"]["occupied_seconds"] == 25 * DAY
    assert south["total"]["peak_occupancy"] == 3
    assert south["reasons"] == ["near_capacity", "unlimited_categories"]

    east = _depot(report, "EAST")
    assert east["rank"] == 3
    assert east["band"] == "zero_limit"
    assert east["reasons"] == ["empty_yard"]

    totals = report["totals"]
    assert totals["limited"]["limit"] == 5
    assert totals["limited"]["occupied_seconds"] == 38 * DAY
    assert totals["limited"]["utilization_percent"] == 76.0
    assert totals["limited"]["peak_occupancy"] == 5
    assert totals["limited"]["peak_utilization_percent"] == 100.0
    assert totals["total"]["asset_count"] == 7
    assert totals["total"]["exposure_seconds"] == 65 * DAY
    assert totals["total"]["occupied_seconds"] == 48 * DAY
    assert totals["total"]["absent_seconds"] == 17 * DAY
    assert totals["total"]["average_occupancy"] == 4.8
    assert totals["total"]["peak_occupancy"] == 6
    assert totals["out_on_hire_absent_seconds"] == 15 * DAY
    assert totals["in_transit_absent_seconds"] == 2 * DAY
    assert totals["retired_lost_count"] == 1
    assert totals["not_in_service_count"] == 1
    assert totals["over_capacity_depots"] == []
    assert totals["band_counts"]["critical"] == 2
    assert totals["band_counts"]["zero_limit"] == 1

    # Presence plus absence is exposure, cell by cell and in total.
    for depot in report["depots"]:
        for cell in depot["categories"]:
            assert cell["occupied_seconds"] + cell["absent_seconds"] == cell["exposure_seconds"]
    assert sum(day["occupied_seconds"] for day in report["by_day"]) == 48 * DAY
    assert [day["occupied_days"] for day in report["by_day"]] == [
        4.0,
        4.0,
        3.0,
        3.0,
        4.0,
        6.0,
        6.0,
        6.0,
        6.0,
        6.0,
    ]
    assert report["by_day"][0]["date"] == "2026-07-01"
    assert report["by_day"][5]["peak_occupancy"] == 6


def test_single_rows_filters_and_limit(store: Store) -> None:
    _world(store)
    single = utilization.depot_capacity_utilization(store, "SOUTH", START, END, LIMITS)
    assert single["rank"] == 2
    assert single["limited"]["utilization_percent"] == 75.0
    assert single["fleet_utilization_percent"] == 76.0
    assert single["fleet_peak_utilization_percent"] == 100.0

    report = utilization.capacity_utilization_report(store, START, END, LIMITS)
    rows = utilization.capacity_utilization_rows(report)
    assert [(row["depot_code"], row["category_code"]) for row in rows] == [
        ("NORTH", "POWER"),
        ("NORTH", "TOOL"),
        ("SOUTH", "POWER"),
        ("SOUTH", "TOOL"),
        ("EAST", "POWER"),
    ]
    assert sum(row["occupied_seconds"] for row in rows) == 48 * DAY
    with raises_code(ValidationError, "bad_report"):
        utilization.capacity_utilization_rows({"depots": "nope"})
    with raises_code(ValidationError, "bad_report"):
        utilization.capacity_utilization_rows({})

    limited = utilization.capacity_utilization_report(store, START, END, LIMITS, limit=1)
    assert [row["code"] for row in limited["depots"]] == ["NORTH"]
    assert limited["depot_count"] == 3
    assert limited["totals"]["total"]["occupied_seconds"] == 48 * DAY

    north_only = utilization.capacity_utilization_report(
        store, START, END, LIMITS, depot_code="NORTH"
    )
    assert [row["code"] for row in north_only["depots"]] == ["NORTH"]
    assert north_only["totals"]["total"]["occupied_seconds"] == 23 * DAY
    assert sum(day["occupied_seconds"] for day in north_only["by_day"]) == 23 * DAY

    power_only = utilization.capacity_utilization_report(
        store, START, END, LIMITS, category_code="POWER"
    )
    assert power_only["totals"]["total"]["occupied_seconds"] == 30 * DAY
    assert power_only["totals"]["limited"]["limit"] == 3
    assert power_only["totals"]["limited"]["utilization_percent"] == 100.0
    assert power_only["totals"]["limited"]["peak_occupancy"] == 4
    assert power_only["totals"]["limited"]["over_limit_seconds"] == 5 * DAY


def test_offset_equivalence_and_empty_store(store: Store) -> None:
    _world(store)
    shifted = utilization.capacity_utilization_report(
        store, "2026-07-01T02:00:00+02:00", "2026-07-11T02:00:00+02:00", LIMITS
    )
    assert shifted["starts_at"] == START
    assert shifted["totals"]["total"]["occupied_seconds"] == 48 * DAY

    unlimited = utilization.capacity_utilization_report(store, START, END, {})
    assert unlimited["totals"]["limited"]["limit"] is None
    assert unlimited["totals"]["total"]["occupied_seconds"] == 48 * DAY


def test_empty_store_unrated(store: Store) -> None:
    report = utilization.capacity_utilization_report(store, START, END, {})
    assert report["depots"] == []
    assert report["totals"]["limited"]["limit"] is None
    assert report["totals"]["limited"]["utilization_percent"] is None
    assert report["totals"]["band"] == "unlimited"
    assert [day["occupied_seconds"] for day in report["by_day"]] == [0] * 10


def test_validation(store: Store) -> None:
    _world(store)
    with raises_code(ValidationError, "bad_window"):
        utilization.capacity_utilization_report(store, END, START, LIMITS)
    with raises_code(ValidationError, "bad_window"):
        utilization.capacity_utilization_report(store, START, START, LIMITS)
    with raises_code(ValidationError, "bad_time"):
        utilization.capacity_utilization_report(store, "2026-07-01T00:00:00.500Z", END, LIMITS)
    with raises_code(ValidationError, "bad_time"):
        utilization.capacity_utilization_report(
            store, datetime(2026, 7, 1), datetime(2026, 7, 11, tzinfo=UTC), LIMITS
        )
    with raises_code(ValidationError, "bad_time"):
        utilization.capacity_utilization_report(store, 10**5000, END, LIMITS)  # type: ignore[arg-type]
    with raises_code(ValidationError, "bad_int"):
        utilization.capacity_utilization_report(store, START, END, LIMITS, limit=10**5000)
    with raises_code(ValidationError, "bad_int"):
        utilization.capacity_utilization_report(store, START, END, LIMITS, limit=True)
    with raises_code(ValidationError, "bad_limits"):
        utilization.capacity_utilization_report(store, START, END, {"NORTH": {"POWER": 10**5000}})
    with raises_code(ValidationError, "bad_limits"):
        utilization.capacity_utilization_report(store, START, END, {"NORTH": {"POWER": -1}})
    with raises_code(NotFoundError, "depot_not_found"):
        utilization.capacity_utilization_report(store, START, END, {"WEST": {"POWER": 1}})
    with raises_code(NotFoundError, "category_not_found"):
        utilization.capacity_utilization_report(store, START, END, {"NORTH": {"LIFT": 1}})
    with raises_code(NotFoundError, "depot_not_found"):
        utilization.capacity_utilization_report(store, START, END, LIMITS, depot_code="WEST")
    with raises_code(NotFoundError, "category_not_found"):
        utilization.capacity_utilization_report(store, START, END, LIMITS, category_code="LIFT")
    with raises_code(NotFoundError, "depot_not_found"):
        utilization.depot_capacity_utilization(store, "WEST", START, END, LIMITS)
    # A window past the cap is refused, not silently clipped.
    far = (datetime(2026, 7, 1, tzinfo=UTC) + timedelta(days=3661)).isoformat()
    with raises_code(ValidationError, "bad_window"):
        utilization.capacity_utilization_report(store, START, far, LIMITS)


@pytest.mark.parametrize("limit", [0, -1, 1001])
def test_limit_bounds(store: Store, limit: int) -> None:
    _world(store)
    with raises_code(ValidationError, "bad_int"):
        utilization.capacity_utilization_report(store, START, END, LIMITS, limit=limit)
