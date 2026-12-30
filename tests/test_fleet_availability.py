"""Fleet availability, exact from block instants."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone, tzinfo

import pytest

from conftest import (
    audit_count,
    insert_asset,
    insert_category,
    insert_customer,
    insert_depot,
    insert_maintenance_order,
    insert_reservation,
    raises_code,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.fleet_availability import (
    asset_availability,
    availability_rows,
    fleet_availability_report,
)
from kitward.store import Store

AS_OF = "2026-07-01T09:00:00Z"


def _out_rental(
    store: Store, rental_id: int, customer_id: int, asset_id: int, checked_out: str, due: str
) -> None:
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO reservations(id, customer_id, starts_at, ends_at, status, created_at) "
            "VALUES (?, ?, ?, ?, 'fulfilled', '2026-01-01T00:00:00Z')",
            (rental_id, customer_id, checked_out, due),
        )
        conn.execute(
            "INSERT INTO reservation_lines(reservation_id, asset_id, daily_rate_cents, "
            "deposit_cents) VALUES (?, ?, 10000, 0)",
            (rental_id, asset_id),
        )
        conn.execute(
            "INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, returned_at, "
            "status, deposit_held_cents, created_at) "
            "VALUES (?, ?, ?, ?, NULL, 'out', 0, '2026-01-01T00:00:00Z')",
            (rental_id, rental_id, checked_out, due),
        )


def _seed(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    tool = insert_category(store, "TOOL")
    customer = insert_customer(store, "CUST-1")
    free = insert_asset(store, "FREE-1", north, power, replacement_cents=100_000)
    out = insert_asset(store, "OUT-1", north, power, replacement_cents=200_000)
    booked = insert_asset(store, "BOOKED-1", north, tool, replacement_cents=300_000)
    reserved = insert_asset(store, "RESERVED-1", north, tool, replacement_cents=400_000)
    late = insert_asset(store, "LATE-1", south, tool, replacement_cents=500_000)
    maint = insert_asset(
        store, "MAINT-1", south, tool, replacement_cents=600_000, status="maintenance"
    )
    transit = insert_asset(store, "TRANSIT-1", south, power, replacement_cents=700_000)
    insert_asset(store, "RET-1", south, power, replacement_cents=800_000, status="retired")
    future = insert_asset(store, "FUTURE-1", north, power, replacement_cents=900_000)
    store.connection.execute(
        "UPDATE assets SET created_at = '2027-01-01T09:00:00Z' WHERE id = ?", (future,)
    )
    _out_rental(store, 1, customer, out, "2026-06-29T09:00:00Z", "2026-07-03T09:00:00Z")
    _out_rental(store, 2, customer, late, "2026-06-28T09:00:00Z", "2026-06-30T09:00:00Z")
    insert_reservation(
        store,
        customer,
        [(booked, 10_000)],
        starts_at="2026-07-02T09:00:00Z",
        ends_at="2026-07-04T09:00:00Z",
        quoted_cents=20_000,
    )
    insert_reservation(
        store,
        customer,
        [(reserved, 10_000)],
        starts_at="2026-07-01T00:00:00Z",
        ends_at="2026-07-02T09:00:00Z",
        quoted_cents=10_000,
    )
    # A draft never blocks: FREE-1 stays free the whole horizon.
    insert_reservation(
        store,
        customer,
        [(free, 10_000)],
        starts_at="2026-07-02T09:00:00Z",
        ends_at="2026-07-03T09:00:00Z",
        status="draft",
        quoted_cents=10_000,
    )
    insert_maintenance_order(
        store, maint, "2026-06-30T09:00:00Z", "in_progress", 5_000, ends_at="2026-07-02T09:00:00Z"
    )
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO transfers(asset_id, from_depot_id, to_depot_id, starts_at, ends_at, "
            "status, created_at) VALUES (?, ?, ?, '2026-06-30T09:00:00Z', "
            "'2026-07-01T21:00:00Z', 'in_transit', '2026-01-01T00:00:00Z')",
            (transit, south, north),
        )


def test_fleet_availability_exact(store: Store) -> None:
    _seed(store)
    before = audit_count(store)
    report = fleet_availability_report(store, as_of=AS_OF, horizon_days=7)
    assert audit_count(store) == before  # read-only
    assert report["as_of"] == AS_OF
    assert report["horizon_ends_at"] == "2026-07-08T09:00:00Z"
    assert [entry["asset_code"] for entry in report["assets"]] == [
        "FREE-1",
        "BOOKED-1",
        "TRANSIT-1",
        "MAINT-1",
        "RESERVED-1",
        "LATE-1",
        "OUT-1",
    ]
    by_code = {entry["asset_code"]: entry for entry in report["assets"]}
    free = by_code["FREE-1"]
    assert free["state"] == "available" and free["available_now"] is True
    assert free["available_days"] == 7.0 and free["availability_percent"] == 100.0
    assert free["free_until"] is None and free["next_block_at"] is None
    assert free["reasons"] == ["available", "no_blocks"]
    booked = by_code["BOOKED-1"]
    assert booked["state"] == "available"
    assert booked["free_until"] == "2026-07-02T09:00:00Z"
    assert booked["available_days"] == 5.0 and booked["longest_free_days"] == 4.0
    transit = by_code["TRANSIT-1"]
    assert transit["state"] == "in_transit"
    assert transit["blocked_until"] == "2026-07-01T21:00:00Z"
    assert transit["available_from"] == "2026-07-01T21:00:00Z"
    assert transit["available_days"] == 6.5
    maint = by_code["MAINT-1"]
    assert maint["state"] == "in_maintenance" and maint["overdue"] is False
    assert maint["available_from"] == "2026-07-02T09:00:00Z"
    assert maint["available_days"] == 6.0 and maint["longest_free_days"] == 6.0
    reserved = by_code["RESERVED-1"]
    assert reserved["state"] == "reserved"
    assert reserved["available_from"] == "2026-07-02T09:00:00Z"
    assert reserved["available_days"] == 6.0
    late = by_code["LATE-1"]
    assert late["state"] == "out_on_hire" and late["overdue"] is True
    assert late["blocked_until"] == "2026-06-30T09:00:00Z"
    assert late["available_from"] is None and late["available_days"] == 0.0
    out = by_code["OUT-1"]
    # Unreturned: due is the expectation, the horizon stays blocked.
    assert out["blocked_until"] == "2026-07-03T09:00:00Z" and out["overdue"] is False
    assert out["available_from"] is None and out["availability_percent"] == 0.0

    totals = report["totals"]
    assert totals["asset_count"] == 7
    assert totals["state_counts"] == {
        "available": 2,
        "reserved": 1,
        "transfer_planned": 0,
        "in_transit": 1,
        "in_maintenance": 1,
        "out_on_hire": 2,
    }
    assert totals["available_now_count"] == 2
    assert totals["available_now_percent"] == 28.57
    assert totals["overdue_count"] == 1
    assert totals["available_asset_days"] == 30.5
    assert totals["capacity_asset_days"] == 49.0
    assert totals["availability_percent"] == 62.24
    assert totals["replacement_cents"] == 2_800_000
    assert totals["available_replacement_cents"] == 400_000
    assert totals["tightest_date"] == "2026-07-01"
    assert totals["tightest_availability_percent"] == 31.43
    assert totals["excluded_not_in_service"] == 1
    assert totals["excluded_retired_count"] == 1
    assert totals["excluded_lost_count"] == 0
    assert totals["excluded_replacement_cents"] == 800_000

    daily = {day["date"]: day for day in report["daily"]}
    assert len(daily) == 8  # partial first and last UTC days
    first = daily["2026-07-01"]
    assert first["capacity_asset_days"] == 4.38  # 7 assets x 15 hours
    assert first["available_asset_days"] == 1.38
    assert first["availability_percent"] == 31.43
    assert first["fully_available_count"] == 2
    assert first["partially_available_count"] == 1
    assert first["unavailable_count"] == 4
    assert daily["2026-07-02"]["available_asset_days"] == 3.63
    assert daily["2026-07-02"]["availability_percent"] == 51.79
    assert daily["2026-07-03"]["available_asset_days"] == 4.0
    assert daily["2026-07-04"]["available_asset_days"] == 4.63
    assert daily["2026-07-05"]["availability_percent"] == 71.43
    last = daily["2026-07-08"]
    assert last["capacity_asset_days"] == 2.63  # 7 assets x 9 hours
    assert last["available_asset_days"] == 1.88

    depots = {row["depot_code"]: row for row in report["by_depot"]}
    assert depots["NORTH"]["asset_count"] == 4
    assert depots["NORTH"]["available_now_count"] == 2
    assert depots["NORTH"]["available_asset_days"] == 18.0
    assert depots["NORTH"]["availability_percent"] == 64.29
    assert depots["SOUTH"]["asset_count"] == 3
    assert depots["SOUTH"]["available_now_count"] == 0
    assert depots["SOUTH"]["available_asset_days"] == 12.5
    assert depots["SOUTH"]["availability_percent"] == 59.52
    categories = {row["category_code"]: row for row in report["by_category"]}
    assert categories["POWER"]["available_asset_days"] == 13.5
    assert categories["POWER"]["availability_percent"] == 64.29
    assert categories["TOOL"]["available_asset_days"] == 17.0
    assert categories["TOOL"]["availability_percent"] == 60.71


def test_filters_limit_single_and_rows(store: Store) -> None:
    _seed(store)
    north = fleet_availability_report(store, as_of=AS_OF, horizon_days=7, depot_code="NORTH")
    assert north["totals"]["asset_count"] == 4
    assert [row["depot_code"] for row in north["by_depot"]] == ["NORTH"]
    assert north["daily"][0]["fleet_count"] == 4
    limited = fleet_availability_report(store, as_of=AS_OF, horizon_days=7, limit=2)
    assert [entry["asset_code"] for entry in limited["assets"]] == ["FREE-1", "BOOKED-1"]
    assert limited["assets_truncated"] is True
    assert limited["totals"]["asset_count"] == 7  # totals cover the fleet
    single = asset_availability(store, "OUT-1", as_of=AS_OF, horizon_days=7)
    assert single["availability_rank"] == 7
    assert single["fleet_asset_count"] == 7
    assert single["fleet_available_now_count"] == 2
    retired = asset_availability(store, "RET-1", as_of=AS_OF, horizon_days=7)
    assert retired["state"] == "retired" and retired["availability_rank"] is None
    assert retired["available_days"] == 0.0
    rows = availability_rows(fleet_availability_report(store, as_of=AS_OF, horizon_days=7))
    assert rows[0]["asset_code"] == "FREE-1" and rows[0]["available_days"] == 7.0
    assert sum(row["available_days"] for row in rows) == 30.5
    with raises_code(ValidationError, "bad_report"):
        availability_rows({"assets": [{"asset_code": "X-1"}]})
    with raises_code(ValidationError, "bad_report"):
        availability_rows({})
    # Offset text names the same instant as the Z form.
    offset = fleet_availability_report(store, as_of="2026-07-01T11:00:00+02:00", horizon_days=7)
    assert (
        offset["totals"] == fleet_availability_report(store, as_of=AS_OF, horizon_days=7)["totals"]
    )


def test_unknown_maintenance_planned_transfer_and_boundaries(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    customer = insert_customer(store, "CUST-1")
    unknown = insert_asset(store, "SHOP-1", north, power, status="maintenance")
    planned = insert_asset(store, "MOVE-1", north, power)
    touching = insert_asset(store, "EDGE-1", north, power)
    starting = insert_asset(store, "START-1", north, power)
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO transfers(asset_id, from_depot_id, to_depot_id, starts_at, ends_at, "
            "status, created_at) VALUES (?, ?, ?, '2026-06-30T09:00:00Z', "
            "'2026-07-02T09:00:00Z', 'planned', '2026-01-01T00:00:00Z')",
            (planned, north, south),
        )
    # Half-open: ending exactly at as_of frees, starting exactly blocks.
    insert_reservation(
        store,
        customer,
        [(touching, 10_000)],
        starts_at="2026-06-30T09:00:00Z",
        ends_at=AS_OF,
        quoted_cents=10_000,
    )
    insert_reservation(
        store,
        customer,
        [(starting, 10_000)],
        starts_at=AS_OF,
        ends_at="2026-07-02T09:00:00Z",
        quoted_cents=10_000,
    )
    assert unknown and planned
    report = fleet_availability_report(store, as_of=AS_OF, horizon_days=7)
    by_code = {entry["asset_code"]: entry for entry in report["assets"]}
    shop = by_code["SHOP-1"]
    assert shop["state"] == "in_maintenance"
    assert shop["blocked_until"] is None and shop["available_from"] is None
    assert shop["available_days"] == 0.0
    assert "no_open_order" in shop["reasons"]
    move = by_code["MOVE-1"]
    assert move["state"] == "transfer_planned"
    assert move["available_from"] == "2026-07-02T09:00:00Z"
    assert by_code["EDGE-1"]["state"] == "available"
    assert by_code["START-1"]["state"] == "reserved"


def test_empty_store(store: Store) -> None:
    report = fleet_availability_report(store, as_of=AS_OF, horizon_days=7)
    assert report["assets"] == []
    assert report["totals"]["asset_count"] == 0
    assert report["totals"]["availability_percent"] is None
    assert report["totals"]["available_now_percent"] is None
    assert len(report["daily"]) == 8
    assert report["daily"][0]["availability_percent"] is None


def test_validation(store: Store) -> None:
    _seed(store)
    for bad_horizon in (0, 91, True):
        with raises_code(ValidationError, "bad_int"):
            fleet_availability_report(store, as_of=AS_OF, horizon_days=bad_horizon)  # type: ignore[arg-type]
    with raises_code(ValidationError, "bad_int"):
        fleet_availability_report(store, as_of=AS_OF, horizon_days=10**5000)
    with raises_code(ValidationError, "bad_int"):
        fleet_availability_report(store, as_of=AS_OF, limit=10**5000)
    with raises_code(ValidationError, "bad_int"):
        fleet_availability_report(store, as_of=AS_OF, limit=0)
    with raises_code(ValidationError, "bad_time"):
        fleet_availability_report(store, as_of="2026-07-01T09:00:00.500Z")
    with raises_code(ValidationError, "bad_time"):
        fleet_availability_report(store, as_of=datetime(2026, 7, 1, 9, 0))
    with raises_code(ValidationError, "bad_time"):
        fleet_availability_report(
            store,
            as_of=datetime(2026, 7, 1, 9, 0, tzinfo=_OffsetLess()),
        )
    aware = fleet_availability_report(
        store, as_of=datetime(2026, 7, 1, 9, 0, tzinfo=timezone.utc), horizon_days=7
    )
    assert aware["totals"]["asset_count"] == 7
    with raises_code(NotFoundError, "depot_not_found"):
        fleet_availability_report(store, as_of=AS_OF, depot_code="NOWHERE")
    with raises_code(NotFoundError, "category_not_found"):
        fleet_availability_report(store, as_of=AS_OF, category_code="NOWHERE")
    with raises_code(NotFoundError, "asset_not_found"):
        asset_availability(store, "NOWHERE", as_of=AS_OF)
    with raises_code(ValidationError, "bad_time"):
        asset_availability(store, "FUTURE-1", as_of=AS_OF)
    # A past instant reproduces that day: OUT-1 not yet checked out.
    past = fleet_availability_report(
        store,
        as_of=datetime(2026, 6, 1, 9, 0, tzinfo=timezone.utc) - timedelta(days=0),
        horizon_days=7,
    )
    assert past["totals"]["state_counts"]["out_on_hire"] == 0


class _OffsetLess(tzinfo):
    def utcoffset(self, dt: datetime | None) -> timedelta | None:
        return None

    def tzname(self, dt: datetime | None) -> str | None:
        return None

    def dst(self, dt: datetime | None) -> timedelta | None:
        return None


@pytest.mark.parametrize("horizon", [1, 90])
def test_horizon_bounds(store: Store, horizon: int) -> None:
    _seed(store)
    report = fleet_availability_report(store, as_of=AS_OF, horizon_days=horizon)
    assert report["totals"]["capacity_asset_days"] == 7.0 * horizon
