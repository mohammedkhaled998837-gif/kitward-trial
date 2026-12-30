"""Depot staffing: exact workload demand against caller headcounts."""

from __future__ import annotations

from datetime import timedelta, tzinfo

import pytest

from conftest import (
    START,
    audit_count,
    insert_asset,
    insert_category,
    insert_customer,
    insert_depot,
    insert_maintenance_order,
    insert_reservation,
    insert_transfer,
    raises_code,
    stamp,
)
from kitward import depot_staffing
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

END = START + timedelta(days=10)
STAFF = {"NORTH": 1, "SOUTH": 0}


def _rental(
    store: Store,
    reservation_id: int,
    *,
    checkout_days: float,
    due_days: float,
    returned_days: float | None,
) -> int:
    cursor = store.connection.execute(
        "INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, "
        "status, deposit_held_cents, created_at) VALUES (?, ?, ?, ?, ?, 0, ?)",
        (
            reservation_id,
            stamp(START + timedelta(days=checkout_days)),
            stamp(START + timedelta(days=due_days)),
            stamp(START + timedelta(days=returned_days)) if returned_days is not None else None,
            "returned" if returned_days is not None else "out",
            stamp(START + timedelta(days=checkout_days)),
        ),
    )
    return int(cursor.lastrowid or 0)


def _hire(
    store: Store,
    customer: int,
    lines: list[tuple[int, int]],
    *,
    checkout_days: float,
    due_days: float,
    returned_days: float | None,
) -> int:
    reservation_id = insert_reservation(
        store,
        customer,
        lines,
        starts_at=stamp(START + timedelta(days=checkout_days)),
        ends_at=stamp(START + timedelta(days=due_days)),
        quoted_cents=10_000,
    )
    return _rental(
        store,
        reservation_id,
        checkout_days=checkout_days,
        due_days=due_days,
        returned_days=returned_days,
    )


def _job(store: Store, rental_id: int, kind: str, *, completed_days: float) -> None:
    store.connection.execute(
        "INSERT INTO deliveries(rental_id, kind, address, scheduled_at, status, "
        "fee_cents, created_at, completed_at) VALUES (?, ?, 'Site', ?, 'done', 0, ?, ?)",
        (
            rental_id,
            kind,
            stamp(START + timedelta(days=completed_days)),
            stamp(START),
            stamp(START + timedelta(days=completed_days)),
        ),
    )


def _inspection(store: Store, asset_id: int, *, days: float, hours: float = 0) -> None:
    store.connection.execute(
        "INSERT INTO inspections(asset_id, result, damage_cents, created_at) "
        "VALUES (?, 'pass', 0, ?)",
        (asset_id, stamp(START + timedelta(days=days, hours=hours))),
    )


@pytest.fixture()
def world(store: Store) -> Store:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    insert_depot(store, "EAST", active=0)
    category = insert_category(store, "POWER")
    customer = insert_customer(store, "CUST-1")
    gen1 = insert_asset(store, "GEN-1", north, category)
    gen2 = insert_asset(store, "GEN-2", north, category)
    drill = insert_asset(store, "DRILL-1", south, category)
    # Monday: four checkout lines and an inspection at NORTH.
    first = _hire(
        store,
        customer,
        [(gen1, 10_000), (gen2, 10_000)],
        checkout_days=0,
        due_days=2,
        returned_days=2,
    )
    _hire(store, customer, [(gen1, 10_000)], checkout_days=0, due_days=3, returned_days=3)
    _hire(store, customer, [(gen2, 10_000)], checkout_days=0, due_days=5, returned_days=None)
    # Tuesday: a cross-depot hire and its delivery touch both depots.
    cross = _hire(
        store,
        customer,
        [(gen1, 10_000), (drill, 10_000)],
        checkout_days=1,
        due_days=4,
        returned_days=4,
    )
    _job(store, cross, "delivery", completed_days=1)
    _job(store, first, "collection", completed_days=2)
    _inspection(store, gen1, days=0, hours=1)
    _inspection(store, drill, days=1)
    _inspection(store, gen2, days=7)
    insert_maintenance_order(
        store,
        gen1,
        stamp(START + timedelta(days=6)),
        "done",
        5_000,
        ends_at=stamp(START + timedelta(days=6, hours=4)),
    )
    insert_transfer(
        store,
        gen2,
        START + timedelta(days=8),
        START + timedelta(days=8, hours=2),
        "received",
        from_depot_id=north,
        to_depot_id=south,
    )
    return store


def test_staffing_exact(world: Store) -> None:
    before = audit_count(world)
    report = depot_staffing.staffing_report(world, START, END, STAFF)
    assert audit_count(world) == before
    assert report["window_days"] == 10.0
    assert report["depot_count"] == 3
    assert report["rated_count"] == 2
    assert report["unrated_count"] == 1
    north, south, east = report["depots"]
    assert (north["depot_code"], north["rank"]) == ("NORTH", 1)
    assert north["checkout_lines"] == 5
    assert north["return_lines"] == 4
    assert north["deliveries_done"] == 1
    assert north["collections_done"] == 1
    assert north["maintenance_done"] == 1
    assert north["inspections"] == 2
    assert north["transfers_out"] == 1
    assert north["transfers_in"] == 0
    assert north["counter_movements"] == 15
    assert north["demand_minutes"] == 530
    assert north["demand_hours"] == 8.83
    assert north["demand_minutes_per_day"] == 53.0
    assert north["demand_share_percent"] == 76.26
    assert north["staff"] == 1
    assert north["capacity_minutes"] == 4800.0
    assert north["utilisation_percent"] == 11.04
    assert north["headroom_minutes_at_target"] == 3070.0
    assert north["required_fte"] == 0.15
    assert north["recommended_staff"] == 1
    assert north["shortfall_staff"] == 0
    assert north["band"] == "slack"
    # Sunday's two-hour maintenance order is the busiest day.
    assert north["peak_date"] == "2026-02-08"
    assert north["peak_day_demand_minutes"] == 120
    assert north["peak_day_required_staff"] == 1
    assert north["peak_hour"] == "2026-02-08T09:00:00Z"
    assert north["peak_hour_demand_minutes"] == 120
    assert north["peak_hour_required_staff"] == 3
    assert north["active_days"] == 8
    assert north["reasons"] == ["peak_day_double_average", "peak_hour_above_staff"]

    assert (south["depot_code"], south["rank"]) == ("SOUTH", 2)
    assert south["demand_minutes"] == 165
    assert south["counter_movements"] == 5
    assert south["demand_share_percent"] == 23.74
    assert south["staff"] == 0
    assert south["capacity_minutes"] == 0.0
    assert south["utilisation_percent"] is None
    assert south["recommended_staff"] == 1
    assert south["shortfall_staff"] == 1
    assert south["band"] == "unstaffed"
    assert south["peak_date"] == "2026-02-03"
    assert south["peak_day_demand_minutes"] == 110
    assert "no_staff_on_duty" in south["reasons"]
    assert "below_recommended" in south["reasons"]

    assert (east["depot_code"], east["rank"]) == ("EAST", 3)
    assert east["demand_minutes"] == 0
    assert east["staff"] is None
    assert east["capacity_minutes"] is None
    assert east["utilisation_percent"] is None
    assert east["recommended_staff"] == 0
    assert east["shortfall_staff"] is None
    assert east["band"] == "unrated"
    assert east["peak_date"] is None
    assert east["reasons"] == ["inactive", "staff_unknown", "no_demand"]

    totals = report["totals"]
    assert totals["demand_minutes"] == 695
    assert totals["demand_hours"] == 11.58
    assert totals["counter_movements"] == 20
    assert totals["demand_minutes_per_day"] == 69.5
    assert totals["checkout_lines"] == 6
    assert totals["return_lines"] == 5
    assert totals["deliveries_done"] == 2
    assert totals["recommended_staff"] == 2
    assert totals["staff_known_depots"] == 2
    assert totals["total_staff"] == 1
    assert totals["known_staff_demand_minutes"] == 695
    assert totals["known_staff_capacity_minutes"] == 4800.0
    assert totals["known_staff_utilisation_percent"] == 14.48
    assert totals["shortfall_staff"] == 1
    assert totals["unstaffed_depots"] == 1
    assert totals["overloaded_depots"] == 0
    # The cross-depot delivery is attributed twice, distinct once.
    assert totals["distinct_deliveries_done"] == 1
    assert totals["distinct_checkout_lines"] == 6
    assert totals["distinct_transfers"] == 1
    assert totals["distinct_demand_minutes"] == 635

    # Per-task demand is totals counts times the handling map.
    assert totals["checkout_lines"] * report["handling_minutes"]["checkout_lines"] == 120
    assert totals["return_lines"] * report["handling_minutes"]["return_lines"] == 125
    assert report["handling_minutes"]["maintenance_done"] == 120

    by_weekday = {row["weekday"]: row for row in report["by_weekday"]}
    assert by_weekday["monday"]["demand_minutes"] == 140
    assert by_weekday["monday"]["occurrences"] == 2
    assert by_weekday["monday"]["average_demand_minutes"] == 70.0
    assert by_weekday["tuesday"]["demand_minutes"] == 250
    assert by_weekday["tuesday"]["average_demand_minutes"] == 125.0
    assert by_weekday["saturday"]["demand_minutes"] == 0
    assert by_weekday["sunday"]["demand_minutes"] == 120
    assert sum(row["demand_minutes"] for row in report["by_weekday"]) == 695


def test_bands_and_handling_override(world: Store) -> None:
    one_day = START + timedelta(days=1)
    overloaded = depot_staffing.staffing_report(
        world,
        START,
        one_day,
        {"NORTH": 1},
        handling_minutes={"checkout_lines": 200},
    )
    north = overloaded["depots"][0]
    assert north["demand_minutes"] == 830
    assert north["utilisation_percent"] == 172.92
    assert north["band"] == "overloaded"
    assert north["required_fte"] == 2.31
    assert north["recommended_staff"] == 3
    assert north["shortfall_staff"] == 2
    assert "demand_exceeds_capacity" in north["reasons"]
    assert overloaded["handling_minutes"]["checkout_lines"] == 200
    assert overloaded["handling_minutes"]["return_lines"] == 25

    stretched = depot_staffing.staffing_report(world, START, END, {"NORTH": 1}, shift_minutes=60)
    assert stretched["depots"][0]["utilisation_percent"] == 88.33
    assert stretched["depots"][0]["band"] == "stretched"
    balanced = depot_staffing.staffing_report(world, START, END, {"NORTH": 1}, shift_minutes=90)
    assert balanced["depots"][0]["utilisation_percent"] == 58.89
    assert balanced["depots"][0]["band"] == "balanced"
    idle = depot_staffing.staffing_report(world, START, END, {"EAST": 2})
    east = next(row for row in idle["depots"] if row["depot_code"] == "EAST")
    assert east["band"] == "idle"
    assert east["utilisation_percent"] == 0.0
    # No headcount mapping at all: every depot unrated, demand intact.
    unknown = depot_staffing.staffing_report(world, START, END)
    assert unknown["rated_count"] == 0
    assert unknown["totals"]["total_staff"] == 0
    assert unknown["totals"]["known_staff_utilisation_percent"] is None
    assert all(row["band"] == "unrated" for row in unknown["depots"])


def test_single_limit_rows_and_offset(world: Store) -> None:
    single = depot_staffing.depot_staffing(world, "SOUTH", START, END, STAFF)
    assert single["depot"]["depot_code"] == "SOUTH"
    assert single["depot"]["rank"] == 2
    assert single["totals"]["demand_minutes"] == 695
    limited = depot_staffing.staffing_report(world, START, END, STAFF, limit=1)
    assert [row["depot_code"] for row in limited["depots"]] == ["NORTH"]
    assert limited["totals"]["demand_minutes"] == 695
    only = depot_staffing.staffing_report(world, START, END, STAFF, depot_code="EAST")
    assert [row["depot_code"] for row in only["depots"]] == ["EAST"]
    assert only["depots"][0]["rank"] == 3
    rows = depot_staffing.staffing_rows(depot_staffing.staffing_report(world, START, END, STAFF))
    assert rows[0]["reasons"] == "peak_day_double_average;peak_hour_above_staff"
    assert rows[2]["reasons"] == "inactive;staff_unknown;no_demand"
    offset = depot_staffing.staffing_report(
        world, "2026-02-02T11:00:00+02:00", "2026-02-12T11:00:00+02:00", STAFF
    )
    assert offset["starts_at"] == "2026-02-02T09:00:00Z"
    assert offset["totals"]["demand_minutes"] == 695


def test_empty_store(store: Store) -> None:
    report = depot_staffing.staffing_report(store, START, START + timedelta(days=7))
    assert report["depot_count"] == 0
    assert report["depots"] == []
    assert report["totals"]["demand_minutes"] == 0
    assert report["totals"]["distinct_demand_minutes"] == 0
    assert all(row["demand_minutes"] == 0 for row in report["by_weekday"])
    monday = report["by_weekday"][0]
    assert monday["weekday"] == "monday"
    assert monday["occurrences"] == 2
    assert monday["average_demand_minutes"] == 0.0


def test_validation(world: Store) -> None:
    with raises_code(ValidationError, "bad_window"):
        depot_staffing.staffing_report(world, END, START)
    with raises_code(ValidationError, "bad_window"):
        depot_staffing.staffing_report(world, START, START + timedelta(days=3661))
    with raises_code(ValidationError, "bad_time"):
        depot_staffing.staffing_report(world, "2026-02-02T09:00:00.5Z", END)

    class OffsetLess(tzinfo):
        def utcoffset(self, dt: object) -> None:
            return None

    with raises_code(ValidationError, "bad_time"):
        depot_staffing.staffing_report(world, START.replace(tzinfo=OffsetLess()), END)
    with raises_code(ValidationError, "bad_int"):
        depot_staffing.staffing_report(world, START, END, limit=10**5000)
    with raises_code(ValidationError, "bad_int"):
        depot_staffing.staffing_report(world, START, END, target_utilization_percent=0)
    with raises_code(ValidationError, "bad_int"):
        depot_staffing.staffing_report(world, START, END, target_utilization_percent=10**5000)
    with raises_code(ValidationError, "bad_int"):
        depot_staffing.staffing_report(world, START, END, shift_minutes=59)
    with raises_code(NotFoundError, "depot_not_found"):
        depot_staffing.staffing_report(world, START, END, {"WEST": 1})
    with raises_code(ValidationError, "duplicate_depot"):
        depot_staffing.staffing_report(world, START, END, {"NORTH": 1, " NORTH ": 2})
    with raises_code(ValidationError, "bad_int"):
        depot_staffing.staffing_report(world, START, END, {"NORTH": -1})
    with raises_code(ValidationError, "bad_int"):
        depot_staffing.staffing_report(world, START, END, {"NORTH": True})
    with raises_code(ValidationError, "bad_int"):
        depot_staffing.staffing_report(world, START, END, {"NORTH": 10**5000})
    with raises_code(ValidationError, "bad_staffing"):
        depot_staffing.staffing_report(world, START, END, [("NORTH", 1)])  # type: ignore[arg-type]
    with raises_code(ValidationError, "bad_staffing"):
        depot_staffing.staffing_report(world, START, END, handling_minutes={"coffee": 5})
    with raises_code(ValidationError, "bad_int"):
        depot_staffing.staffing_report(world, START, END, handling_minutes={"inspections": -1})
    with raises_code(NotFoundError, "depot_not_found"):
        depot_staffing.depot_staffing(world, "WEST", START, END)
    with raises_code(ValidationError, "bad_report"):
        depot_staffing.staffing_rows({"depots": "nope"})
