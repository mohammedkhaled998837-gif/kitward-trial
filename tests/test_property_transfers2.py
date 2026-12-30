"""Property tests for transfer lifecycle, listing and validation laws.

Companion to test_property_transfers (blocker, state-machine,
movable and chain laws), split at the lifecycle seam; the shared
seed helpers, snapshot proof and operation table live there and are
imported, never restated:

- the lifecycle law: a fixed-seed random sequence of plan, dispatch,
  receive, cancel and world toggles (depot active, asset status, out
  on rental) is checked after every single operation against an
  in-test model, so transfer rows, asset depots and the audit trail
  must match to the row, refusals included;
- the listing law: transfers list in (window start, id) order, asset
  and status filters intersect exactly, and listing writes nothing;
- the validation law: hostile actors, notes, codes, instants and ids
  refuse typed with no trace, while the same instant written in
  different offsets stores one canonical UTC window.
"""

# ruff: noqa: S311 -- seeded generators produce test cases, not secrets

from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone
from typing import Any

from conftest import OffsetlessTz, audit_count, insert_transfer, raises_code
from kitward.errors import ConflictError, NotFoundError, StateError, ValidationError
from kitward.store import Store
from kitward.transfers import (
    cancel_transfer,
    dispatch_transfer,
    list_transfers,
    plan_transfer,
    receive_transfer,
)
from test_property_transfers import (
    OPERATIONS,
    asset_depot,
    at,
    make_asset,
    make_world,
    seed_out_rental,
    snapshot,
    stamp,
)

# ---------------------------------------------------------------------------
# The lifecycle law: seeded random walk against an in-test model
# ---------------------------------------------------------------------------

DEPOTS = ("NORTH", "SOUTH", "EAST", "WEST", "CLOSED")
ASSETS = ("EXC-1", "GEN-1", "SAW-1", "PUMP-1")


class TransferModel:
    """First-principles model of depots, assets, transfers and audit."""

    def __init__(self) -> None:
        self.active = {depot: depot != "CLOSED" for depot in DEPOTS}
        self.depot_of = dict(zip(ASSETS, DEPOTS, strict=False))
        self.status_of = {code: "available" for code in ASSETS}
        self.out = {code: False for code in ASSETS}
        # id -> [asset, from, to, start_day, end_day, status]
        self.transfers: dict[int, list[Any]] = {}
        self.next_id = 1
        self.audit_actions: list[str] = []

    def plan_refusal(self, asset: str, destination: str, start: int, end: int) -> str | None:
        if self.status_of[asset] in ("retired", "lost"):
            return f"asset_{self.status_of[asset]}"
        if destination == self.depot_of[asset]:
            return "same_depot"
        if not self.active[destination]:
            return "depot_inactive"
        for row in self.transfers.values():
            if (
                row[0] == asset
                and row[5] in ("planned", "in_transit")
                and start < row[4]
                and row[3] < end
            ):
                return "transfer_conflict"
        return None

    def movable_refusal(self, row: list[Any]) -> str | None:
        asset = row[0]
        if self.status_of[asset] in ("retired", "lost"):
            return f"asset_{self.status_of[asset]}"
        if self.depot_of[asset] != row[1]:
            return "asset_not_at_origin"
        if not self.active[row[2]]:
            return "depot_inactive"
        if self.out[asset]:
            return "asset_out_on_rental"
        return None

    def expected_rows(self) -> list[tuple[Any, ...]]:
        rows = [
            (transfer_id, row[0], row[1], row[2], stamp(at(row[3])), stamp(at(row[4])), row[5])
            for transfer_id, row in self.transfers.items()
        ]
        return sorted(rows, key=lambda row: (row[4], row[0]))


ERROR_TYPES = {
    "same_depot": ValidationError,
    "transfer_conflict": ConflictError,
}


def refusal_type(code: str) -> type[Exception]:
    return ERROR_TYPES.get(code, StateError)


def test_random_transfer_lifecycle_matches_the_model(store: Store, actor: str) -> None:
    world = make_world(store)
    model = TransferModel()
    rental_ids: dict[str, int] = {}
    for code in ASSETS:
        asset_id = make_asset(store, world, code, model.depot_of[code])
        rental_ids[code] = seed_out_rental(store, world, asset_id, out=False)
    rng = random.Random(20261226)
    counters: dict[str, int] = {}

    def counted(key: str) -> None:
        counters[key] = counters.get(key, 0) + 1

    def verify(step: int) -> None:
        rows = [
            (
                row["id"],
                row["asset_code"],
                row["from_depot_code"],
                row["to_depot_code"],
                row["starts_at"],
                row["ends_at"],
                row["status"],
            )
            for row in list_transfers(store)
        ]
        assert rows == model.expected_rows(), step
        for code in ASSETS:
            assert asset_depot(store, code) == model.depot_of[code], (step, code)
        statuses = {
            row["code"]: row["status"] for row in store.fetch_all("SELECT code, status FROM assets")
        }
        assert statuses == model.status_of, step
        actions = [
            row["action"]
            for row in store.fetch_all(
                "SELECT action FROM audit_log WHERE entity = 'transfer' ORDER BY id"
            )
        ]
        assert actions == model.audit_actions, step
        assert audit_count(store) == len(model.audit_actions), step

    for step in range(550):
        roll = rng.random()
        if roll < 0.42:  # plan
            asset = rng.choice(ASSETS)
            destination = rng.choice((*DEPOTS, "NORTH", "SOUTH", "EAST", "WEST"))
            start = rng.randrange(0, 13)
            end = start + rng.randrange(1, 5)
            refusal = model.plan_refusal(asset, destination, start, end)
            if refusal is not None:
                counted(f"plan_{refusal}")
                with raises_code(refusal_type(refusal), refusal):
                    plan_transfer(store, actor, asset, destination, at(start), at(end))
            else:
                planned = plan_transfer(store, actor, asset, destination, at(start), at(end))
                assert int(planned["id"]) == model.next_id, step
                model.transfers[model.next_id] = [
                    asset,
                    model.depot_of[asset],
                    destination,
                    start,
                    end,
                    "planned",
                ]
                model.next_id += 1
                model.audit_actions.append("transfer.plan")
                counted("plan_ok")
        elif roll < 0.80:  # dispatch / receive / cancel
            name = rng.choice(("dispatch", "dispatch", "receive", "receive", "cancel"))
            operation, admitted, lands, action = OPERATIONS[name]
            admitted_ids = [
                transfer_id for transfer_id, row in model.transfers.items() if row[5] in admitted
            ]
            if admitted_ids and rng.random() < 0.75:
                transfer_id = rng.choice(admitted_ids)
            elif model.transfers and rng.random() < 0.85:
                transfer_id = rng.choice(sorted(model.transfers))
            else:
                transfer_id = rng.randrange(1, model.next_id + 3)
            row = model.transfers.get(transfer_id)
            if row is None:
                counted("unknown_id")
                with raises_code(NotFoundError, "transfer_not_found"):
                    operation(store, actor, transfer_id)
            elif row[5] not in admitted:
                counted("bad_transition")
                with raises_code(StateError, "bad_transition"):
                    operation(store, actor, transfer_id)
            elif name != "cancel" and (refusal := model.movable_refusal(row)) is not None:
                counted(f"movable_{refusal}")
                with raises_code(StateError, refusal):
                    operation(store, actor, transfer_id)
            else:
                result = operation(store, actor, transfer_id)
                assert result["status"] == lands, step
                row[5] = lands
                if name == "receive":
                    model.depot_of[row[0]] = row[2]
                model.audit_actions.append(action)
                counted(f"{name}_ok")
        elif roll < 0.84:  # toggle a depot active flag, biased to reopen
            inactive = [depot for depot in DEPOTS if not model.active[depot]]
            depot = rng.choice(inactive) if inactive and rng.random() < 0.7 else rng.choice(DEPOTS)
            model.active[depot] = not model.active[depot]
            store.connection.execute(
                "UPDATE depots SET active = ? WHERE id = ?",
                (1 if model.active[depot] else 0, world[depot]),
            )
            counted("toggle_depot")
        elif roll < 0.88:  # toggle an asset status
            asset = rng.choice(ASSETS)
            model.status_of[asset] = rng.choice(
                ("available", "available", "available", "maintenance", "retired", "lost")
            )
            store.connection.execute(
                "UPDATE assets SET status = ? WHERE code = ?", (model.status_of[asset], asset)
            )
            counted("toggle_status")
        elif roll < 0.94:  # toggle out on rental
            asset = rng.choice(ASSETS)
            model.out[asset] = not model.out[asset]
            store.connection.execute(
                "UPDATE rentals SET status = ?, returned_at = ? WHERE id = ?",
                (
                    "out" if model.out[asset] else "returned",
                    None if model.out[asset] else "2025-06-03T09:00:00Z",
                    rental_ids[asset],
                ),
            )
            counted("toggle_out")
        else:  # hostile id on a lifecycle operation
            operation = rng.choice((dispatch_transfer, receive_transfer, cancel_transfer))
            bad_id = rng.choice((0, -3, True, "7", 2**63))
            counted("bad_id")
            with raises_code(ValidationError, "bad_int"):
                operation(store, actor, bad_id)  # type: ignore[arg-type]
        verify(step)

    # Every path really was exercised, refusals included.
    assert counters["plan_ok"] >= 40, counters
    assert counters["plan_transfer_conflict"] >= 5, counters
    assert counters["plan_same_depot"] >= 5, counters
    assert counters["dispatch_ok"] >= 10, counters
    assert counters["receive_ok"] >= 8, counters
    assert counters["cancel_ok"] >= 5, counters
    assert counters["bad_transition"] >= 10, counters
    assert counters["unknown_id"] >= 3, counters
    assert counters["bad_id"] >= 10, counters
    movable = sum(value for key, value in counters.items() if key.startswith("movable_"))
    assert movable >= 5, counters
    for toggle in ("toggle_depot", "toggle_status", "toggle_out"):
        assert counters[toggle] >= 10, counters


# ---------------------------------------------------------------------------
# The listing law
# ---------------------------------------------------------------------------


def test_listing_order_filters_and_read_only_are_exact(store: Store, actor: str) -> None:
    world = make_world(store)
    assets = {code: make_asset(store, world, code) for code in ASSETS}
    # Insertion order is deliberately not window order; two rows share
    # a start instant so the id tie-break is pinned too.
    seeded: list[tuple[str, int, int, str]] = [
        ("EXC-1", 12, 14, "planned"),
        ("GEN-1", 10, 11, "in_transit"),
        ("EXC-1", 10, 12, "received"),
        ("SAW-1", 10, 13, "cancelled"),
        ("GEN-1", 12, 13, "planned"),
        ("PUMP-1", 8, 9, "received"),
        ("SAW-1", 12, 15, "in_transit"),
        ("EXC-1", 12, 13, "cancelled"),
    ]
    for code, start, end, status in seeded:
        insert_transfer(
            store,
            assets[code],
            at(start),
            at(end),
            status,
            from_depot_id=world["NORTH"],
            to_depot_id=world["SOUTH"],
        )
    model = [
        (index + 1, code, stamp(at(start)), stamp(at(end)), status)
        for index, (code, start, end, status) in enumerate(seeded)
    ]
    ordered = sorted(model, key=lambda row: (row[2], row[0]))

    before = snapshot(store)
    everything = list_transfers(store)
    assert [
        (row["id"], row["asset_code"], row["starts_at"], row["ends_at"], row["status"])
        for row in everything
    ] == ordered
    for code in ASSETS:
        assert [row["id"] for row in list_transfers(store, asset_code=code)] == [
            row[0] for row in ordered if row[1] == code
        ]
    for status in ("planned", "in_transit", "received", "cancelled"):
        assert [row["id"] for row in list_transfers(store, status=status)] == [
            row[0] for row in ordered if row[4] == status
        ]
        for code in ASSETS:
            assert [row["id"] for row in list_transfers(store, asset_code=code, status=status)] == [
                row[0] for row in ordered if row[1] == code and row[4] == status
            ]
    # Listing is a pure read, filters and all.
    assert snapshot(store) == before
    assert audit_count(store) == 0

    with raises_code(NotFoundError, "asset_not_found"):
        list_transfers(store, asset_code="NOPE-1")
    with raises_code(ValidationError, "blank"):
        list_transfers(store, asset_code="  ")
    with raises_code(ValidationError, "bad_code"):
        list_transfers(store, asset_code="bad code!")
    for absurd in ("lost", "", 10**5000, ["planned"], None.__class__):
        with raises_code(ValidationError, "bad_choice"):
            list_transfers(store, status=absurd)  # type: ignore[arg-type]
    assert snapshot(store) == before


# ---------------------------------------------------------------------------
# The validation law
# ---------------------------------------------------------------------------


def test_plan_input_validation_leaves_no_trace(store: Store, actor: str) -> None:
    world = make_world(store)
    make_asset(store, world, "EXC-1")
    before = snapshot(store)

    def refused(error: type[Exception], code: str, **overrides: Any) -> None:
        call: dict[str, Any] = {
            "actor": actor,
            "asset_code": "EXC-1",
            "to_depot_code": "SOUTH",
            "starts_at": at(10),
            "ends_at": at(12),
        }
        call.update(overrides)
        with raises_code(error, code):
            plan_transfer(store, **call)
        assert snapshot(store) == before, (code, overrides)

    # Actor is checked first, then note, then instants, then lookups.
    refused(ValidationError, "blank", actor="")
    refused(ValidationError, "blank", actor="   ")
    refused(ValidationError, "blank", actor=None)
    refused(ValidationError, "blank", actor=42)
    refused(ValidationError, "too_long", actor="a" * 121)
    refused(ValidationError, "blank", actor="", note=None, starts_at=None)
    for note in (None, b"needed", 42, ["needed"]):
        refused(ValidationError, "bad_text", note=note)
    refused(ValidationError, "too_long", note="n" * 501)
    refused(ValidationError, "bad_text", note=None, asset_code="NOPE-1")
    # Instants: naive, offset-less, fractional, non-datetime, reversed.
    refused(ValidationError, "bad_time", starts_at=datetime(2026, 3, 12, 9, 0))
    refused(ValidationError, "bad_time", ends_at=datetime(2026, 3, 14, 9, 0))
    refused(
        ValidationError, "bad_time", starts_at=datetime(2026, 3, 12, 9, 0, tzinfo=OffsetlessTz())
    )
    refused(ValidationError, "bad_time", starts_at=at(10) + timedelta(microseconds=1))
    refused(ValidationError, "bad_time", ends_at=at(12) + timedelta(microseconds=999999))
    for moment in (None, "2026-03-12T09:00:00Z", 20260312, at(10).date()):
        refused(ValidationError, "bad_time", starts_at=moment)
    refused(ValidationError, "bad_window", starts_at=at(12), ends_at=at(12))
    refused(ValidationError, "bad_window", starts_at=at(12), ends_at=at(10))
    refused(
        ValidationError,
        "bad_window",
        starts_at=at(10),
        ends_at=at(10) - timedelta(seconds=1),
    )
    # Codes: blank, malformed, over-long and unknown, asset before depot.
    refused(ValidationError, "blank", asset_code="")
    refused(ValidationError, "bad_code", asset_code="bad code!")
    refused(ValidationError, "too_long", asset_code="A" * 65)
    refused(NotFoundError, "asset_not_found", asset_code="NOPE-1", to_depot_code="NOWHERE")
    refused(ValidationError, "blank", to_depot_code=" ")
    refused(ValidationError, "bad_code", to_depot_code="south depot")
    refused(NotFoundError, "depot_not_found", to_depot_code="NOWHERE")
    assert list_transfers(store) == []
    assert audit_count(store) == 0


def test_lifecycle_id_validation_leaves_no_trace(store: Store, actor: str) -> None:
    world = make_world(store)
    make_asset(store, world, "EXC-1")
    transfer = plan_transfer(store, actor, "EXC-1", "SOUTH", at(10), at(12))
    before = snapshot(store)
    for operation in (dispatch_transfer, receive_transfer, cancel_transfer):
        for bad_id in (0, -1, True, False, 1.5, "1", None, [1], 2**63, 10**5000, -(10**5000)):
            with raises_code(ValidationError, "bad_int"):
                operation(store, actor, bad_id)  # type: ignore[arg-type]
            assert snapshot(store) == before
        for unknown in (9999, 2**63 - 1):
            with raises_code(NotFoundError, "transfer_not_found"):
                operation(store, actor, unknown)
            assert snapshot(store) == before
        # The actor is refused before the id is even looked at.
        with raises_code(ValidationError, "blank"):
            operation(store, "  ", 10**5000)
        assert snapshot(store) == before
    # The one real transfer survived every hostile call untouched.
    assert list_transfers(store)[0]["status"] == "planned"
    assert int(transfer["id"]) == 1


def test_offsets_canonicalise_and_touching_windows_plan(store: Store, actor: str) -> None:
    world = make_world(store)
    make_asset(store, world, "EXC-1")
    # The same window written in three offsets stores one UTC window;
    # actor and note are stripped exactly once.
    plus = timezone(timedelta(hours=5, minutes=30))
    minus = timezone(timedelta(hours=-4))
    planned = plan_transfer(
        store,
        "  op-7  ",
        "EXC-1",
        "SOUTH",
        datetime(2026, 3, 12, 14, 30, tzinfo=plus),  # 09:00 UTC
        datetime(2026, 3, 14, 5, 0, tzinfo=minus),  # 09:00 UTC
        note="  harbour job  ",
    )
    assert planned["starts_at"] == "2026-03-12T09:00:00Z"
    assert planned["ends_at"] == "2026-03-14T09:00:00Z"
    assert planned["note"] == "harbour job"
    audit = store.fetch_all("SELECT actor, detail FROM audit_log ORDER BY id")
    assert [(row["actor"], row["detail"]) for row in audit] == [
        (
            "op-7",
            "asset EXC-1 to depot SOUTH 2026-03-12T09:00:00Z to 2026-03-14T09:00:00Z",
        )
    ]
    # A window touching the first at its end, written in another
    # offset, does not clash; one second of overlap does.
    touching = plan_transfer(
        store,
        actor,
        "EXC-1",
        "SOUTH",
        datetime(2026, 3, 14, 11, 0, tzinfo=timezone(timedelta(hours=2))),  # 09:00 UTC
        at(16),
    )
    assert touching["starts_at"] == "2026-03-14T09:00:00Z"
    with raises_code(ConflictError, "transfer_conflict"):
        plan_transfer(store, actor, "EXC-1", "SOUTH", at(16) - timedelta(seconds=1), at(17))
    # A one-second window is a real window.
    brief = plan_transfer(store, actor, "EXC-1", "EAST", at(20), at(20) + timedelta(seconds=1))
    assert brief["starts_at"] == stamp(at(20))
    assert brief["ends_at"] == stamp(at(20) + timedelta(seconds=1))
    assert asset_depot(store, "EXC-1") == "NORTH"
