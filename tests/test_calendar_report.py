"""Availability calendar: merged busy blocks, free gaps, occupancy."""

from __future__ import annotations

from datetime import datetime

import pytest

from conftest import at, insert_asset, insert_depot, seed_fleet, stamp
from kitward.calendar_report import asset_calendar, depot_occupancy, fleet_calendar
from kitward.errors import KitwardError
from kitward.store import Store


def add_reservation(
    store: Store, asset_id: int, starts: datetime, ends: datetime, status: str
) -> int:
    cursor = store.connection.execute(
        "INSERT INTO reservations(customer_id, starts_at, ends_at, status, created_at) "
        "VALUES (1, ?, ?, ?, ?)",
        (stamp(starts), stamp(ends), status, stamp(at(-30))),
    )
    reservation_id = int(cursor.lastrowid or 0)
    store.connection.execute(
        "INSERT INTO reservation_lines(reservation_id, asset_id, daily_rate_cents, "
        "deposit_cents) VALUES (?, ?, 10000, 50000)",
        (reservation_id, asset_id),
    )
    return reservation_id


def add_maintenance(
    store: Store, asset_id: int, starts: datetime, ends: datetime, status: str
) -> int:
    cursor = store.connection.execute(
        "INSERT INTO maintenance_orders(asset_id, kind, starts_at, ends_at, status, "
        "created_at) VALUES (?, 'service', ?, ?, ?, ?)",
        (asset_id, stamp(starts), stamp(ends), status, stamp(at(-30))),
    )
    return int(cursor.lastrowid or 0)


def add_transfer(store: Store, asset_id: int, starts: datetime, ends: datetime, status: str) -> int:
    cursor = store.connection.execute(
        "INSERT INTO transfers(asset_id, from_depot_id, to_depot_id, starts_at, "
        "ends_at, status, created_at) VALUES (?, 1, 2, ?, ?, ?, ?)",
        (asset_id, stamp(starts), stamp(ends), status, stamp(at(-30))),
    )
    return int(cursor.lastrowid or 0)


def test_asset_calendar_merges_clips_and_leaves_exact_free_gap(store: Store) -> None:
    seed_fleet(store)
    # Window: Mon 2026-02-02 09:00 UTC to Fri 2026-02-06 09:00 UTC.
    first = add_reservation(store, 1, at(-1), at(1), "confirmed")
    service = add_maintenance(store, 1, at(1), at(1, hours=12), "scheduled")
    move = add_transfer(store, 1, at(1, hours=6), at(2), "planned")
    second = add_reservation(store, 1, at(3), at(5), "fulfilled")

    result = asset_calendar(store, "GEN-1", at(0), at(4))

    assert result["asset_code"] == "GEN-1"
    assert result["depot_code"] == "NORTH"
    assert result["status"] == "available"
    assert result["starts_at"] == "2026-02-02T09:00:00Z"
    assert result["ends_at"] == "2026-02-06T09:00:00Z"
    assert result["window_seconds"] == 4 * 86400
    # The first reservation is clipped at the window start, the service
    # touches it at Feb 3 09:00 and the transfer overlaps the service, so
    # all three merge into one block ending Feb 4 09:00. The fulfilled
    # reservation is clipped at the window end.
    assert result["busy"] == [
        {
            "starts_at": "2026-02-02T09:00:00Z",
            "ends_at": "2026-02-04T09:00:00Z",
            "seconds": 2 * 86400,
            "sources": [
                {
                    "kind": "reservation",
                    "id": first,
                    "status": "confirmed",
                    "starts_at": "2026-02-02T09:00:00Z",
                    "ends_at": "2026-02-03T09:00:00Z",
                },
                {
                    "kind": "maintenance",
                    "id": service,
                    "status": "scheduled",
                    "starts_at": "2026-02-03T09:00:00Z",
                    "ends_at": "2026-02-03T21:00:00Z",
                },
                {
                    "kind": "transfer",
                    "id": move,
                    "status": "planned",
                    "starts_at": "2026-02-03T15:00:00Z",
                    "ends_at": "2026-02-04T09:00:00Z",
                },
            ],
        },
        {
            "starts_at": "2026-02-05T09:00:00Z",
            "ends_at": "2026-02-06T09:00:00Z",
            "seconds": 86400,
            "sources": [
                {
                    "kind": "reservation",
                    "id": second,
                    "status": "fulfilled",
                    "starts_at": "2026-02-05T09:00:00Z",
                    "ends_at": "2026-02-06T09:00:00Z",
                }
            ],
        },
    ]
    assert result["free"] == [
        {
            "starts_at": "2026-02-04T09:00:00Z",
            "ends_at": "2026-02-05T09:00:00Z",
            "seconds": 86400,
        }
    ]
    assert result["busy_seconds"] == 3 * 86400
    assert result["free_seconds"] == 86400
    assert result["busy_percent"] == 75.0
    assert result["busy_block_count"] == 2
    assert result["free_block_count"] == 1


def test_asset_calendar_ignores_non_holding_statuses_and_edge_touches(
    store: Store,
) -> None:
    seed_fleet(store)
    # None of these hold the asset: draft, cancelled and expired
    # reservations, done and cancelled maintenance, a received transfer.
    add_reservation(store, 1, at(0, hours=1), at(0, hours=2), "draft")
    add_reservation(store, 1, at(0, hours=3), at(0, hours=4), "cancelled")
    add_reservation(store, 1, at(0, hours=5), at(0, hours=6), "expired")
    add_maintenance(store, 1, at(0, hours=7), at(0, hours=8), "done")
    add_maintenance(store, 1, at(0, hours=9), at(0, hours=10), "cancelled")
    add_transfer(store, 1, at(0, hours=11), at(0, hours=12), "received")
    add_transfer(store, 1, at(0, hours=13), at(0, hours=14), "cancelled")
    # Live holds that only touch the window at its endpoints are outside
    # the half-open window.
    add_reservation(store, 1, at(-2), at(0), "confirmed")
    add_reservation(store, 1, at(2), at(3), "confirmed")

    result = asset_calendar(store, "GEN-1", at(0), at(2))

    assert result["busy"] == []
    assert result["free"] == [
        {
            "starts_at": "2026-02-02T09:00:00Z",
            "ends_at": "2026-02-04T09:00:00Z",
            "seconds": 2 * 86400,
        }
    ]
    assert result["busy_seconds"] == 0
    assert result["busy_percent"] == 0.0


def test_asset_calendar_in_progress_and_in_transit_hold(store: Store) -> None:
    seed_fleet(store)
    add_maintenance(store, 3, at(0), at(0, hours=6), "in_progress")
    add_transfer(store, 3, at(0, hours=6), at(0, hours=9), "in_transit")

    result = asset_calendar(store, "DRILL-1", at(0), at(1))

    # Touching holds merge; the rest of the day is one free gap.
    assert result["busy_block_count"] == 1
    assert result["busy"][0]["seconds"] == 9 * 3600
    assert [source["kind"] for source in result["busy"][0]["sources"]] == [
        "maintenance",
        "transfer",
    ]
    assert result["free_seconds"] == 15 * 3600
    assert result["busy_percent"] == 37.5


def test_asset_calendar_accepts_offset_text_instants(store: Store) -> None:
    seed_fleet(store)
    result = asset_calendar(
        store, "SAW-1", "2026-02-02T11:00:00+02:00", "2026-02-03T11:00:00+02:00"
    )
    assert result["starts_at"] == "2026-02-02T09:00:00Z"
    assert result["ends_at"] == "2026-02-03T09:00:00Z"
    assert result["free_seconds"] == 86400


def test_calendar_rejects_unknown_codes_and_bad_windows(store: Store) -> None:
    seed_fleet(store)
    with pytest.raises(KitwardError) as caught:
        asset_calendar(store, "NOPE-1", at(0), at(1))
    assert caught.value.code == "asset_not_found"
    with pytest.raises(KitwardError) as caught:
        depot_occupancy(store, "EAST", at(0), at(1))
    assert caught.value.code == "depot_not_found"
    with pytest.raises(KitwardError) as caught:
        asset_calendar(store, "GEN-1", at(1), at(1))
    assert caught.value.code == "bad_window"
    with pytest.raises(KitwardError) as caught:
        fleet_calendar(store, "2026-02-02T09:00:00", at(1))
    assert caught.value.code == "bad_time"
    with pytest.raises(KitwardError) as caught:
        asset_calendar(store, "GEN-1", datetime(2026, 2, 2, 9, 0), at(1))
    assert caught.value.code == "bad_time"


def seed_occupancy(store: Store) -> None:
    """NORTH: GEN-1 held into Feb 3 evening, GEN-2 held Feb 3 and Feb 4
    morning, plus a retired asset. SOUTH: DRILL-1 held Feb 2 daytime."""
    seed_fleet(store)
    insert_asset(store, "OLD-1", 1, 1, status="retired")
    # GEN-1: Feb 2 09:00 to Feb 3 21:00.
    add_reservation(store, 1, at(0), at(1, hours=12), "confirmed")
    # GEN-2: Feb 3 00:00-12:00 service overlapping a 06:00-18:00 transfer
    # (merged, never double counted), then Feb 4 00:00-09:00 transfer.
    add_maintenance(store, 2, at(0, hours=15), at(1, hours=3), "scheduled")
    add_transfer(store, 2, at(0, hours=21), at(1, hours=9), "planned")
    add_transfer(store, 2, at(1, hours=15), at(2), "planned")
    # DRILL-1: Feb 2 09:00-21:00.
    add_reservation(store, 3, at(0), at(0, hours=12), "confirmed")


def test_depot_occupancy_by_utc_day(store: Store) -> None:
    seed_occupancy(store)

    result = depot_occupancy(store, "NORTH", at(0), at(2))

    # The retired asset is out of the denominator but reported.
    assert result["total_assets"] == 2
    assert result["excluded_assets"] == 1
    assert result["days"] == [
        {
            "date": "2026-02-02",
            "starts_at": "2026-02-02T09:00:00Z",
            "ends_at": "2026-02-03T00:00:00Z",
            "total_assets": 2,
            "busy_assets": 1,
            "free_assets": 1,
            "occupancy_percent": 50.0,
            "busy_seconds": 15 * 3600,
        },
        {
            "date": "2026-02-03",
            "starts_at": "2026-02-03T00:00:00Z",
            "ends_at": "2026-02-04T00:00:00Z",
            "total_assets": 2,
            "busy_assets": 2,
            "free_assets": 0,
            "occupancy_percent": 100.0,
            # GEN-1 21h plus GEN-2's merged 18h.
            "busy_seconds": (21 + 18) * 3600,
        },
        {
            "date": "2026-02-04",
            "starts_at": "2026-02-04T00:00:00Z",
            "ends_at": "2026-02-04T09:00:00Z",
            "total_assets": 2,
            "busy_assets": 1,
            "free_assets": 1,
            "occupancy_percent": 50.0,
            "busy_seconds": 9 * 3600,
        },
    ]


def test_depot_occupancy_empty_depot_has_no_percent(store: Store) -> None:
    seed_fleet(store)
    insert_depot(store, "EAST")

    result = depot_occupancy(store, "EAST", at(0), at(1))

    assert result["total_assets"] == 0
    assert result["excluded_assets"] == 0
    assert [day["occupancy_percent"] for day in result["days"]] == [None, None]
    assert [day["busy_assets"] for day in result["days"]] == [0, 0]


def test_fleet_calendar_summary_reconciles_with_depots(store: Store) -> None:
    seed_occupancy(store)

    result = fleet_calendar(store, at(0), at(2))

    assert result["window_seconds"] == 2 * 86400
    assert result["total_assets"] == 4
    assert result["excluded_assets"] == 1
    assert result["busy_assets"] == 3
    assert result["free_assets"] == 1
    # GEN-1 36h + GEN-2 merged 27h + DRILL-1 12h.
    assert result["busy_seconds"] == 75 * 3600
    assert result["utilization_percent"] == 39.06
    assert result["depots"] == [
        {
            "depot_code": "NORTH",
            "excluded_assets": 1,
            "total_assets": 2,
            "busy_assets": 2,
            "free_assets": 0,
            "busy_seconds": 63 * 3600,
            "utilization_percent": 65.63,
        },
        {
            "depot_code": "SOUTH",
            "excluded_assets": 0,
            "total_assets": 2,
            "busy_assets": 1,
            "free_assets": 1,
            "busy_seconds": 12 * 3600,
            "utilization_percent": 12.5,
        },
    ]
    assert [
        (day["date"], day["busy_assets"], day["occupancy_percent"], day["busy_seconds"])
        for day in result["days"]
    ] == [
        ("2026-02-02", 2, 50.0, 27 * 3600),
        ("2026-02-03", 2, 50.0, 39 * 3600),
        ("2026-02-04", 1, 25.0, 9 * 3600),
    ]


def test_calendar_reports_write_nothing(store: Store) -> None:
    seed_occupancy(store)
    before = store.fetch_one(
        "SELECT (SELECT COUNT(*) FROM audit_log) AS audit_rows, "
        "(SELECT COUNT(*) FROM reservations) AS reservations"
    )
    asset_calendar(store, "GEN-1", at(0), at(2))
    depot_occupancy(store, "NORTH", at(0), at(2))
    fleet_calendar(store, at(0), at(2))
    after = store.fetch_one(
        "SELECT (SELECT COUNT(*) FROM audit_log) AS audit_rows, "
        "(SELECT COUNT(*) FROM reservations) AS reservations"
    )
    assert before == after
