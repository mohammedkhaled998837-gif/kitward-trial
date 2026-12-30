"""Property tests for transfer invariants under seeded and matrix cases.

Distinct from the example-based transfer suite, these pin the laws of
moving an asset between depots, exactly and never approximately:

- the blocker law: a planned window is refused exactly when it
  overlaps, half-open, a live booking, maintenance order or transfer
  for the same asset, for every status of every blocker kind and
  every relative window position; touching windows never clash and
  another asset's blockers never block;
- the state-machine law: dispatch, receive and cancel each admit
  exactly their documented source statuses, every other pairing is a
  typed refusal that leaves the whole store byte-for-byte as it was,
  and only receiving ever moves the asset;
- the movable law: dispatch and receive re-check the world the plan
  was made in, in a fixed precedence (retired/lost, stale origin,
  inactive destination, out on rental), while cancelling is always
  allowed from a live status however stale the plan has become;
The lifecycle, listing and validation laws live in the companion
test_property_transfers2, split at the lifecycle seam; the shared
seed helpers and snapshot proof defined here are imported there.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from conftest import (
    audit_count,
    insert_asset,
    insert_category,
    insert_customer,
    insert_depot,
    insert_maintenance,
    insert_reservation,
    insert_transfer,
    raises_code,
)
from kitward.errors import ConflictError, StateError, ValidationError
from kitward.store import Store
from kitward.transfers import (
    cancel_transfer,
    dispatch_transfer,
    list_transfers,
    plan_transfer,
    receive_transfer,
)

UTC = timezone.utc
BASE = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)
DAY = timedelta(days=1)


def at(day: int, hour: int = 9) -> datetime:
    """The instant ``day`` days after the base morning, at ``hour`` UTC."""
    return BASE + timedelta(days=day, hours=hour - 9)


def stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def make_world(store: Store) -> dict[str, int]:
    """Five depots (one closed), one category, one customer."""
    world = {
        "NORTH": insert_depot(store, "NORTH"),
        "SOUTH": insert_depot(store, "SOUTH"),
        "EAST": insert_depot(store, "EAST"),
        "WEST": insert_depot(store, "WEST"),
        "CLOSED": insert_depot(store, "CLOSED", active=0),
        "category": insert_category(store, "CAT-1"),
        "customer": insert_customer(store, "CUST-1"),
    }
    return world


def make_asset(
    store: Store, world: dict[str, int], code: str, depot: str = "NORTH", status: str = "available"
) -> int:
    return insert_asset(store, code, world[depot], world["category"], status=status)


def snapshot(store: Store) -> tuple[Any, ...]:
    """Every row a transfer operation could touch, in a fixed order."""
    transfers = [
        (
            row["id"],
            row["asset_id"],
            row["from_depot_id"],
            row["to_depot_id"],
            row["starts_at"],
            row["ends_at"],
            row["status"],
            row["note"],
        )
        for row in store.fetch_all("SELECT * FROM transfers ORDER BY id")
    ]
    assets = [
        (row["code"], row["depot_id"], row["status"])
        for row in store.fetch_all("SELECT * FROM assets ORDER BY code")
    ]
    depots = [
        (row["code"], row["active"])
        for row in store.fetch_all("SELECT * FROM depots ORDER BY code")
    ]
    audit = [
        (row["actor"], row["action"], row["entity"], row["entity_id"], row["detail"])
        for row in store.fetch_all("SELECT * FROM audit_log ORDER BY id")
    ]
    rentals = [
        (row["id"], row["status"]) for row in store.fetch_all("SELECT * FROM rentals ORDER BY id")
    ]
    return (transfers, assets, depots, audit, rentals)


def asset_depot(store: Store, code: str) -> str:
    row = store.fetch_one(
        "SELECT d.code AS code FROM assets a JOIN depots d ON d.id = a.depot_id WHERE a.code = ?",
        (code,),
    )
    assert row is not None
    return str(row["code"])


def seed_out_rental(store: Store, world: dict[str, int], asset_id: int, *, out: bool) -> int:
    """A 2025 hire for the asset, out or returned as asked; returns rental id.

    The booking window sits in 2025 so it never blocks a 2026 transfer
    window; only the rental status matters to the movable check.
    """
    reservation = insert_reservation(
        store,
        world["customer"],
        [(asset_id, 10000)],
        starts_at="2025-06-01T09:00:00Z",
        ends_at="2025-06-03T09:00:00Z",
        status="fulfilled",
        quoted_cents=20000,
    )
    cursor = store.connection.execute(
        "INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, "
        "status, created_at) VALUES (?, '2025-06-01T09:00:00Z', '2025-06-03T09:00:00Z', "
        "?, ?, '2025-06-01T09:00:00Z')",
        (
            reservation,
            None if out else "2025-06-03T09:00:00Z",
            "out" if out else "returned",
        ),
    )
    return int(cursor.lastrowid or 0)


# ---------------------------------------------------------------------------
# The blocker law
# ---------------------------------------------------------------------------

BLOCKER_STATUSES: dict[str, tuple[tuple[str, ...], frozenset[str]]] = {
    # kind -> (every status, the statuses that hold the asset)
    "booking": (
        ("draft", "confirmed", "fulfilled", "cancelled", "expired"),
        frozenset({"confirmed", "fulfilled"}),
    ),
    "maintenance": (
        ("scheduled", "in_progress", "done", "cancelled"),
        frozenset({"scheduled", "in_progress"}),
    ),
    "transfer": (
        ("planned", "in_transit", "received", "cancelled"),
        frozenset({"planned", "in_transit"}),
    ),
}

# Candidate windows against a blocker occupying days [10, 12).
CANDIDATES: tuple[tuple[int, int], ...] = (
    (5, 8),  # disjoint before
    (8, 10),  # touching the blocker start
    (9, 11),  # overlapping the blocker start
    (10, 12),  # identical
    (10, 11),  # inside, sharing the start
    (11, 12),  # inside, sharing the end
    (9, 13),  # containing the blocker
    (11, 13),  # overlapping the blocker end
    (12, 14),  # touching the blocker end
    (14, 15),  # disjoint after
)


def seed_blocker(
    store: Store, world: dict[str, int], kind: str, status: str, asset_id: int
) -> None:
    """One blocker row over days [10, 12) in the given kind and status."""
    if kind == "booking":
        insert_reservation(
            store,
            world["customer"],
            [(asset_id, 10000)],
            starts_at=stamp(at(10)),
            ends_at=stamp(at(12)),
            status=status,
            quoted_cents=20000,
        )
    elif kind == "maintenance":
        insert_maintenance(store, asset_id, at(10), at(12), status)
    else:
        insert_transfer(
            store,
            asset_id,
            at(10),
            at(12),
            status,
            from_depot_id=world["NORTH"],
            to_depot_id=world["SOUTH"],
        )


def test_blocker_matrix_is_exactly_half_open(store: Store, actor: str) -> None:
    world = make_world(store)
    case = 0
    for kind, (statuses, blocking) in BLOCKER_STATUSES.items():
        for status in statuses:
            for start_day, end_day in CANDIDATES:
                case += 1
                code = f"A-{case:03d}"
                # A received transfer has already moved its asset south,
                # so the candidate leaves from there; every other case
                # leaves from north. The window law is what is pinned.
                received = kind == "transfer" and status == "received"
                asset_id = make_asset(store, world, code, "SOUTH" if received else "NORTH")
                seed_blocker(store, world, kind, status, asset_id)
                destination = "EAST" if received else "SOUTH"
                overlaps = start_day < 12 and end_day > 10  # half-open, first principles
                before = snapshot(store)
                audits = audit_count(store)
                if status in blocking and overlaps:
                    with raises_code(ConflictError, "transfer_conflict"):
                        plan_transfer(store, actor, code, destination, at(start_day), at(end_day))
                    assert snapshot(store) == before, (kind, status, start_day, end_day)
                else:
                    planned = plan_transfer(
                        store, actor, code, destination, at(start_day), at(end_day)
                    )
                    assert planned["status"] == "planned", (kind, status, start_day, end_day)
                    assert planned["from_depot_code"] == ("SOUTH" if received else "NORTH")
                    assert planned["to_depot_code"] == destination
                    assert planned["starts_at"] == stamp(at(start_day))
                    assert planned["ends_at"] == stamp(at(end_day))
                    assert audit_count(store) == audits + 1
                # Planning never moves the asset, refused or not.
                assert asset_depot(store, code) == ("SOUTH" if received else "NORTH")
    assert case == 130


def test_another_assets_blockers_never_block(store: Store, actor: str) -> None:
    world = make_world(store)
    holder = make_asset(store, world, "HOLDER-1")
    make_asset(store, world, "FREE-1")
    for kind, (_, blocking) in BLOCKER_STATUSES.items():
        for status in sorted(blocking):
            seed_blocker(store, world, kind, status, holder)
    # Every live blocker kind sits on HOLDER-1 over days [10, 12); the
    # identical window for FREE-1 is still free.
    planned = plan_transfer(store, actor, "FREE-1", "SOUTH", at(10), at(12))
    assert planned["status"] == "planned"
    with raises_code(ConflictError, "transfer_conflict"):
        plan_transfer(store, actor, "HOLDER-1", "SOUTH", at(10), at(12))


# ---------------------------------------------------------------------------
# The state-machine law
# ---------------------------------------------------------------------------

OPERATIONS = {
    "dispatch": (dispatch_transfer, frozenset({"planned"}), "in_transit", "transfer.dispatch"),
    "receive": (receive_transfer, frozenset({"in_transit"}), "received", "transfer.receive"),
    "cancel": (
        cancel_transfer,
        frozenset({"planned", "in_transit"}),
        "cancelled",
        "transfer.cancel",
    ),
}


def test_state_machine_matrix_is_exact(store: Store, actor: str) -> None:
    world = make_world(store)
    case = 0
    for status in ("planned", "in_transit", "received", "cancelled"):
        for name, (operation, admitted, lands, action) in OPERATIONS.items():
            case += 1
            code = f"S-{case:02d}"
            asset_id = make_asset(store, world, code)
            insert_transfer(
                store,
                asset_id,
                at(10),
                at(12),
                status,
                from_depot_id=world["NORTH"],
                to_depot_id=world["SOUTH"],
            )
            transfer_id = int(list_transfers(store, asset_code=code)[0]["id"])
            before = snapshot(store)
            audits = audit_count(store)
            if status in admitted:
                result = operation(store, actor, transfer_id)
                assert result["status"] == lands, (status, name)
                # Only receiving moves the asset, and only to the destination.
                assert asset_depot(store, code) == ("SOUTH" if name == "receive" else "NORTH")
                assert audit_count(store) == audits + 1
                rows = store.fetch_all(
                    "SELECT action FROM audit_log WHERE entity = 'transfer' "
                    "AND entity_id = ? ORDER BY id",
                    (transfer_id,),
                )
                assert [row["action"] for row in rows] == [action]
            else:
                with raises_code(StateError, "bad_transition"):
                    operation(store, actor, transfer_id)
                assert snapshot(store) == before, (status, name)
    assert case == 12


# ---------------------------------------------------------------------------
# The movable law: re-checks at dispatch/receive, in fixed precedence
# ---------------------------------------------------------------------------


def test_movable_recheck_precedence_is_exact(store: Store, actor: str) -> None:
    world = make_world(store)
    for dispatched in (False, True):
        code = "EXC-D" if dispatched else "EXC-P"
        asset_id = make_asset(store, world, code)
        transfer = plan_transfer(store, actor, code, "SOUTH", at(10), at(12))
        transfer_id = int(transfer["id"])
        operation = receive_transfer if dispatched else dispatch_transfer
        if dispatched:
            dispatch_transfer(store, actor, transfer_id)
        rental_id = seed_out_rental(store, world, asset_id, out=True)
        # Stack every stale condition at once: lost, at the wrong depot,
        # destination inactive, out on a rental. Peel them off one at a
        # time; the refusal code must follow the documented precedence.
        store.connection.execute(
            "UPDATE assets SET status = 'lost', depot_id = ? WHERE id = ?",
            (world["EAST"], asset_id),
        )
        store.connection.execute("UPDATE depots SET active = 0 WHERE id = ?", (world["SOUTH"],))
        steps: list[tuple[str, str, Any]] = [
            ("asset_lost", "status", "retired"),
            ("asset_retired", "status", "available"),
            ("asset_not_at_origin", "depot", world["NORTH"]),
            ("depot_inactive", "south_active", 1),
            ("asset_out_on_rental", "rental", "returned"),
        ]
        for expected_code, fix, value in steps:
            before = snapshot(store)
            with raises_code(StateError, expected_code):
                operation(store, actor, transfer_id)
            assert snapshot(store) == before, (dispatched, expected_code)
            if fix == "status":
                store.connection.execute(
                    "UPDATE assets SET status = ? WHERE id = ?", (value, asset_id)
                )
            elif fix == "depot":
                store.connection.execute(
                    "UPDATE assets SET depot_id = ? WHERE id = ?", (value, asset_id)
                )
            elif fix == "south_active":
                store.connection.execute(
                    "UPDATE depots SET active = ? WHERE id = ?", (value, world["SOUTH"])
                )
            else:
                store.connection.execute(
                    "UPDATE rentals SET status = ?, returned_at = '2025-06-03T09:00:00Z' "
                    "WHERE id = ?",
                    (value, rental_id),
                )
        result = operation(store, actor, transfer_id)
        assert result["status"] == ("received" if dispatched else "in_transit")
        assert asset_depot(store, code) == ("SOUTH" if dispatched else "NORTH")


def test_cancel_is_allowed_however_stale_the_plan(store: Store, actor: str) -> None:
    world = make_world(store)
    for dispatched in (False, True):
        code = "STALE-D" if dispatched else "STALE-P"
        asset_id = make_asset(store, world, code)
        transfer = plan_transfer(store, actor, code, "SOUTH", at(10), at(12))
        transfer_id = int(transfer["id"])
        if dispatched:
            dispatch_transfer(store, actor, transfer_id)
        seed_out_rental(store, world, asset_id, out=True)
        store.connection.execute(
            "UPDATE assets SET status = 'retired', depot_id = ? WHERE id = ?",
            (world["WEST"], asset_id),
        )
        store.connection.execute("UPDATE depots SET active = 0 WHERE id = ?", (world["SOUTH"],))
        # None of the movable conditions gate cancelling: the asset
        # stays wherever it physically is and the window is freed.
        cancelled = cancel_transfer(store, actor, transfer_id)
        assert cancelled["status"] == "cancelled"
        assert asset_depot(store, code) == "WEST"
        store.connection.execute("UPDATE depots SET active = 1 WHERE id = ?", (world["SOUTH"],))


def test_plan_refusal_precedence_is_exact(store: Store, actor: str) -> None:
    world = make_world(store)
    asset_id = make_asset(store, world, "EXC-1")
    # A live transfer over the candidate window, so conflict is in play.
    insert_transfer(
        store,
        asset_id,
        at(10),
        at(12),
        "planned",
        from_depot_id=world["NORTH"],
        to_depot_id=world["SOUTH"],
    )
    store.connection.execute("UPDATE depots SET active = 0 WHERE id = ?", (world["NORTH"],))
    store.connection.execute("UPDATE assets SET status = 'retired' WHERE id = ?", (asset_id,))
    # Serviceable beats same-depot, inactive and conflict.
    before = snapshot(store)
    with raises_code(StateError, "asset_retired"):
        plan_transfer(store, actor, "EXC-1", "NORTH", at(10), at(12))
    assert snapshot(store) == before
    store.connection.execute("UPDATE assets SET status = 'available' WHERE id = ?", (asset_id,))
    before = snapshot(store)
    # Same depot beats inactive (the origin itself is inactive here).
    with raises_code(ValidationError, "same_depot"):
        plan_transfer(store, actor, "EXC-1", "NORTH", at(10), at(12))
    # Inactive destination beats conflict.
    with raises_code(StateError, "depot_inactive"):
        plan_transfer(store, actor, "EXC-1", "CLOSED", at(10), at(12))
    # Only then does the overlapping live transfer refuse the window.
    with raises_code(ConflictError, "transfer_conflict"):
        plan_transfer(store, actor, "EXC-1", "SOUTH", at(10), at(12))
    assert snapshot(store) == before


# ---------------------------------------------------------------------------
# The chain law: cancel frees the window, receive is the only move
# ---------------------------------------------------------------------------


def test_chain_cancel_reuse_and_audit_details_are_exact(store: Store, actor: str) -> None:
    world = make_world(store)
    make_asset(store, world, "EXC-1")
    window = (at(10), at(12))
    first = plan_transfer(store, actor, "EXC-1", "SOUTH", *window)
    assert asset_depot(store, "EXC-1") == "NORTH"
    cancel_transfer(store, actor, int(first["id"]))
    assert asset_depot(store, "EXC-1") == "NORTH"
    # The cancelled window is free again, to the second.
    second = plan_transfer(store, actor, "EXC-1", "SOUTH", *window)
    assert int(second["id"]) == int(first["id"]) + 1
    dispatch_transfer(store, actor, int(second["id"]))
    assert asset_depot(store, "EXC-1") == "NORTH"  # on the road, not moved
    cancel_transfer(store, actor, int(second["id"]))
    assert asset_depot(store, "EXC-1") == "NORTH"
    third = plan_transfer(store, actor, "EXC-1", "SOUTH", *window)
    dispatch_transfer(store, actor, int(third["id"]))
    receive_transfer(store, actor, int(third["id"]))
    assert asset_depot(store, "EXC-1") == "SOUTH"
    # A received transfer no longer blocks its window; the asset now
    # leaves from the south, then east, then home, same window each time.
    fourth = plan_transfer(store, actor, "EXC-1", "EAST", *window)
    assert fourth["from_depot_code"] == "SOUTH"
    dispatch_transfer(store, actor, int(fourth["id"]))
    receive_transfer(store, actor, int(fourth["id"]))
    assert asset_depot(store, "EXC-1") == "EAST"
    fifth = plan_transfer(store, actor, "EXC-1", "NORTH", *window)
    assert fifth["from_depot_code"] == "EAST"
    dispatch_transfer(store, actor, int(fifth["id"]))
    receive_transfer(store, actor, int(fifth["id"]))
    assert asset_depot(store, "EXC-1") == "NORTH"

    rows = list_transfers(store, asset_code="EXC-1")
    assert [(row["from_depot_code"], row["to_depot_code"], row["status"]) for row in rows] == [
        ("NORTH", "SOUTH", "cancelled"),
        ("NORTH", "SOUTH", "cancelled"),
        ("NORTH", "SOUTH", "received"),
        ("SOUTH", "EAST", "received"),
        ("EAST", "NORTH", "received"),
    ]
    start_text, end_text = stamp(window[0]), stamp(window[1])
    audit = [
        (row["action"], row["entity_id"], row["detail"])
        for row in store.fetch_all("SELECT * FROM audit_log WHERE entity = 'transfer' ORDER BY id")
    ]
    assert audit == [
        ("transfer.plan", first["id"], f"asset EXC-1 to depot SOUTH {start_text} to {end_text}"),
        ("transfer.cancel", first["id"], "asset EXC-1 stays at depot NORTH"),
        ("transfer.plan", second["id"], f"asset EXC-1 to depot SOUTH {start_text} to {end_text}"),
        ("transfer.dispatch", second["id"], "asset EXC-1 to depot SOUTH"),
        ("transfer.cancel", second["id"], "asset EXC-1 stays at depot NORTH"),
        ("transfer.plan", third["id"], f"asset EXC-1 to depot SOUTH {start_text} to {end_text}"),
        ("transfer.dispatch", third["id"], "asset EXC-1 to depot SOUTH"),
        ("transfer.receive", third["id"], "asset EXC-1 now at depot SOUTH"),
        ("transfer.plan", fourth["id"], f"asset EXC-1 to depot EAST {start_text} to {end_text}"),
        ("transfer.dispatch", fourth["id"], "asset EXC-1 to depot EAST"),
        ("transfer.receive", fourth["id"], "asset EXC-1 now at depot EAST"),
        ("transfer.plan", fifth["id"], f"asset EXC-1 to depot NORTH {start_text} to {end_text}"),
        ("transfer.dispatch", fifth["id"], "asset EXC-1 to depot NORTH"),
        ("transfer.receive", fifth["id"], "asset EXC-1 now at depot NORTH"),
    ]
    assert audit_count(store) == 14
