"""Depot inventory: piles partition the homed fleet exactly."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from conftest import (
    insert_asset,
    insert_category,
    insert_customer,
    insert_depot,
    insert_maintenance,
    insert_reservation,
    insert_transfer,
    raises_code,
)
from kitward import depot_inventory
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

UTC = timezone.utc
AS_OF = "2026-07-01T09:00:00Z"


def _out_rental(
    store: Store, customer_id: int, asset_id: int, *, out: str, due: str, rate: int
) -> None:
    reservation_id = insert_reservation(
        store,
        customer_id,
        [(asset_id, rate)],
        starts_at=out,
        ends_at=due,
        status="fulfilled",
        quoted_cents=rate,
    )
    store.connection.execute(
        "INSERT INTO rentals(reservation_id, checked_out_at, due_at, status, "
        "created_at) VALUES (?, ?, ?, 'out', '2026-01-01T00:00:00Z')",
        (reservation_id, out, due),
    )


def _world(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    insert_depot(store, "EAST")
    power = insert_category(store, "POWER")
    tool = insert_category(store, "TOOL")
    customer = insert_customer(store, "CUST-1")
    insert_asset(store, "GEN-1", north, power, daily_rate_cents=10000, replacement_cents=900000)
    gen2 = insert_asset(
        store, "GEN-2", north, power, daily_rate_cents=15000, replacement_cents=1200000
    )
    drill = insert_asset(
        store, "DRILL-1", north, tool, daily_rate_cents=4000, replacement_cents=300000
    )
    saw = insert_asset(
        store,
        "SAW-1",
        south,
        tool,
        daily_rate_cents=2500,
        replacement_cents=200000,
        status="maintenance",
    )
    pump = insert_asset(
        store, "PUMP-1", south, power, daily_rate_cents=8000, replacement_cents=500000
    )
    lift = insert_asset(
        store, "LIFT-1", south, power, daily_rate_cents=20000, replacement_cents=2000000
    )
    insert_asset(store, "OLD-1", north, tool, replacement_cents=100000, status="retired")
    insert_asset(store, "NEW-1", north, power, replacement_cents=700000)
    store.connection.execute(
        "UPDATE assets SET created_at = '2026-08-01T00:00:00Z' WHERE code = 'NEW-1'"
    )
    _out_rental(
        store, customer, gen2, out="2026-06-28T09:00:00Z", due="2026-07-03T09:00:00Z", rate=15000
    )
    _out_rental(
        store, customer, drill, out="2026-06-25T09:00:00Z", due="2026-06-30T09:00:00Z", rate=4000
    )
    insert_maintenance(
        store,
        saw,
        datetime(2026, 6, 29, 9, tzinfo=UTC),
        datetime(2026, 7, 5, 9, tzinfo=UTC),
        "in_progress",
    )
    insert_transfer(
        store,
        pump,
        datetime(2026, 6, 30, 9, tzinfo=UTC),
        datetime(2026, 7, 2, 9, tzinfo=UTC),
        "in_transit",
        from_depot_id=south,
        to_depot_id=north,
    )
    insert_transfer(
        store,
        lift,
        datetime(2026, 7, 5, 9, tzinfo=UTC),
        datetime(2026, 7, 6, 9, tzinfo=UTC),
        "planned",
        from_depot_id=south,
        to_depot_id=north,
    )


def _by_code(report: dict, key: str = "depots") -> dict:
    return {row["code"]: row for row in report[key]}


def test_inventory_piles_reconcile_exactly(store: Store) -> None:
    _world(store)
    audit_before = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    report = depot_inventory.inventory_report(store, as_of=AS_OF)
    assert store.fetch_one("SELECT COUNT(*) AS n FROM audit_log") == audit_before
    depots = _by_code(report)
    north, south, east = depots["NORTH"], depots["SOUTH"], depots["EAST"]
    assert north["rank"] == 2 and south["rank"] == 1 and east["rank"] == 3
    assert north["homed"] == {"count": 3, "replacement_cents": 2400000, "daily_rate_cents": 29000}
    assert north["on_hand"]["count"] == 1
    assert north["on_hand"]["replacement_cents"] == 900000
    assert north["out_on_hire"] == {
        "count": 2,
        "replacement_cents": 1500000,
        "daily_rate_cents": 19000,
    }
    assert north["in_transit_out"]["count"] == 0
    assert north["inbound"] == {"count": 1, "replacement_cents": 500000, "daily_rate_cents": 8000}
    assert north["planned_inbound"]["count"] == 1
    assert north["on_hand_available"]["daily_rate_cents"] == 10000
    assert north["overdue_out_count"] == 1
    assert north["on_hand_share_percent"] == 33.33
    assert "overdue_returns" in north["reasons"]
    assert "inbound_in_transit" in north["reasons"]
    assert south["homed"]["replacement_cents"] == 2700000
    assert south["on_hand"] == {"count": 2, "replacement_cents": 2200000, "daily_rate_cents": 22500}
    assert south["in_transit_out"]["count"] == 1
    assert south["on_hand_maintenance"]["count"] == 1
    assert south["on_hand_available"]["daily_rate_cents"] == 20000
    assert south["planned_outbound"]["count"] == 1
    assert east["homed"]["count"] == 0 and east["on_hand_share_percent"] is None
    for depot in depots.values():
        piles = sum(depot[name]["count"] for name in ("on_hand", "out_on_hire", "in_transit_out"))
        assert piles == depot["homed"]["count"]
    totals = report["totals"]
    assert totals["homed"] == {"count": 6, "replacement_cents": 5100000, "daily_rate_cents": 59500}
    assert totals["on_hand"]["count"] == 3
    assert totals["on_hand"]["replacement_cents"] == 3100000
    assert totals["out_on_hire"]["count"] == 2
    assert totals["in_transit_out"]["count"] == 1
    assert totals["inbound"]["count"] == 1
    assert totals["on_hand_available"]["daily_rate_cents"] == 30000
    assert totals["on_hand_share_percent"] == 50.0
    assert totals["overdue_out_count"] == 1
    assert totals["retired_lost_count"] == 1
    assert totals["retired_lost_replacement_cents"] == 100000
    assert totals["not_in_service_count"] == 1
    assert totals["not_in_service_replacement_cents"] == 700000
    categories = _by_code(report, "categories")
    assert categories["POWER"]["homed"]["count"] == 4
    assert categories["POWER"]["on_hand"]["count"] == 2
    assert categories["POWER"]["out_on_hire"]["count"] == 1
    assert categories["POWER"]["in_transit_out"]["count"] == 1
    assert categories["TOOL"]["homed"]["count"] == 2
    assert categories["TOOL"]["on_hand"]["count"] == 1
    assets = {a["code"]: a for a in report["assets"]}
    assert assets["DRILL-1"]["position"] == "out_on_hire"
    assert assets["DRILL-1"]["overdue"] is True
    assert assets["GEN-2"]["overdue"] is False
    assert assets["PUMP-1"]["position"] == "in_transit_out"
    assert assets["PUMP-1"]["peer_depot"] == "NORTH"
    assert assets["PUMP-1"]["expected_back"] == "2026-07-02T09:00:00Z"
    assert assets["LIFT-1"]["position"] == "on_hand"
    assert "planned_move" in assets["LIFT-1"]["reasons"]
    assert "OLD-1" not in assets and "NEW-1" not in assets
    assert report["asset_count"] == 6


def test_filters_limit_single_and_rows(store: Store) -> None:
    _world(store)
    only_north = depot_inventory.inventory_report(store, as_of=AS_OF, depot_code="NORTH", limit=1)
    assert [d["code"] for d in only_north["depots"]] == ["NORTH"]
    assert only_north["depots"][0]["rank"] == 2
    assert len(only_north["assets"]) == 1
    assert only_north["asset_count"] == 3
    assert only_north["totals"]["homed"]["count"] == 6
    power_only = depot_inventory.inventory_report(store, as_of=AS_OF, category_code="POWER")
    assert power_only["totals"]["homed"]["count"] == 4
    single = depot_inventory.depot_inventory(store, "SOUTH", as_of=AS_OF)
    assert single["rank"] == 1
    assert single["fleet_on_hand_count"] == 3
    assert single["fleet_homed_count"] == 6
    assert {a["code"] for a in single["assets"]} == {"SAW-1", "PUMP-1", "LIFT-1"}
    rows = depot_inventory.inventory_rows(depot_inventory.inventory_report(store, as_of=AS_OF))
    south_row = next(r for r in rows if r["code"] == "SOUTH")
    assert south_row["on_hand_count"] == 2
    assert south_row["on_hand_replacement_cents"] == 2200000
    assert south_row["in_transit_out_count"] == 1
    with raises_code(ValidationError, "bad_report"):
        depot_inventory.inventory_rows({"nope": []})


def test_past_instant_and_offset_equivalence(store: Store) -> None:
    _world(store)
    early = depot_inventory.inventory_report(store, as_of="2026-06-26T09:00:00Z")
    # DRILL-1 already out; GEN-2 and PUMP-1 still on hand.
    assert early["totals"]["out_on_hire"]["count"] == 1
    assert early["totals"]["in_transit_out"]["count"] == 0
    assert early["totals"]["on_hand"]["count"] == 5
    offset = depot_inventory.inventory_report(store, as_of="2026-07-01T11:00:00+02:00")
    assert offset["totals"] == depot_inventory.inventory_report(store, as_of=AS_OF)["totals"]


def test_empty_store_and_validation(store: Store) -> None:
    report = depot_inventory.inventory_report(store, as_of=AS_OF)
    assert report["depots"] == [] and report["totals"]["homed"]["count"] == 0
    assert report["totals"]["on_hand_share_percent"] is None
    _world(store)
    with raises_code(NotFoundError, "depot_not_found"):
        depot_inventory.inventory_report(store, as_of=AS_OF, depot_code="WEST")
    with raises_code(NotFoundError, "category_not_found"):
        depot_inventory.inventory_report(store, as_of=AS_OF, category_code="HEAVY")
    with raises_code(NotFoundError, "depot_not_found"):
        depot_inventory.depot_inventory(store, "WEST", as_of=AS_OF)
    for bad_limit in (0, 1001, True, 10**5000):
        with raises_code(ValidationError, "bad_int"):
            depot_inventory.inventory_report(store, as_of=AS_OF, limit=bad_limit)
    with raises_code(ValidationError, "bad_time"):
        depot_inventory.inventory_report(store, as_of="2026-07-01T09:00:00.5Z")
    with raises_code(ValidationError, "bad_time"):
        depot_inventory.inventory_report(store, as_of=datetime(2026, 7, 1, 9, 0))
    with pytest.raises(ValidationError):
        depot_inventory.inventory_report(store, as_of=object())  # type: ignore[arg-type]
