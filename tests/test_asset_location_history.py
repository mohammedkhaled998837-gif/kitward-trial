"""Asset location history: stays, movements and point-in-time answers."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from conftest import raises_code, seed_fleet
from kitward import asset_location_history
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

UTC = timezone.utc
AS_OF = "2026-01-21T07:00:00Z"


@pytest.fixture()
def travelled(store: Store) -> Store:
    """GEN-1: NORTH, out to CUST-1, to SOUTH, out to CUST-2, en route back."""
    seed_fleet(store)
    conn = store.connection
    conn.execute(
        "INSERT INTO reservations(id, customer_id, starts_at, ends_at, status, "
        "quoted_cents, deposit_cents, created_at) VALUES "
        "(1, 1, '2026-01-05T09:00:00Z', '2026-01-07T09:00:00Z', 'fulfilled', "
        "20000, 50000, '2026-01-03T09:00:00Z'), "
        "(2, 2, '2026-01-12T09:00:00Z', '2026-01-13T09:00:00Z', 'fulfilled', "
        "10000, 50000, '2026-01-11T09:00:00Z')"
    )
    conn.execute(
        "INSERT INTO reservation_lines(reservation_id, asset_id, daily_rate_cents, "
        "deposit_cents) VALUES (1, 1, 10000, 50000), (2, 1, 10000, 50000)"
    )
    conn.execute(
        "INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, returned_at, "
        "status, deposit_held_cents, created_at) VALUES "
        "(1, 1, '2026-01-05T09:00:00Z', '2026-01-07T09:00:00Z', "
        "'2026-01-07T09:00:00Z', 'returned', 50000, '2026-01-05T09:00:00Z'), "
        "(2, 2, '2026-01-12T09:00:00Z', '2026-01-13T09:00:00Z', "
        "'2026-01-13T09:00:00Z', 'returned', 50000, '2026-01-12T09:00:00Z')"
    )
    conn.execute(
        "INSERT INTO deliveries(id, rental_id, kind, address, scheduled_at, status, "
        "fee_cents, created_at, completed_at) VALUES "
        "(1, 1, 'delivery', '12 Site Road', '2026-01-05T10:00:00Z', 'done', "
        "5000, '2026-01-05T09:00:00Z', '2026-01-05T10:00:00Z'), "
        "(2, 1, 'collection', '12 Site Road', '2026-01-07T08:00:00Z', 'done', "
        "5000, '2026-01-05T09:00:00Z', '2026-01-07T08:00:00Z')"
    )
    conn.execute(
        "INSERT INTO transfers(id, asset_id, from_depot_id, to_depot_id, starts_at, "
        "ends_at, status, note, created_at) VALUES "
        "(1, 1, 1, 2, '2026-01-10T07:00:00Z', '2026-01-10T15:00:00Z', 'received', "
        "'', '2026-01-09T07:00:00Z'), "
        "(2, 1, 2, 1, '2026-01-20T07:00:00Z', '2026-01-20T15:00:00Z', 'in_transit', "
        "'', '2026-01-19T07:00:00Z')"
    )
    # Receiving transfer 1 moved the register depot to SOUTH.
    conn.execute("UPDATE assets SET depot_id = 2 WHERE id = 1")
    return store


def test_stays_movements_and_totals_exact(travelled: Store) -> None:
    history = asset_location_history.asset_location_history(travelled, "GEN-1", as_of=AS_OF)
    assert history["initial_depot_code"] == "NORTH"
    assert history["initial_depot_basis"] == "first_received_transfer_origin"
    assert history["register_depot_code"] == "SOUTH"
    assert history["chain_consistent"] is True
    assert history["inconsistencies"] == []
    stays = [
        (
            stay["state"],
            stay["depot_code"] or stay["customer_code"] or stay["to_depot_code"],
            stay["starts_at"],
            stay["ends_at"],
            stay["seconds"],
            stay["ongoing"],
        )
        for stay in history["stays"]
    ]
    assert stays == [
        ("at_depot", "NORTH", "2026-01-01T00:00:00Z", "2026-01-05T09:00:00Z", 378_000, False),
        (
            "with_customer",
            "CUST-1",
            "2026-01-05T09:00:00Z",
            "2026-01-07T09:00:00Z",
            172_800,
            False,
        ),
        ("at_depot", "NORTH", "2026-01-07T09:00:00Z", "2026-01-10T07:00:00Z", 252_000, False),
        ("in_transit", "SOUTH", "2026-01-10T07:00:00Z", "2026-01-10T15:00:00Z", 28_800, False),
        ("at_depot", "SOUTH", "2026-01-10T15:00:00Z", "2026-01-12T09:00:00Z", 151_200, False),
        (
            "with_customer",
            "CUST-2",
            "2026-01-12T09:00:00Z",
            "2026-01-13T09:00:00Z",
            86_400,
            False,
        ),
        ("at_depot", "SOUTH", "2026-01-13T09:00:00Z", "2026-01-20T07:00:00Z", 597_600, False),
        ("in_transit", "NORTH", "2026-01-20T07:00:00Z", None, 86_400, True),
    ]
    assert history["stays"][1]["address"] == "12 Site Road"
    assert history["stays"][5]["address"] is None
    assert history["current_location"] == {
        "state": "in_transit",
        "depot_code": None,
        "customer_code": None,
        "rental_id": None,
        "transfer_id": 2,
        "from_depot_code": "SOUTH",
        "to_depot_code": "NORTH",
        "address": None,
        "since": "2026-01-20T07:00:00Z",
    }
    assert history["totals"] == {
        "seconds_at_depots": {"NORTH": 630_000, "SOUTH": 748_800},
        "seconds_with_customers": 259_200,
        "seconds_in_transit": 115_200,
        "rental_count": 2,
        "transfers_received": 1,
        "transfers_in_transit": 1,
        "transfers_planned": 0,
        "transfers_cancelled": 0,
        "depots_stayed": 2,
    }
    # Every second since registration is accounted for exactly once.
    totals = history["totals"]
    accounted = (
        sum(totals["seconds_at_depots"].values())
        + totals["seconds_with_customers"]
        + totals["seconds_in_transit"]
    )
    assert accounted == 20 * 86_400 + 7 * 3_600
    movements = [(m["at"], m["kind"]) for m in history["movements"]]
    assert movements == [
        ("2026-01-01T00:00:00Z", "registered"),
        ("2026-01-05T09:00:00Z", "checked_out"),
        ("2026-01-05T10:00:00Z", "delivered"),
        ("2026-01-07T08:00:00Z", "collected"),
        ("2026-01-07T09:00:00Z", "returned"),
        ("2026-01-10T07:00:00Z", "transfer_departed"),
        ("2026-01-10T15:00:00Z", "transfer_arrived"),
        ("2026-01-12T09:00:00Z", "checked_out"),
        ("2026-01-13T09:00:00Z", "returned"),
        ("2026-01-20T07:00:00Z", "transfer_departed"),
    ]
    returned = [m for m in history["movements"] if m["kind"] == "returned"]
    assert [m["depot_code"] for m in returned] == ["NORTH", "SOUTH"]


def test_location_at_half_open_boundaries(travelled: Store) -> None:
    at = asset_location_history.location_at
    assert at(travelled, "GEN-1", "2025-12-31T23:59:59Z")["state"] == "not_registered"
    assert at(travelled, "GEN-1", "2026-01-01T00:00:00Z")["depot_code"] == "NORTH"
    checkout = at(travelled, "GEN-1", "2026-01-05T09:00:00Z")
    assert (checkout["state"], checkout["customer_code"]) == ("with_customer", "CUST-1")
    assert checkout["address"] == "12 Site Road"
    assert at(travelled, "GEN-1", "2026-01-07T09:00:00Z")["depot_code"] == "NORTH"
    transit = at(travelled, "GEN-1", "2026-01-10T10:00:00Z")
    assert (transit["state"], transit["from_depot_code"], transit["to_depot_code"]) == (
        "in_transit",
        "NORTH",
        "SOUTH",
    )
    assert at(travelled, "GEN-1", "2026-01-10T15:00:00Z")["depot_code"] == "SOUTH"
    # Offset text names the same instant.
    assert at(travelled, "GEN-1", "2026-01-10T17:00:00+02:00")["depot_code"] == "SOUTH"


def test_quiet_asset_and_planned_cancelled_never_move(store: Store) -> None:
    seed_fleet(store)
    store.connection.execute(
        "INSERT INTO transfers(id, asset_id, from_depot_id, to_depot_id, starts_at, "
        "ends_at, status, note, created_at) VALUES "
        "(1, 2, 1, 2, '2026-02-01T07:00:00Z', '2026-02-01T15:00:00Z', 'planned', "
        "'', '2026-01-20T07:00:00Z'), "
        "(2, 2, 1, 2, '2026-01-15T07:00:00Z', '2026-01-15T15:00:00Z', 'cancelled', "
        "'', '2026-01-14T07:00:00Z')"
    )
    history = asset_location_history.asset_location_history(
        store, "GEN-2", as_of="2026-01-11T00:00:00Z"
    )
    assert history["initial_depot_basis"] == "register_depot_no_moving_transfer"
    assert len(history["stays"]) == 1
    stay = history["stays"][0]
    assert (stay["state"], stay["depot_code"], stay["seconds"], stay["ongoing"]) == (
        "at_depot",
        "NORTH",
        10 * 86_400,
        True,
    )
    assert history["current_location"]["state"] == "at_depot"
    assert history["totals"]["transfers_planned"] == 1
    assert history["totals"]["transfers_cancelled"] == 1
    kinds = [m["kind"] for m in history["movements"]]
    assert kinds == ["registered", "transfer_cancelled", "transfer_planned"]


def test_still_out_rental_is_current_location(store: Store) -> None:
    seed_fleet(store)
    conn = store.connection
    conn.execute(
        "INSERT INTO reservations(id, customer_id, starts_at, ends_at, status, "
        "quoted_cents, deposit_cents, created_at) VALUES "
        "(1, 1, '2026-01-05T09:00:00Z', '2026-01-07T09:00:00Z', 'fulfilled', "
        "20000, 50000, '2026-01-03T09:00:00Z')"
    )
    conn.execute(
        "INSERT INTO reservation_lines(reservation_id, asset_id, daily_rate_cents, "
        "deposit_cents) VALUES (1, 3, 4000, 20000)"
    )
    conn.execute(
        "INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, returned_at, "
        "status, deposit_held_cents, created_at) VALUES "
        "(1, 1, '2026-01-05T09:00:00Z', '2026-01-07T09:00:00Z', NULL, "
        "'out', 20000, '2026-01-05T09:00:00Z')"
    )
    history = asset_location_history.asset_location_history(
        store, "DRILL-1", as_of="2026-01-09T09:00:00Z"
    )
    current = history["current_location"]
    assert (current["state"], current["customer_code"], current["rental_id"]) == (
        "with_customer",
        "CUST-1",
        1,
    )
    assert history["totals"]["seconds_with_customers"] == 4 * 86_400
    assert history["totals"]["seconds_at_depots"] == {"SOUTH": 4 * 86_400 + 9 * 3_600}


def test_inconsistencies_surfaced_not_repaired(store: Store) -> None:
    seed_fleet(store)
    # DRILL-1 sits at SOUTH; a received transfer to NORTH whose receipt
    # never updated the register depot (direct-write damage).
    store.connection.execute(
        "INSERT INTO transfers(id, asset_id, from_depot_id, to_depot_id, starts_at, "
        "ends_at, status, note, created_at) VALUES "
        "(1, 3, 2, 1, '2026-01-10T07:00:00Z', '2026-01-10T15:00:00Z', 'received', "
        "'', '2026-01-09T07:00:00Z')"
    )
    history = asset_location_history.asset_location_history(
        store, "DRILL-1", as_of="2026-01-11T00:00:00Z"
    )
    assert history["chain_consistent"] is False
    assert [item["code"] for item in history["inconsistencies"]] == ["register_depot_mismatch"]
    # The timeline still follows the transfer record.
    assert history["current_location"]["depot_code"] == "NORTH"
    assert history["register_depot_code"] == "SOUTH"


def test_rows_and_read_only(travelled: Store) -> None:
    before = travelled.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    history = asset_location_history.asset_location_history(travelled, "GEN-1", as_of=AS_OF)
    rows = asset_location_history.location_rows(history)
    assert len(rows) == 8
    assert rows[1] == {
        "asset_code": "GEN-1",
        "state": "with_customer",
        "depot_code": None,
        "customer_code": "CUST-1",
        "rental_id": 1,
        "transfer_id": None,
        "address": "12 Site Road",
        "starts_at": "2026-01-05T09:00:00Z",
        "ends_at": "2026-01-07T09:00:00Z",
        "seconds": 172_800,
        "ongoing": False,
    }
    after = travelled.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert before is not None and after is not None
    assert after["n"] == before["n"]
    with raises_code(ValidationError, "bad_history"):
        asset_location_history.location_rows({"stays": "nope"})


def test_refusals(store: Store) -> None:
    seed_fleet(store)
    with raises_code(NotFoundError, "asset_not_found"):
        asset_location_history.asset_location_history(store, "NOPE-1")
    with raises_code(ValidationError, "blank"):
        asset_location_history.asset_location_history(store, "  ")
    with raises_code(ValidationError, "bad_time"):
        asset_location_history.asset_location_history(
            store, "GEN-1", as_of=datetime(2026, 1, 21, 7, 0, 0, 500000, tzinfo=UTC)
        )
    with raises_code(ValidationError, "bad_time"):
        asset_location_history.location_at(store, "GEN-1", datetime(2026, 1, 21, 7, 0))
    with raises_code(ValidationError, "bad_time"):
        asset_location_history.location_at(store, "GEN-1", "2026-01-21T07:00:00.5Z")
