"""Downtime by cause: exact seconds, attribution and percents."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import pytest

from conftest import insert_category, insert_depot, raises_code
from kitward import asset_downtime
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

UTC = timezone.utc
START = "2026-03-01T00:00:00Z"
END = "2026-03-11T00:00:00Z"  # ten days: 864,000 seconds


def make_asset(
    store: Store,
    code: str,
    *,
    created_at: str = "2026-01-01T00:00:00Z",
    depot_code: str = "NORTH",
    status: str = "available",
) -> int:
    depot = store.fetch_one("SELECT id FROM depots WHERE code = ?", (depot_code,))
    depot_id = int(depot["id"]) if depot else insert_depot(store, depot_code)
    category = store.fetch_one("SELECT id FROM categories WHERE code = 'POWER'")
    category_id = int(category["id"]) if category else insert_category(store, "POWER")
    cursor = store.connection.execute(
        "INSERT INTO assets(code, name, category_id, depot_id, daily_rate_cents, "
        "deposit_cents, replacement_cents, status, created_at) "
        "VALUES (?, ?, ?, ?, 10000, 50000, 900000, ?, ?)",
        (code, f"Asset {code}", category_id, depot_id, status, created_at),
    )
    return int(cursor.lastrowid)


def make_order(
    store: Store,
    asset_id: int,
    starts_at: str,
    ends_at: str,
    *,
    kind: str = "repair",
    status: str = "done",
) -> int:
    cursor = store.connection.execute(
        "INSERT INTO maintenance_orders(asset_id, kind, starts_at, ends_at, status, "
        "created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (asset_id, kind, starts_at, ends_at, status, starts_at),
    )
    return int(cursor.lastrowid)


def make_transfer(
    store: Store, asset_id: int, starts_at: str, ends_at: str, *, status: str = "received"
) -> None:
    south = store.fetch_one("SELECT id FROM depots WHERE code = 'SOUTH'")
    south_id = int(south["id"]) if south else insert_depot(store, "SOUTH")
    north = store.fetch_one("SELECT id FROM depots WHERE code = 'NORTH'")
    north_id = int(north["id"]) if north else insert_depot(store, "NORTH")
    store.connection.execute(
        "INSERT INTO transfers(asset_id, from_depot_id, to_depot_id, starts_at, "
        "ends_at, status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (asset_id, north_id, south_id, starts_at, ends_at, status, starts_at),
    )


def entry(report: dict[str, Any], code: str) -> dict[str, Any]:
    return next(asset for asset in report["assets"] if asset["asset_code"] == code)


def cause(entry_row: dict[str, Any], name: str) -> dict[str, Any]:
    return next(row for row in entry_row["causes"] if row["cause"] == name)


def seed_world(store: Store) -> None:
    gen = make_asset(store, "GEN-1")
    # Two overlapping hydraulic orders merge to Mar 2-5 (259,200s);
    # kind matching is case-insensitive.
    make_order(store, gen, "2026-03-02T00:00:00Z", "2026-03-04T00:00:00Z", kind="Hydraulic leak")
    make_order(store, gen, "2026-03-03T00:00:00Z", "2026-03-05T00:00:00Z", kind="hydraulic LEAK")
    # In-progress service Mar 6-7 (86,400s).
    make_order(
        store,
        gen,
        "2026-03-06T00:00:00Z",
        "2026-03-07T00:00:00Z",
        kind="Scheduled service",
        status="in_progress",
    )
    # Scheduled and cancelled orders are not downtime.
    make_order(
        store,
        gen,
        "2026-03-08T00:00:00Z",
        "2026-03-09T00:00:00Z",
        status="scheduled",
    )
    make_order(
        store,
        gen,
        "2026-03-09T00:00:00Z",
        "2026-03-10T00:00:00Z",
        status="cancelled",
    )
    # Received transfer Mar 6 12:00 - Mar 7 12:00 overlaps the
    # service by 43,200s; that overlap is attributed to maintenance.
    make_transfer(store, gen, "2026-03-06T12:00:00Z", "2026-03-07T12:00:00Z")
    make_transfer(store, gen, "2026-03-09T00:00:00Z", "2026-03-10T00:00:00Z", status="planned")
    make_transfer(store, gen, "2026-03-10T00:00:00Z", "2026-03-11T00:00:00Z", status="cancelled")

    # Registered halfway through the window: measured Mar 6-11 only.
    drill = make_asset(store, "DRILL-1", created_at="2026-03-06T00:00:00Z", depot_code="SOUTH")
    # In transit Mar 5-7, clipped at registration to Mar 6-7 (86,400s).
    make_transfer(store, drill, "2026-03-05T00:00:00Z", "2026-03-07T00:00:00Z", status="in_transit")
    # Before registration: clipped away entirely.
    make_order(store, drill, "2026-03-01T00:00:00Z", "2026-03-02T00:00:00Z")

    # Quiet asset; holds merely touching the window edges do not count.
    saw = make_asset(store, "SAW-1", depot_code="SOUTH")
    make_order(store, saw, "2026-02-27T00:00:00Z", START)
    make_order(store, saw, END, "2026-03-12T00:00:00Z")

    # Retired: excluded from the fleet report, still answerable alone.
    dead = make_asset(store, "DEAD-1", status="retired")
    make_order(store, dead, "2026-03-02T00:00:00Z", "2026-03-03T00:00:00Z")
    # Registered exactly at the window end: not in service yet.
    make_asset(store, "FUTURE-1", created_at=END)


def test_downtime_by_cause_exact(store: Store) -> None:
    seed_world(store)
    report = asset_downtime.downtime_report(store, START, END)
    assert report["window_seconds"] == 864000
    assert [asset["asset_code"] for asset in report["assets"]] == [
        "GEN-1",
        "DRILL-1",
        "SAW-1",
    ]

    gen = entry(report, "GEN-1")
    assert gen["partial_window"] is False
    assert gen["window_seconds"] == 864000
    # 259,200 hydraulic + 86,400 service + 43,200 transfer tail.
    assert gen["downtime_seconds"] == 388800
    assert gen["uptime_seconds"] == 475200
    assert gen["downtime_percent"] == 45.0
    assert gen["availability_percent"] == 55.0
    assert gen["event_count"] == 4
    assert gen["overlap_seconds"] == 43200
    assert gen["scheduled_maintenance_orders"] == 1
    assert gen["planned_transfers"] == 1

    maintenance = cause(gen, "maintenance")
    assert maintenance["event_count"] == 3
    assert maintenance["gross_seconds"] == 345600
    assert maintenance["attributed_seconds"] == 345600
    assert maintenance["share_of_downtime_percent"] == 88.89
    assert maintenance["percent_of_window"] == 40.0
    assert maintenance["longest_event_seconds"] == 172800
    transfer = cause(gen, "transfer")
    assert transfer["event_count"] == 1
    assert transfer["gross_seconds"] == 86400
    assert transfer["attributed_seconds"] == 43200
    assert transfer["share_of_downtime_percent"] == 11.11
    assert transfer["percent_of_window"] == 5.0

    kinds = gen["maintenance_kinds"]
    assert [(kind["kind"], kind["attributed_seconds"]) for kind in kinds] == [
        ("Hydraulic leak", 259200),
        ("Scheduled service", 86400),
    ]
    assert kinds[0]["event_count"] == 2
    assert kinds[0]["gross_seconds"] == 259200
    assert kinds[0]["share_of_downtime_percent"] == 66.67
    assert kinds[1]["share_of_downtime_percent"] == 22.22

    drill = entry(report, "DRILL-1")
    assert drill["partial_window"] is True
    assert drill["window_seconds"] == 432000
    assert drill["downtime_seconds"] == 86400
    assert drill["downtime_percent"] == 20.0
    assert drill["availability_percent"] == 80.0
    assert drill["event_count"] == 1
    assert cause(drill, "transfer")["attributed_seconds"] == 86400
    assert cause(drill, "maintenance")["attributed_seconds"] == 0
    assert drill["maintenance_kinds"] == []

    saw = entry(report, "SAW-1")
    assert saw["downtime_seconds"] == 0
    assert saw["downtime_percent"] == 0.0
    assert saw["availability_percent"] == 100.0
    assert saw["event_count"] == 0
    assert cause(saw, "maintenance")["share_of_downtime_percent"] is None


def test_totals_reconcile(store: Store) -> None:
    seed_world(store)
    report = asset_downtime.downtime_report(store, START, END)
    totals = report["totals"]
    assert totals["asset_count"] == 3
    assert totals["excluded_assets"] == 1
    assert totals["excluded_not_in_service"] == 1
    # 864,000 + 432,000 (partial) + 864,000 effective fleet seconds.
    assert totals["fleet_seconds"] == 2160000
    assert totals["downtime_seconds"] == 475200
    assert totals["uptime_seconds"] == 1684800
    assert totals["downtime_percent"] == 22.0
    assert totals["availability_percent"] == 78.0
    assert totals["assets_with_downtime"] == 2
    assert totals["event_count"] == 5
    assert totals["overlap_seconds"] == 43200
    assert totals["scheduled_maintenance_orders"] == 1
    assert totals["planned_transfers"] == 1

    causes = {row["cause"]: row for row in totals["causes"]}
    assert causes["maintenance"]["attributed_seconds"] == 345600
    assert causes["maintenance"]["share_of_downtime_percent"] == 72.73
    assert causes["maintenance"]["percent_of_fleet_time"] == 16.0
    assert causes["transfer"]["gross_seconds"] == 172800
    assert causes["transfer"]["attributed_seconds"] == 129600
    assert causes["transfer"]["share_of_downtime_percent"] == 27.27
    assert causes["transfer"]["percent_of_fleet_time"] == 6.0
    # Attributed causes and kinds both sum to total downtime.
    assert sum(row["attributed_seconds"] for row in totals["causes"]) == 475200
    assert sum(kind["attributed_seconds"] for kind in totals["maintenance_kinds"]) == 345600


def test_touching_causes_do_not_overlap(store: Store) -> None:
    asset = make_asset(store, "GEN-1")
    # Maintenance ends exactly as the transfer begins: no overlap,
    # no gap, both causes keep every second.
    make_order(store, asset, "2026-03-02T00:00:00Z", "2026-03-03T00:00:00Z")
    make_transfer(store, asset, "2026-03-03T00:00:00Z", "2026-03-04T00:00:00Z")
    result = asset_downtime.asset_downtime(store, "GEN-1", START, END)
    assert result["downtime_seconds"] == 172800
    assert result["overlap_seconds"] == 0
    assert cause(result, "maintenance")["attributed_seconds"] == 86400
    assert cause(result, "transfer")["attributed_seconds"] == 86400
    assert cause(result, "maintenance")["share_of_downtime_percent"] == 50.0


def test_single_asset_retired_and_unborn(store: Store) -> None:
    seed_world(store)
    dead = asset_downtime.asset_downtime(store, "DEAD-1", START, END)
    assert dead["status"] == "retired"
    assert dead["downtime_seconds"] == 86400
    assert dead["downtime_percent"] == 10.0
    with raises_code(ValidationError, "bad_time"):
        asset_downtime.asset_downtime(store, "FUTURE-1", START, END)
    with raises_code(NotFoundError, "asset_not_found"):
        asset_downtime.asset_downtime(store, "NOPE-1", START, END)


def test_filters_and_offset_equivalence(store: Store) -> None:
    seed_world(store)
    south = asset_downtime.downtime_report(store, START, END, depot_code="SOUTH")
    assert [asset["asset_code"] for asset in south["assets"]] == ["DRILL-1", "SAW-1"]
    assert south["totals"]["downtime_seconds"] == 86400
    one = asset_downtime.downtime_report(store, START, END, asset_code="GEN-1")
    assert one["totals"]["asset_count"] == 1
    assert one["totals"]["downtime_percent"] == 45.0
    # Same window written with an offset answers identically.
    offset = asset_downtime.downtime_report(
        store, "2026-03-01T02:00:00+02:00", "2026-03-11T02:00:00+02:00"
    )
    assert offset["totals"] == asset_downtime.downtime_report(store, START, END)["totals"]
    with raises_code(NotFoundError, "depot_not_found"):
        asset_downtime.downtime_report(store, START, END, depot_code="EAST")
    with raises_code(NotFoundError, "category_not_found"):
        asset_downtime.downtime_report(store, START, END, category_code="LIFT")


def test_rows_flat_and_foreign_refused(store: Store) -> None:
    seed_world(store)
    rows = asset_downtime.downtime_rows(asset_downtime.downtime_report(store, START, END))
    assert rows[0] == {
        "asset_code": "GEN-1",
        "depot_code": "NORTH",
        "category_code": "POWER",
        "status": "available",
        "window_seconds": 864000,
        "downtime_seconds": 388800,
        "uptime_seconds": 475200,
        "downtime_percent": 45.0,
        "availability_percent": 55.0,
        "maintenance_seconds": 345600,
        "transfer_seconds": 43200,
        "event_count": 4,
        "overlap_seconds": 43200,
    }
    with raises_code(ValidationError, "bad_report"):
        asset_downtime.downtime_rows({"assets": "nope"})
    with raises_code(ValidationError, "bad_report"):
        asset_downtime.downtime_rows({})


def test_empty_store_and_read_only(store: Store) -> None:
    report = asset_downtime.downtime_report(store, START, END)
    assert report["assets"] == []
    assert report["totals"]["fleet_seconds"] == 0
    assert report["totals"]["downtime_percent"] is None
    assert report["totals"]["availability_percent"] is None
    assert report["totals"]["causes"][0]["share_of_downtime_percent"] is None
    seed_world(store)
    before = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    asset_downtime.downtime_report(store, START, END)
    asset_downtime.asset_downtime(store, "GEN-1", START, END)
    after = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert before is not None and after is not None
    assert before["n"] == after["n"]


@pytest.mark.parametrize(
    ("starts_at", "ends_at", "code"),
    [
        ("2026-03-01T00:00:00.500Z", END, "bad_time"),
        (START, "2026-03-11T00:00:00.500Z", "bad_time"),
        ("2026-03-01T00:00:00", END, "bad_time"),
        (datetime(2026, 3, 1), END, "bad_time"),
        (datetime(2026, 3, 1, tzinfo=UTC).replace(microsecond=1), END, "bad_time"),
        (END, START, "bad_window"),
        (START, START, "bad_window"),
    ],
)
def test_bad_windows_refused(store: Store, starts_at: Any, ends_at: Any, code: str) -> None:
    with raises_code(ValidationError, code):
        asset_downtime.downtime_report(store, starts_at, ends_at)
