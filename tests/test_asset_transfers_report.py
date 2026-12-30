"""Transfer analytics: depot pairs, in-transit aging, overdue moves."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from conftest import insert_asset, insert_category, insert_depot, raises_code
from kitward import asset_transfers_report
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

AS_OF = datetime(2026, 2, 10, 9, 0, tzinfo=timezone.utc)
CREATED = "2026-01-01T00:00:00Z"


def _transfer(
    store: Store,
    asset_id: int,
    from_depot_id: int,
    to_depot_id: int,
    starts_at: str,
    ends_at: str,
    status: str,
) -> int:
    cursor = store.connection.execute(
        "INSERT INTO transfers(asset_id, from_depot_id, to_depot_id, starts_at, "
        "ends_at, status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (asset_id, from_depot_id, to_depot_id, starts_at, ends_at, status, CREATED),
    )
    return int(cursor.lastrowid or 0)


def _seed_world(store: Store) -> dict[str, int]:
    """Eight transfers in the Jan-Mar window, two outside it.

    As of 2026-02-10T09:00Z: DRILL-1 has been scheduled in transit for
    exactly one day and is due exactly now (not overdue); SAW-1 is 39
    days past its scheduled departure and 38 past arrival; PUMP-1 was
    due to depart a day ago and is still planned.
    """
    ids: dict[str, int] = {}
    with store.transaction():
        north = insert_depot(store, "NORTH")
        south = insert_depot(store, "SOUTH")
        east = insert_depot(store, "EAST")
        insert_depot(store, "WEST", active=0)
        power = insert_category(store, "POWER")
        gen1 = insert_asset(store, "GEN-1", north, power)
        gen2 = insert_asset(store, "GEN-2", north, power)
        drill = insert_asset(store, "DRILL-1", south, power)
        saw = insert_asset(store, "SAW-1", south, power)
        pump = insert_asset(store, "PUMP-1", east, power)
        ids["gen1_received"] = _transfer(
            store,
            gen1,
            north,
            south,
            "2026-01-05T09:00:00Z",
            "2026-01-06T09:00:00Z",
            "received",
        )
        ids["gen2_received"] = _transfer(
            store,
            gen2,
            north,
            south,
            "2026-01-06T09:00:00Z",
            "2026-01-07T09:00:00Z",
            "received",
        )
        ids["gen1_cancelled"] = _transfer(
            store,
            gen1,
            north,
            south,
            "2026-01-08T09:00:00Z",
            "2026-01-09T09:00:00Z",
            "cancelled",
        )
        ids["drill_received"] = _transfer(
            store,
            drill,
            south,
            north,
            "2026-01-10T09:00:00Z",
            "2026-01-11T09:00:00Z",
            "received",
        )
        ids["saw_in_transit"] = _transfer(
            store,
            saw,
            south,
            east,
            "2026-01-02T09:00:00Z",
            "2026-01-03T09:00:00Z",
            "in_transit",
        )
        ids["drill_in_transit"] = _transfer(
            store,
            drill,
            south,
            north,
            "2026-02-09T09:00:00Z",
            "2026-02-10T09:00:00Z",
            "in_transit",
        )
        ids["pump_planned"] = _transfer(
            store,
            pump,
            east,
            north,
            "2026-02-09T09:00:00Z",
            "2026-02-11T09:00:00Z",
            "planned",
        )
        ids["gen2_planned"] = _transfer(
            store,
            gen2,
            north,
            east,
            "2026-02-12T09:00:00Z",
            "2026-02-13T09:00:00Z",
            "planned",
        )
        ids["before_window"] = _transfer(
            store,
            gen1,
            north,
            south,
            "2025-12-01T09:00:00Z",
            "2025-12-02T09:00:00Z",
            "received",
        )
        ids["after_window"] = _transfer(
            store,
            gen1,
            north,
            south,
            "2026-03-05T09:00:00Z",
            "2026-03-06T09:00:00Z",
            "planned",
        )
    return ids


def _window_report(store: Store) -> dict:
    return asset_transfers_report.transfer_report(
        store, "2026-01-01T00:00:00Z", "2026-03-01T00:00:00Z", as_of=AS_OF
    )


def test_pairs_totals_and_depots_exact(store: Store) -> None:
    _seed_world(store)
    report = _window_report(store)
    assert report["starts_at"] == "2026-01-01T00:00:00Z"
    assert report["ends_at"] == "2026-03-01T00:00:00Z"
    assert report["as_of"] == "2026-02-10T09:00:00Z"
    assert report["totals"] == {
        "transfer_count": 8,
        "planned": 2,
        "in_transit": 2,
        "received": 3,
        "cancelled": 1,
        "pair_count": 5,
        "distinct_assets": 5,
        "in_transit_count": 2,
        "overdue_count": 2,
        "not_dispatched_count": 1,
        "arrival_overdue_count": 1,
        "max_overdue_seconds": 38 * 86400,
    }
    assert report["pairs"][0] == {
        "from_depot_code": "NORTH",
        "to_depot_code": "SOUTH",
        "total": 3,
        "planned": 0,
        "in_transit": 0,
        "received": 2,
        "cancelled": 1,
        "earliest_start": "2026-01-05T09:00:00Z",
        "latest_end": "2026-01-09T09:00:00Z",
        "distinct_assets": 2,
        "asset_codes": ["GEN-1", "GEN-2"],
        "received_percent": 66.67,
        "cancelled_percent": 33.33,
    }
    assert [
        (pair["from_depot_code"], pair["to_depot_code"], pair["total"]) for pair in report["pairs"]
    ] == [
        ("NORTH", "SOUTH", 3),
        ("SOUTH", "NORTH", 2),
        ("EAST", "NORTH", 1),
        ("NORTH", "EAST", 1),
        ("SOUTH", "EAST", 1),
    ]
    # Pair and depot figures reconcile with the headline totals.
    assert sum(pair["total"] for pair in report["pairs"]) == 8
    assert sum(depot["outbound_total"] for depot in report["depots"]) == 8
    assert sum(depot["inbound_total"] for depot in report["depots"]) == 8
    depots = {depot["depot_code"]: depot for depot in report["depots"]}
    assert depots["NORTH"] == {
        "depot_code": "NORTH",
        "active": True,
        "outbound_total": 4,
        "inbound_total": 3,
        "outbound_received": 2,
        "inbound_received": 1,
        "planned_out": 1,
        "planned_in": 1,
        "in_transit_out": 0,
        "in_transit_in": 1,
        "cancelled_out": 1,
        "cancelled_in": 0,
        "net_received": -1,
    }
    assert depots["SOUTH"]["net_received"] == 1
    assert depots["SOUTH"]["in_transit_out"] == 2
    assert depots["EAST"]["inbound_total"] == 2
    assert depots["EAST"]["planned_out"] == 1
    assert depots["EAST"]["planned_in"] == 1
    assert depots["WEST"] == {
        "depot_code": "WEST",
        "active": False,
        "outbound_total": 0,
        "inbound_total": 0,
        "outbound_received": 0,
        "inbound_received": 0,
        "planned_out": 0,
        "planned_in": 0,
        "in_transit_out": 0,
        "in_transit_in": 0,
        "cancelled_out": 0,
        "cancelled_in": 0,
        "net_received": 0,
    }


def test_in_transit_aging_and_overdue_exact(store: Store) -> None:
    ids = _seed_world(store)
    report = _window_report(store)
    assert report["in_transit"] == [
        {
            "transfer_id": ids["saw_in_transit"],
            "asset_code": "SAW-1",
            "from_depot_code": "SOUTH",
            "to_depot_code": "EAST",
            "starts_at": "2026-01-02T09:00:00Z",
            "ends_at": "2026-01-03T09:00:00Z",
            "status": "in_transit",
            "scheduled_age_seconds": 39 * 86400,
            "scheduled_age_days": 39,
            "aging_bucket": "over_30_days",
            "overdue": True,
            "overdue_seconds": 38 * 86400,
        },
        {
            "transfer_id": ids["drill_in_transit"],
            "asset_code": "DRILL-1",
            "from_depot_code": "SOUTH",
            "to_depot_code": "NORTH",
            "starts_at": "2026-02-09T09:00:00Z",
            "ends_at": "2026-02-10T09:00:00Z",
            "status": "in_transit",
            "scheduled_age_seconds": 86400,
            "scheduled_age_days": 1,
            "aging_bucket": "days_1_3",
            "overdue": False,
            "overdue_seconds": 0,
        },
    ]
    assert report["aging"] == {
        "buckets": [
            {"bucket": "before_scheduled_start", "count": 0, "transfer_ids": []},
            {"bucket": "under_1_day", "count": 0, "transfer_ids": []},
            {"bucket": "days_1_3", "count": 1, "transfer_ids": [ids["drill_in_transit"]]},
            {"bucket": "days_3_7", "count": 0, "transfer_ids": []},
            {"bucket": "days_7_30", "count": 0, "transfer_ids": []},
            {"bucket": "over_30_days", "count": 1, "transfer_ids": [ids["saw_in_transit"]]},
        ],
        "in_transit_count": 2,
        "oldest_scheduled_age_seconds": 39 * 86400,
    }
    assert report["overdue"] == [
        {
            "transfer_id": ids["saw_in_transit"],
            "asset_code": "SAW-1",
            "from_depot_code": "SOUTH",
            "to_depot_code": "EAST",
            "starts_at": "2026-01-02T09:00:00Z",
            "ends_at": "2026-01-03T09:00:00Z",
            "status": "in_transit",
            "reason": "arrival_overdue",
            "overdue_since": "2026-01-03T09:00:00Z",
            "overdue_seconds": 38 * 86400,
        },
        {
            "transfer_id": ids["pump_planned"],
            "asset_code": "PUMP-1",
            "from_depot_code": "EAST",
            "to_depot_code": "NORTH",
            "starts_at": "2026-02-09T09:00:00Z",
            "ends_at": "2026-02-11T09:00:00Z",
            "status": "planned",
            "reason": "not_dispatched",
            "overdue_since": "2026-02-09T09:00:00Z",
            "overdue_seconds": 86400,
        },
    ]


def test_no_window_includes_everything_and_filters_narrow(store: Store) -> None:
    _seed_world(store)
    everything = asset_transfers_report.transfer_report(store, as_of=AS_OF)
    assert everything["starts_at"] is None
    assert everything["totals"]["transfer_count"] == 10
    assert everything["totals"]["received"] == 4

    from_north = asset_transfers_report.transfer_report(store, as_of=AS_OF, from_depot_code="NORTH")
    assert from_north["totals"]["transfer_count"] == 6
    assert [(p["from_depot_code"], p["to_depot_code"]) for p in from_north["pairs"]] == [
        ("NORTH", "SOUTH"),
        ("NORTH", "EAST"),
    ]
    to_south = asset_transfers_report.transfer_report(
        store,
        "2026-01-01T00:00:00Z",
        "2026-03-01T00:00:00Z",
        as_of=AS_OF,
        to_depot_code="SOUTH",
    )
    assert to_south["totals"]["transfer_count"] == 3
    assert to_south["overdue"] == []
    with raises_code(NotFoundError, "depot_not_found"):
        asset_transfers_report.transfer_report(store, as_of=AS_OF, from_depot_code="NOWHERE")
    with raises_code(ValidationError, "bad_code"):
        asset_transfers_report.transfer_report(store, as_of=AS_OF, to_depot_code="not a code!")


def test_boundaries_are_not_overdue_and_early_dispatch_buckets(store: Store) -> None:
    with store.transaction():
        north = insert_depot(store, "NORTH")
        south = insert_depot(store, "SOUTH")
        power = insert_category(store, "POWER")
        gen = insert_asset(store, "GEN-1", north, power)
        drill = insert_asset(store, "DRILL-1", south, power)
        saw = insert_asset(store, "SAW-1", south, power)
        # Planned to depart exactly at as_of; in transit due exactly then.
        _transfer(
            store,
            gen,
            north,
            south,
            "2026-02-10T09:00:00Z",
            "2026-02-11T09:00:00Z",
            "planned",
        )
        _transfer(
            store,
            drill,
            south,
            north,
            "2026-02-08T09:00:00Z",
            "2026-02-10T09:00:00Z",
            "in_transit",
        )
        # Dispatched ahead of its scheduled start: negative scheduled age.
        early = _transfer(
            store,
            saw,
            south,
            north,
            "2026-02-12T09:00:00Z",
            "2026-02-13T09:00:00Z",
            "in_transit",
        )
    report = asset_transfers_report.transfer_report(store, as_of=AS_OF)
    assert report["overdue"] == []
    assert report["totals"]["max_overdue_seconds"] is None
    buckets = {b["bucket"]: b for b in report["aging"]["buckets"]}
    assert buckets["before_scheduled_start"] == {
        "bucket": "before_scheduled_start",
        "count": 1,
        "transfer_ids": [early],
    }
    assert buckets["days_1_3"]["count"] == 1
    early_row = next(r for r in report["in_transit"] if r["transfer_id"] == early)
    assert early_row["scheduled_age_seconds"] == -2 * 86400
    assert early_row["scheduled_age_days"] == -2


def test_window_edges_are_half_open(store: Store) -> None:
    with store.transaction():
        north = insert_depot(store, "NORTH")
        south = insert_depot(store, "SOUTH")
        power = insert_category(store, "POWER")
        gen = insert_asset(store, "GEN-1", north, power)
        _transfer(
            store,
            gen,
            north,
            south,
            "2026-01-01T00:00:00Z",
            "2026-01-02T00:00:00Z",
            "received",
        )
        _transfer(
            store,
            gen,
            north,
            south,
            "2026-03-01T00:00:00Z",
            "2026-03-02T00:00:00Z",
            "received",
        )
    report = _window_report(store)
    assert report["totals"]["transfer_count"] == 1


def test_empty_store_and_read_only(store: Store) -> None:
    report = asset_transfers_report.transfer_report(store, as_of=AS_OF)
    assert report["pairs"] == []
    assert report["depots"] == []
    assert report["in_transit"] == []
    assert report["overdue"] == []
    assert report["aging"]["oldest_scheduled_age_seconds"] is None
    assert report["totals"]["transfer_count"] == 0
    assert report["totals"]["max_overdue_seconds"] is None

    _seed_world(store)
    before = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    _window_report(store)
    after = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert before is not None and after is not None
    assert after["n"] == before["n"]


def test_pair_rows_flatten_and_refuse_foreign(store: Store) -> None:
    _seed_world(store)
    rows = asset_transfers_report.transfer_pair_rows(_window_report(store))
    assert rows[0] == {
        "from_depot_code": "NORTH",
        "to_depot_code": "SOUTH",
        "total": 3,
        "planned": 0,
        "in_transit": 0,
        "received": 2,
        "cancelled": 1,
        "distinct_assets": 2,
        "received_percent": 66.67,
        "cancelled_percent": 33.33,
        "earliest_start": "2026-01-05T09:00:00Z",
        "latest_end": "2026-01-09T09:00:00Z",
    }
    assert sum(row["total"] for row in rows) == 8
    with raises_code(ValidationError, "bad_report"):
        asset_transfers_report.transfer_pair_rows({"nope": []})


@pytest.mark.parametrize(
    ("starts_at", "ends_at", "as_of", "code"),
    [
        ("2026-01-01T00:00:00Z", None, AS_OF, "bad_window"),
        (None, "2026-03-01T00:00:00Z", AS_OF, "bad_window"),
        ("2026-03-01T00:00:00Z", "2026-01-01T00:00:00Z", AS_OF, "bad_window"),
        ("2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z", AS_OF, "bad_window"),
        ("2026-01-01", "2026-03-01T00:00:00Z", AS_OF, "bad_time"),
        ("2026-01-01T00:00:00.5Z", "2026-03-01T00:00:00Z", AS_OF, "bad_time"),
        (None, None, datetime(2026, 2, 10, 9, 0), "bad_time"),
        (None, None, "2026-02-10T09:00:00.25Z", "bad_time"),
        (None, None, 12345, "bad_time"),
    ],
)
def test_refusal_matrix(store: Store, starts_at, ends_at, as_of, code: str) -> None:
    with raises_code(ValidationError, code):
        asset_transfers_report.transfer_report(store, starts_at, ends_at, as_of=as_of)


def test_offset_instants_normalise_to_utc(store: Store) -> None:
    _seed_world(store)
    report = asset_transfers_report.transfer_report(
        store,
        "2026-01-01T02:00:00+02:00",
        "2026-03-01T02:00:00+02:00",
        as_of="2026-02-10T11:00:00+02:00",
    )
    assert report["starts_at"] == "2026-01-01T00:00:00Z"
    assert report["as_of"] == "2026-02-10T09:00:00Z"
    assert report["totals"]["transfer_count"] == 8
