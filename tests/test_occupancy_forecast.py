"""Occupancy forecast: exact booked/maintenance occupancy by cell.

The anchor week starts Monday 2026-03-02; with a two-week horizon the
weeks are 03-02..03-09 and 03-09..03-16. History is seeded as raw
rows so every figure can be computed by hand:

- NORTH/POWER fleet 3 (2 available, 1 maintenance): week 1 two assets
  booked all week plus the third in maintenance = 21 occupied
  asset-days, 100% full; week 2 one booked = 7 days, 33.33%.
- SOUTH/POWER fleet 1: double-booked in week 1 (14 gross booked days,
  7 occupied, peak 2 lines) = overbooked; week 2 full.
- NORTH/LIFT fleet 1: week 2 booked 3.5 days overlapping a 2-day
  maintenance order by 1.5 days = 4 occupied days, 57.14%.
- SOUTH/LIFT fleet 0 (retired only) with a week-1 booking = occupied
  with no capacity, percentages None, overbooked.
- EAST/POWER fleet 1 at an inactive depot, nothing booked.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from conftest import audit_count, insert_asset, insert_category, insert_customer, insert_depot
from kitward import occupancy_forecast
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

UTC = timezone.utc
AS_OF = datetime(2026, 3, 4, 12, 0, tzinfo=UTC)  # Wednesday of week 1
DAY = 24 * 60 * 60


def _reservation(
    store: Store,
    customer_id: int,
    asset_id: int,
    starts_at: str,
    ends_at: str,
    *,
    status: str = "confirmed",
) -> None:
    cursor = store.connection.execute(
        "INSERT INTO reservations(customer_id, starts_at, ends_at, status, created_at) "
        "VALUES (?, ?, ?, ?, '2026-01-01T00:00:00Z')",
        (customer_id, starts_at, ends_at, status),
    )
    store.connection.execute(
        "INSERT INTO reservation_lines(reservation_id, asset_id, daily_rate_cents, "
        "deposit_cents) VALUES (?, ?, 10000, 50000)",
        (int(cursor.lastrowid or 0), asset_id),
    )


def _maintenance(store: Store, asset_id: int, starts_at: str, ends_at: str, status: str) -> None:
    store.connection.execute(
        "INSERT INTO maintenance_orders(asset_id, kind, starts_at, ends_at, status, "
        "created_at) VALUES (?, 'service', ?, ?, ?, '2026-01-01T00:00:00Z')",
        (asset_id, starts_at, ends_at, status),
    )


def _seed(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    east = insert_depot(store, "EAST", active=0)
    power = insert_category(store, "POWER")
    lift = insert_category(store, "LIFT")
    insert_category(store, "EMPTY")
    customer = insert_customer(store, "CUST-1")
    gen1 = insert_asset(store, "GEN-1", north, power)
    gen2 = insert_asset(store, "GEN-2", north, power)
    gen3 = insert_asset(store, "GEN-3", north, power, status="maintenance")
    gen4 = insert_asset(store, "GEN-4", south, power)
    insert_asset(store, "GEN-5", east, power)
    lift1 = insert_asset(store, "LIFT-1", north, lift)
    old1 = insert_asset(store, "OLD-1", south, lift, status="retired")
    with store.transaction():
        _reservation(store, customer, gen1, "2026-03-02T00:00:00Z", "2026-03-09T00:00:00Z")
        _reservation(store, customer, gen2, "2026-03-02T00:00:00Z", "2026-03-09T00:00:00Z")
        _reservation(
            store,
            customer,
            gen1,
            "2026-03-09T00:00:00Z",
            "2026-03-16T00:00:00Z",
            status="fulfilled",
        )
        _reservation(store, customer, gen4, "2026-03-02T00:00:00Z", "2026-03-16T00:00:00Z")
        _reservation(store, customer, gen4, "2026-03-02T00:00:00Z", "2026-03-09T00:00:00Z")
        _reservation(store, customer, lift1, "2026-03-09T00:00:00Z", "2026-03-12T12:00:00Z")
        _reservation(store, customer, old1, "2026-03-02T00:00:00Z", "2026-03-09T00:00:00Z")
        # Draft/cancelled never held an asset; endpoint touches are outside.
        _reservation(
            store,
            customer,
            gen2,
            "2026-03-09T00:00:00Z",
            "2026-03-16T00:00:00Z",
            status="draft",
        )
        _reservation(
            store,
            customer,
            gen2,
            "2026-03-02T00:00:00Z",
            "2026-03-09T00:00:00Z",
            status="cancelled",
        )
        _reservation(store, customer, gen1, "2026-02-23T00:00:00Z", "2026-03-02T00:00:00Z")
        _reservation(store, customer, gen1, "2026-03-16T00:00:00Z", "2026-03-23T00:00:00Z")
        _maintenance(store, gen3, "2026-03-02T00:00:00Z", "2026-03-09T00:00:00Z", "scheduled")
        _maintenance(store, lift1, "2026-03-11T00:00:00Z", "2026-03-13T00:00:00Z", "in_progress")
        _maintenance(store, gen2, "2026-03-09T00:00:00Z", "2026-03-16T00:00:00Z", "done")
        _maintenance(store, gen2, "2026-03-09T00:00:00Z", "2026-03-16T00:00:00Z", "cancelled")


def _cell(report: dict[str, object], depot: str, category: str) -> dict[str, object]:
    cells = report["cells"]
    assert isinstance(cells, list)
    for entry in cells:
        if entry["depot_code"] == depot and entry["category_code"] == category:
            return entry
    raise AssertionError(f"cell {depot}/{category} missing")


def test_cells_weeks_and_statuses_exact(store: Store) -> None:
    _seed(store)
    report = occupancy_forecast.occupancy_forecast(store, as_of=AS_OF, horizon_weeks=2)
    assert report["as_of"] == "2026-03-04T12:00:00Z"
    assert report["horizon_start"] == "2026-03-02T00:00:00Z"
    assert report["horizon_end"] == "2026-03-16T00:00:00Z"
    assert [(c["depot_code"], c["category_code"]) for c in report["cells"]] == [
        ("EAST", "POWER"),
        ("NORTH", "LIFT"),
        ("NORTH", "POWER"),
        ("SOUTH", "LIFT"),
        ("SOUTH", "POWER"),
    ]
    assert report["overbooked_cells"] == ["SOUTH/LIFT", "SOUTH/POWER"]

    north_power = _cell(report, "NORTH", "POWER")
    assert north_power["fleet_size"] == 3
    assert north_power["available_assets"] == 2
    assert north_power["maintenance_assets"] == 1
    assert north_power["weeks"][0] == {
        "week_start": "2026-03-02T00:00:00Z",
        "week_end": "2026-03-09T00:00:00Z",
        "reservation_lines": 2,
        "booked_seconds": 14 * DAY,
        "booked_asset_days": 14.0,
        "average_assets_booked": 2.0,
        "booked_percent": 66.67,
        "maintenance_orders": 1,
        "maintenance_seconds": 7 * DAY,
        "maintenance_asset_days": 7.0,
        "occupied_seconds": 21 * DAY,
        "occupied_asset_days": 21.0,
        "overlap_seconds": 0,
        "occupancy_percent": 100.0,
        "free_asset_days": 0.0,
        "peak_concurrent_booked": 2,
        "peak_booked_percent": 66.67,
        "status": "full",
    }
    week2 = north_power["weeks"][1]
    assert week2["reservation_lines"] == 1
    assert week2["booked_asset_days"] == 7.0
    assert week2["maintenance_asset_days"] == 0.0
    assert week2["occupied_asset_days"] == 7.0
    assert week2["occupancy_percent"] == 33.33
    assert week2["free_asset_days"] == 14.0
    assert week2["status"] == "ok"
    assert north_power["booked_asset_days"] == 21.0
    assert north_power["maintenance_asset_days"] == 7.0
    assert north_power["occupied_asset_days"] == 28.0
    assert north_power["average_occupancy_percent"] == 66.67
    assert north_power["peak_occupancy_percent"] == 100.0
    assert north_power["peak_week_start"] == "2026-03-02T00:00:00Z"
    assert north_power["peak_concurrent_booked"] == 2
    assert north_power["full_weeks"] == 1
    assert north_power["status"] == "full"

    south_power = _cell(report, "SOUTH", "POWER")
    double = south_power["weeks"][0]
    assert double["reservation_lines"] == 2
    assert double["booked_asset_days"] == 14.0
    assert double["booked_percent"] == 200.0
    assert double["occupied_asset_days"] == 7.0
    assert double["overlap_seconds"] == 7 * DAY
    assert double["occupancy_percent"] == 100.0
    assert double["peak_concurrent_booked"] == 2
    assert double["peak_booked_percent"] == 200.0
    assert double["status"] == "overbooked"
    assert south_power["weeks"][1]["status"] == "full"
    assert south_power["average_occupancy_percent"] == 100.0
    assert south_power["overbooked_weeks"] == 1
    assert south_power["status"] == "overbooked"

    north_lift = _cell(report, "NORTH", "LIFT")
    assert north_lift["weeks"][0]["occupied_asset_days"] == 0.0
    assert north_lift["weeks"][0]["occupancy_percent"] == 0.0
    assert north_lift["weeks"][0]["status"] == "ok"
    overlap_week = north_lift["weeks"][1]
    assert overlap_week["booked_asset_days"] == 3.5
    assert overlap_week["average_assets_booked"] == 0.5
    assert overlap_week["maintenance_asset_days"] == 2.0
    assert overlap_week["occupied_asset_days"] == 4.0
    assert overlap_week["overlap_seconds"] == 3 * DAY // 2
    assert overlap_week["occupancy_percent"] == 57.14
    assert overlap_week["free_asset_days"] == 3.0
    assert overlap_week["peak_concurrent_booked"] == 1
    assert overlap_week["status"] == "ok"
    assert north_lift["average_occupancy_percent"] == 28.57
    assert north_lift["peak_week_start"] == "2026-03-09T00:00:00Z"

    south_lift = _cell(report, "SOUTH", "LIFT")
    assert south_lift["fleet_size"] == 0
    assert south_lift["retired_assets"] == 1
    no_fleet = south_lift["weeks"][0]
    assert no_fleet["booked_asset_days"] == 7.0
    assert no_fleet["booked_percent"] is None
    assert no_fleet["occupied_asset_days"] == 7.0
    assert no_fleet["occupancy_percent"] is None
    assert no_fleet["free_asset_days"] == -7.0
    assert no_fleet["peak_booked_percent"] is None
    assert no_fleet["status"] == "overbooked"
    assert south_lift["weeks"][1]["status"] == "ok"
    assert south_lift["average_occupancy_percent"] is None
    assert south_lift["peak_occupancy_percent"] is None
    assert south_lift["peak_week_start"] == "2026-03-02T00:00:00Z"
    assert south_lift["status"] == "overbooked"

    east_power = _cell(report, "EAST", "POWER")
    assert east_power["depot_active"] is False
    assert east_power["fleet_size"] == 1
    assert east_power["occupied_asset_days"] == 0.0
    assert east_power["peak_week_start"] is None
    assert east_power["status"] == "ok"


def test_rollups_reconcile_with_cells(store: Store) -> None:
    _seed(store)
    report = occupancy_forecast.occupancy_forecast(store, as_of=AS_OF, horizon_weeks=2)
    totals = report["totals"]
    assert totals == {
        "cell_count": 5,
        "fleet_size": 6,
        "booked_asset_days": 52.5,
        "maintenance_asset_days": 9.0,
        "occupied_asset_days": 53.0,
        "average_occupancy_percent": 63.1,
        "peak_concurrent_booked": 5,
        "overbooked_cells": 2,
        "full_cells": 1,
        "tight_cells": 0,
        "status": "overbooked",
    }
    by_depot = {row["depot_code"]: row for row in report["by_depot"]}
    assert list(by_depot) == ["EAST", "NORTH", "SOUTH"]
    assert by_depot["NORTH"]["fleet_size"] == 4
    assert by_depot["NORTH"]["booked_asset_days"] == 24.5
    assert by_depot["NORTH"]["occupied_asset_days"] == 32.0
    assert by_depot["NORTH"]["average_occupancy_percent"] == 57.14
    assert by_depot["NORTH"]["peak_concurrent_booked"] == 2
    assert by_depot["NORTH"]["status"] == "full"
    assert by_depot["SOUTH"]["fleet_size"] == 1
    assert by_depot["SOUTH"]["occupied_asset_days"] == 21.0
    assert by_depot["SOUTH"]["average_occupancy_percent"] == 150.0
    assert by_depot["SOUTH"]["peak_concurrent_booked"] == 3
    assert by_depot["SOUTH"]["overbooked_cells"] == 2
    assert by_depot["EAST"]["cell_count"] == 1
    assert by_depot["EAST"]["depot_active"] is False
    assert by_depot["EAST"]["status"] == "ok"

    by_category = {row["category_code"]: row for row in report["by_category"]}
    assert list(by_category) == ["EMPTY", "LIFT", "POWER"]
    assert by_category["POWER"]["fleet_size"] == 5
    assert by_category["POWER"]["booked_asset_days"] == 42.0
    assert by_category["POWER"]["occupied_asset_days"] == 42.0
    assert by_category["POWER"]["average_occupancy_percent"] == 60.0
    assert by_category["POWER"]["peak_concurrent_booked"] == 4
    assert by_category["LIFT"]["fleet_size"] == 1
    assert by_category["LIFT"]["booked_asset_days"] == 10.5
    assert by_category["LIFT"]["occupied_asset_days"] == 11.0
    assert by_category["LIFT"]["average_occupancy_percent"] == 78.57
    assert by_category["LIFT"]["peak_concurrent_booked"] == 1
    assert by_category["EMPTY"]["cell_count"] == 0
    assert by_category["EMPTY"]["average_occupancy_percent"] is None
    assert by_category["EMPTY"]["status"] == "ok"
    # Depot and category views sum back to the fleet totals exactly.
    for key in ("booked_asset_days", "occupied_asset_days", "fleet_size"):
        assert sum(row[key] for row in by_depot.values()) == totals[key]
        assert sum(row[key] for row in by_category.values()) == totals[key]


def test_tight_week_and_horizon_clipping(store: Store) -> None:
    depot = insert_depot(store, "NORTH")
    power = insert_category(store, "POWER")
    customer = insert_customer(store, "CUST-1")
    gen1 = insert_asset(store, "GEN-1", depot, power)
    gen2 = insert_asset(store, "GEN-2", depot, power)
    with store.transaction():
        # Six of seven days on one of two assets: 6/14 = 42.86% occupied
        # is not tight; add the second asset for six days too, reaching
        # 12/14 = 85.71%, inside the tight band.
        _reservation(store, customer, gen1, "2026-03-02T00:00:00Z", "2026-03-08T00:00:00Z")
        _reservation(store, customer, gen2, "2026-02-25T00:00:00Z", "2026-03-08T00:00:00Z")
        # Spans the horizon end: clipped to 03-14..03-16 in week 2.
        _reservation(store, customer, gen1, "2026-03-14T00:00:00Z", "2026-03-20T00:00:00Z")
    report = occupancy_forecast.occupancy_forecast(store, as_of=AS_OF, horizon_weeks=2)
    cell = _cell(report, "NORTH", "POWER")
    assert cell["weeks"][0]["booked_asset_days"] == 12.0
    assert cell["weeks"][0]["occupancy_percent"] == 85.71
    assert cell["weeks"][0]["peak_concurrent_booked"] == 2
    assert cell["weeks"][0]["status"] == "tight"
    assert cell["weeks"][1]["booked_asset_days"] == 2.0
    assert cell["weeks"][1]["occupancy_percent"] == 14.29
    assert cell["tight_weeks"] == 1
    assert cell["status"] == "tight"
    assert report["totals"]["tight_cells"] == 1


def test_filters_and_unknown_codes(store: Store) -> None:
    _seed(store)
    by_depot = occupancy_forecast.occupancy_forecast(
        store, as_of=AS_OF, horizon_weeks=2, depot_code="NORTH"
    )
    assert [(c["depot_code"], c["category_code"]) for c in by_depot["cells"]] == [
        ("NORTH", "LIFT"),
        ("NORTH", "POWER"),
    ]
    assert [row["depot_code"] for row in by_depot["by_depot"]] == ["NORTH"]
    assert by_depot["totals"]["fleet_size"] == 4
    assert by_depot["totals"]["occupied_asset_days"] == 32.0
    assert by_depot["overbooked_cells"] == []

    by_category = occupancy_forecast.occupancy_forecast(
        store, as_of=AS_OF, horizon_weeks=2, category_code="POWER"
    )
    assert [c["depot_code"] for c in by_category["cells"]] == ["EAST", "NORTH", "SOUTH"]
    assert [row["category_code"] for row in by_category["by_category"]] == ["POWER"]
    assert by_category["totals"]["occupied_asset_days"] == 42.0

    with pytest.raises(NotFoundError) as caught:
        occupancy_forecast.occupancy_forecast(store, as_of=AS_OF, depot_code="NOPE")
    assert caught.value.code == "depot_not_found"
    assert caught.value.exit_status == 1
    with pytest.raises(NotFoundError) as caught:
        occupancy_forecast.occupancy_forecast(store, as_of=AS_OF, category_code="NOPE")
    assert caught.value.code == "category_not_found"


def test_rows_flatten_and_foreign_refusal(store: Store) -> None:
    _seed(store)
    report = occupancy_forecast.occupancy_forecast(store, as_of=AS_OF, horizon_weeks=2)
    rows = occupancy_forecast.occupancy_rows(report)
    assert len(rows) == 10
    assert rows[4] == {
        "depot_code": "NORTH",
        "category_code": "POWER",
        "week_start": "2026-03-02T00:00:00Z",
        "week_end": "2026-03-09T00:00:00Z",
        "fleet_size": 3,
        "reservation_lines": 2,
        "booked_asset_days": 14.0,
        "maintenance_asset_days": 7.0,
        "occupied_asset_days": 21.0,
        "occupancy_percent": 100.0,
        "peak_concurrent_booked": 2,
        "status": "full",
    }
    for foreign in ({}, {"cells": "nope"}, {"cells": [{"weeks": "nope"}]}):
        with pytest.raises(ValidationError) as caught:
            occupancy_forecast.occupancy_rows(foreign)
        assert caught.value.code == "bad_report"


def test_offset_equivalence_empty_store_and_read_only(store: Store) -> None:
    empty = occupancy_forecast.occupancy_forecast(store, as_of=AS_OF, horizon_weeks=2)
    assert empty["cells"] == []
    assert empty["by_depot"] == []
    assert empty["by_category"] == []
    assert empty["totals"]["fleet_size"] == 0
    assert empty["totals"]["average_occupancy_percent"] is None
    assert empty["totals"]["status"] == "ok"
    assert empty["overbooked_cells"] == []

    _seed(store)
    before = audit_count(store)
    aware = occupancy_forecast.occupancy_forecast(store, as_of=AS_OF, horizon_weeks=2)
    offset = occupancy_forecast.occupancy_forecast(
        store, as_of="2026-03-04T14:00:00+02:00", horizon_weeks=2
    )
    assert offset == aware
    assert audit_count(store) == before


@pytest.mark.parametrize("horizon", [0, 27, True, 2.5, "4"])
def test_horizon_is_validated(store: Store, horizon: object) -> None:
    with pytest.raises(ValidationError) as caught:
        occupancy_forecast.occupancy_forecast(
            store,
            as_of=AS_OF,
            horizon_weeks=horizon,  # type: ignore[arg-type]
        )
    assert caught.value.code == "bad_int"
    assert caught.value.exit_status == 2
    # An absurd digit count refuses typed instead of crashing while the
    # error message is formatted.
    with pytest.raises(ValidationError) as caught:
        occupancy_forecast.occupancy_forecast(store, as_of=AS_OF, horizon_weeks=10**5000)
    assert caught.value.code == "bad_int"


@pytest.mark.parametrize(
    "as_of",
    [
        datetime(2026, 3, 4, 12, 0),
        datetime(2026, 3, 4, 12, 0, 0, 500000, tzinfo=UTC),
        "2026-03-04T12:00:00.5Z",
        "2026-03-04 12:00",
        "not a time",
        20260304,
    ],
)
def test_as_of_must_be_a_whole_second_aware_instant(store: Store, as_of: object) -> None:
    with pytest.raises(ValidationError) as caught:
        occupancy_forecast.occupancy_forecast(store, as_of=as_of)  # type: ignore[arg-type]
    assert caught.value.code == "bad_time"
    assert caught.value.exit_status == 2
