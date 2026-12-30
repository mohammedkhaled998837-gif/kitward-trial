"""Property laws for maintenance orders, checked against exact models.

The lifecycle suite in test_upkeep.py pins individual behaviours and
test_maintenance.py pins review defects. This suite states the laws
those behaviours compose into: half-open blocking against every kind
of blocker in every status, a seeded random lifecycle walk mirrored
by an in-test model after every operation, and the transition matrix
with its exact audit trail. Meter and cost boundaries, possession
guards, hostile inputs, and listing laws live in the companion
test_property_maintenance2, which imports the yard fixture, seed
helpers, and snapshot proof from here. Every refusal must leave the
whole snapshot untouched.
"""

# ruff: noqa: S311 -- seeded generators produce test cases, not secrets
from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from conftest import (
    audit_actions,
    audit_count,
    insert_asset,
    insert_category,
    insert_customer,
    insert_depot,
    insert_maintenance,
    insert_reservation,
    insert_transfer,
    raises_code,
    stamp,
)
from kitward.errors import ConflictError, NotFoundError, StateError, ValidationError
from kitward.maintenance import (
    cancel_maintenance,
    complete_maintenance,
    list_maintenance,
    maintenance_due,
    schedule_maintenance,
    start_maintenance,
)
from kitward.store import Store

UTC = timezone.utc
BASE = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)


def moment(days: float = 0, hours: float = 0, seconds: float = 0) -> datetime:
    return BASE + timedelta(days=days, hours=hours, seconds=seconds)


@pytest.fixture()
def yard(store: Store) -> dict[str, int]:
    """Two depots (ids 1 and 2), one category, one customer."""
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    category = insert_category(store, "POWER", name="Power tools")
    customer = insert_customer(store, "CUST-1")
    return {"north": north, "south": south, "category": category, "customer": customer}


def add_asset(
    store: Store,
    yard: dict[str, int],
    code: str,
    *,
    status: str = "available",
    meter_hours: int = 0,
    service_interval_hours: int | None = None,
    last_service_meter: int = 0,
    depot: str = "north",
) -> int:
    return insert_asset(
        store,
        code,
        yard[depot],
        yard["category"],
        status=status,
        meter_hours=meter_hours,
        service_interval_hours=service_interval_hours,
        last_service_meter=last_service_meter,
    )


def snapshot(store: Store) -> tuple[Any, ...]:
    """Every order, every asset's workshop state, and the audit size."""
    orders = [
        (
            int(row["id"]),
            str(row["asset_code"]),
            str(row["kind"]),
            str(row["starts_at"]),
            str(row["ends_at"]),
            str(row["status"]),
            int(row["cost_cents"]),
            str(row["note"]),
            row["meter_at_service"],
        )
        for row in list_maintenance(store)
    ]
    assets = [
        (
            str(row["code"]),
            str(row["status"]),
            int(row["meter_hours"]),
            int(row["last_service_meter"]),
        )
        for row in store.fetch_all(
            "SELECT code, status, meter_hours, last_service_meter FROM assets ORDER BY code"
        )
    ]
    return (orders, assets, audit_count(store))


def asset_state(store: Store, code: str) -> tuple[str, int, int]:
    row = store.fetch_one(
        "SELECT status, meter_hours, last_service_meter FROM assets WHERE code = ?", (code,)
    )
    assert row is not None
    return str(row["status"]), int(row["meter_hours"]), int(row["last_service_meter"])


# ---------------------------------------------------------------------------
# Blocking law: every blocker kind, every status, every window position
# ---------------------------------------------------------------------------

BLOCKING = {
    "booking": {"confirmed", "fulfilled"},
    "maintenance": {"scheduled", "in_progress"},
    "transfer": {"planned", "in_transit"},
}
ALL_STATUSES = {
    "booking": ("draft", "confirmed", "fulfilled", "cancelled", "expired"),
    "maintenance": ("scheduled", "in_progress", "done", "cancelled"),
    "transfer": ("planned", "in_transit", "received", "cancelled"),
}
# Candidate windows against a blocker at [day 2, day 4): touching on
# either side must pass, the three overlapping positions must not.
POSITIONS = ((0, 2, False), (1, 3, True), (2, 4, True), (3, 5, True), (4, 6, False))


def seed_blocker(store: Store, yard: dict[str, int], kind: str, asset_id: int, status: str) -> None:
    if kind == "booking":
        insert_reservation(
            store,
            yard["customer"],
            [(asset_id, 10000)],
            starts_at=stamp(moment(2)),
            ends_at=stamp(moment(4)),
            status=status,
            quoted_cents=20000,
        )
    elif kind == "maintenance":
        insert_maintenance(store, asset_id, moment(2), moment(4), status)
    else:
        insert_transfer(store, asset_id, moment(2), moment(4), status)


def test_blocker_matrix_is_exactly_half_open(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    cases = blocked = scheduled = 0
    serial = 0
    for kind, statuses in ALL_STATUSES.items():
        for status in statuses:
            for start_day, end_day, overlaps in POSITIONS:
                serial += 1
                code = f"A{serial:03d}"
                asset_id = add_asset(store, yard, code)
                seed_blocker(store, yard, kind, asset_id, status)
                before = snapshot(store)
                cases += 1
                if overlaps and status in BLOCKING[kind]:
                    with raises_code(ConflictError, "maintenance_conflict"):
                        schedule_maintenance(
                            store, actor, code, "service", moment(start_day), moment(end_day)
                        )
                    assert snapshot(store) == before
                    blocked += 1
                else:
                    order = schedule_maintenance(
                        store, actor, code, "service", moment(start_day), moment(end_day)
                    )
                    assert order["status"] == "scheduled"
                    assert order["starts_at"] == stamp(moment(start_day))
                    assert order["ends_at"] == stamp(moment(end_day))
                    scheduled += 1
    assert cases == 65
    assert blocked == 18  # 2 blocking statuses x 3 overlaps x 3 kinds
    assert scheduled == 47


def test_split_window_blocks_exactly_like_the_whole(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    """Two touching halves hold the asset exactly as one long window."""
    add_asset(store, yard, "WHOLE-1")
    add_asset(store, yard, "SPLIT-1")
    schedule_maintenance(store, actor, "WHOLE-1", "service", moment(2), moment(6))
    first = schedule_maintenance(store, actor, "SPLIT-1", "service", moment(2), moment(4))
    schedule_maintenance(store, actor, "SPLIT-1", "paint", moment(4), moment(6))
    for code in ("WHOLE-1", "SPLIT-1"):
        for start_day, end_day in ((1, 3), (3, 5), (5, 7), (2, 6)):
            with raises_code(ConflictError, "maintenance_conflict"):
                schedule_maintenance(
                    store, actor, code, "extra", moment(start_day), moment(end_day)
                )
        # Touching either end is free on both shapes.
        schedule_maintenance(store, actor, code, "before", moment(0), moment(2))
        schedule_maintenance(store, actor, code, "after", moment(6), moment(8))
    # Cancelling one half frees exactly that half, no more.
    cancel_maintenance(store, actor, int(first["id"]))
    freed = schedule_maintenance(store, actor, "SPLIT-1", "service", moment(2), moment(4))
    assert freed["status"] == "scheduled"
    with raises_code(ConflictError, "maintenance_conflict"):
        schedule_maintenance(store, actor, "SPLIT-1", "extra", moment(3), moment(5))


def test_random_schedule_walk_matches_half_open_model(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    rng = random.Random(20260302)
    codes = ["GEN-1", "GEN-2", "SAW-1"]
    for code in codes:
        add_asset(store, yard, code)
    live: dict[str, list[tuple[datetime, datetime, int]]] = {code: [] for code in codes}
    successes = conflicts = 0
    for attempt in range(240):
        code = rng.choice(codes)
        starts = moment(hours=rng.randrange(0, 24 * 14))
        ends = starts + timedelta(hours=rng.randrange(1, 73))
        kind = rng.choice(("service", "repair", "paint", "inspection prep"))
        cost = rng.randrange(0, 90001)
        clash = any(
            starts < held_end and held_start < ends for held_start, held_end, _ in live[code]
        )
        before = snapshot(store)
        if clash:
            with raises_code(ConflictError, "maintenance_conflict"):
                schedule_maintenance(store, actor, code, kind, starts, ends, cost_cents=cost)
            assert snapshot(store) == before
            conflicts += 1
        else:
            order = schedule_maintenance(
                store, actor, code, kind, starts, ends, cost_cents=cost, note=f"job {attempt}"
            )
            assert order["asset_code"] == code
            assert order["kind"] == kind
            assert order["cost_cents"] == cost
            assert order["note"] == f"job {attempt}"
            assert order["starts_at"] == stamp(starts)
            assert order["ends_at"] == stamp(ends)
            assert order["meter_at_service"] is None
            live[code].append((starts, ends, int(order["id"])))
            successes += 1
    assert successes >= 10
    assert conflicts >= 80
    # Listing is the model, sorted by window start then id.
    expected = sorted(
        (stamp(starts), order_id) for windows in live.values() for starts, _, order_id in windows
    )
    listed = list_maintenance(store)
    assert [(str(row["starts_at"]), int(row["id"])) for row in listed] == expected
    assert audit_count(store) == successes
    for code in codes:
        own = sorted((stamp(s), oid) for s, _, oid in live[code])
        assert [
            (str(row["starts_at"]), int(row["id"]))
            for row in list_maintenance(store, asset_code=code)
        ] == own
    assert len(list_maintenance(store, status="scheduled")) == successes
    assert list_maintenance(store, status="done") == []


# ---------------------------------------------------------------------------
# Lifecycle law: a seeded random walk mirrored by an exact model
# ---------------------------------------------------------------------------


def test_random_lifecycle_walk_matches_model(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    rng = random.Random(20260303)
    codes = ["GEN-1", "GEN-2", "DRILL-1", "SAW-1"]
    # code -> [meter_hours, last_service_meter]
    meters = {code: [100 * (index + 1), 0] for index, code in enumerate(codes)}
    for code in codes:
        add_asset(store, yard, code, meter_hours=meters[code][0], service_interval_hours=250)
    # order id -> [asset code, status, cost_cents, meter_at_service, starts, ends]
    orders: dict[int, list[Any]] = {}
    mutations = 0
    counters = {"schedule": 0, "conflict": 0, "start": 0, "complete": 0, "cancel": 0, "refused": 0}

    def model_snapshot() -> tuple[Any, ...]:
        listed = sorted(orders.items(), key=lambda item: (stamp(item[1][4]), item[0]))
        model_orders = [
            (
                order_id,
                entry[0],
                "service",
                stamp(entry[4]),
                stamp(entry[5]),
                entry[1],
                entry[2],
                "",
                entry[3],
            )
            for order_id, entry in listed
        ]
        model_assets = []
        for code in sorted(codes):
            held = any(entry[0] == code and entry[1] == "in_progress" for entry in orders.values())
            model_assets.append(
                (code, "maintenance" if held else "available", meters[code][0], meters[code][1])
            )
        return (model_orders, model_assets, mutations)

    for _ in range(320):
        action = rng.choice(
            ("schedule", "schedule", "start", "complete", "complete", "cancel", "bogus")
        )
        before = snapshot(store)
        assert before == model_snapshot()
        if action == "schedule" or not orders:
            code = rng.choice(codes)
            starts = moment(days=rng.randrange(0, 21), hours=rng.randrange(0, 12))
            ends = starts + timedelta(hours=rng.randrange(6, 49))
            cost = rng.randrange(0, 50001)
            clash = any(
                entry[0] == code
                and entry[1] in ("scheduled", "in_progress")
                and starts < entry[5]
                and entry[4] < ends
                for entry in orders.values()
            )
            if clash:
                with raises_code(ConflictError, "maintenance_conflict"):
                    schedule_maintenance(
                        store, actor, code, "service", starts, ends, cost_cents=cost
                    )
                assert snapshot(store) == before
                counters["conflict"] += 1
            else:
                order = schedule_maintenance(
                    store, actor, code, "service", starts, ends, cost_cents=cost
                )
                orders[int(order["id"])] = [code, "scheduled", cost, None, starts, ends]
                mutations += 1
                counters["schedule"] += 1
            continue
        if action == "bogus":
            operation = rng.choice((start_maintenance, cancel_maintenance))
            with raises_code(NotFoundError, "maintenance_not_found"):
                operation(store, actor, 9999)
            assert snapshot(store) == before
            counters["refused"] += 1
            continue
        order_id = rng.choice(sorted(orders))
        entry = orders[order_id]
        code = str(entry[0])
        if action == "start":
            if entry[1] != "scheduled":
                with raises_code(StateError, "bad_transition"):
                    start_maintenance(store, actor, order_id)
                assert snapshot(store) == before
                counters["refused"] += 1
            else:
                start_maintenance(store, actor, order_id)
                entry[1] = "in_progress"
                mutations += 1
                counters["start"] += 1
        elif action == "cancel":
            if entry[1] not in ("scheduled", "in_progress"):
                with raises_code(StateError, "bad_transition"):
                    cancel_maintenance(store, actor, order_id)
                assert snapshot(store) == before
                counters["refused"] += 1
            else:
                cancel_maintenance(store, actor, order_id)
                entry[1] = "cancelled"
                mutations += 1
                counters["cancel"] += 1
        else:  # complete, with meter readings that sometimes regress
            cost = rng.choice((None, rng.randrange(0, 90001)))
            meter = rng.choice((None, meters[code][0] + rng.randrange(-5, 51)))
            if entry[1] not in ("scheduled", "in_progress"):
                with raises_code(StateError, "bad_transition"):
                    complete_maintenance(
                        store, actor, order_id, cost_cents=cost, meter_at_service=meter
                    )
                assert snapshot(store) == before
                counters["refused"] += 1
            elif meter is not None and meter < meters[code][0]:
                with raises_code(ValidationError, "meter_regression"):
                    complete_maintenance(
                        store, actor, order_id, cost_cents=cost, meter_at_service=meter
                    )
                assert snapshot(store) == before
                counters["refused"] += 1
            else:
                done = complete_maintenance(
                    store, actor, order_id, cost_cents=cost, meter_at_service=meter
                )
                effective = meters[code][0] if meter is None else meter
                entry[1] = "done"
                entry[2] = entry[2] if cost is None else cost
                entry[3] = effective
                meters[code][0] = max(meters[code][0], effective)
                meters[code][1] = effective
                assert done["cost_cents"] == entry[2]
                assert done["meter_at_service"] == effective
                mutations += 1
                counters["complete"] += 1
    assert snapshot(store) == model_snapshot()
    assert counters["schedule"] >= 20
    assert counters["start"] >= 5
    assert counters["complete"] >= 5
    assert counters["cancel"] >= 3
    assert counters["conflict"] + counters["refused"] >= 40
    # Done money is exactly the model's done orders; nothing else counts.
    done_total = sum(int(row["cost_cents"]) for row in list_maintenance(store, status="done"))
    assert done_total == sum(entry[2] for entry in orders.values() if entry[1] == "done")
    # Every asset's due flag is the model: 250 hours since last service.
    due = {str(row["asset_code"]): int(row["hours_remaining"]) for row in maintenance_due(store)}
    expected_due = {
        code: 250 - (meters[code][0] - meters[code][1])
        for code in codes
        if meters[code][0] - meters[code][1] >= 250
    }
    assert due == expected_due


def test_transition_matrix_and_audit_trail(store: Store, actor: str, yard: dict[str, int]) -> None:
    add_asset(store, yard, "EXC-1", meter_hours=120)
    # From scheduled every verb works; the audit trail is exact.
    done_order = schedule_maintenance(store, actor, "EXC-1", "service", moment(1), moment(2))
    start_maintenance(store, actor, int(done_order["id"]))
    assert asset_state(store, "EXC-1")[0] == "maintenance"
    complete_maintenance(store, actor, int(done_order["id"]))
    assert asset_state(store, "EXC-1")[0] == "available"
    assert audit_actions(store, "maintenance_order", int(done_order["id"])) == [
        "maintenance.schedule",
        "maintenance.start",
        "maintenance.complete",
    ]
    cancelled = schedule_maintenance(store, actor, "EXC-1", "paint", moment(3), moment(4))
    start_maintenance(store, actor, int(cancelled["id"]))
    cancel_maintenance(store, actor, int(cancelled["id"]))
    assert asset_state(store, "EXC-1")[0] == "available"
    assert audit_actions(store, "maintenance_order", int(cancelled["id"])) == [
        "maintenance.schedule",
        "maintenance.start",
        "maintenance.cancel",
    ]
    direct = schedule_maintenance(store, actor, "EXC-1", "repair", moment(5), moment(6))
    complete_maintenance(store, actor, int(direct["id"]))  # scheduled -> done, no start
    assert audit_actions(store, "maintenance_order", int(direct["id"])) == [
        "maintenance.schedule",
        "maintenance.complete",
    ]
    # Terminal orders refuse every verb, typed, leaving no trace.
    for terminal in (done_order, cancelled, direct):
        for operation in (start_maintenance, cancel_maintenance):
            before = snapshot(store)
            with raises_code(StateError, "bad_transition"):
                operation(store, actor, int(terminal["id"]))
            assert snapshot(store) == before
        before = snapshot(store)
        with raises_code(StateError, "bad_transition"):
            complete_maintenance(store, actor, int(terminal["id"]))
        assert snapshot(store) == before
    # In-progress refuses a second start but accepts the other verbs.
    running = schedule_maintenance(store, actor, "EXC-1", "service", moment(7), moment(8))
    start_maintenance(store, actor, int(running["id"]))
    before = snapshot(store)
    with raises_code(StateError, "bad_transition"):
        start_maintenance(store, actor, int(running["id"]))
    assert snapshot(store) == before
    # Unknown and hostile ids refuse typed for every verb, unrendered.
    for operation in (start_maintenance, cancel_maintenance):
        with raises_code(NotFoundError, "maintenance_not_found"):
            operation(store, actor, 4242)
    with raises_code(NotFoundError, "maintenance_not_found"):
        complete_maintenance(store, actor, 4242)
    for bad_id in (0, -1, True, 1.5, "3", 10**5000):
        for operation in (start_maintenance, cancel_maintenance):
            with raises_code(ValidationError, "bad_int") as caught:
                operation(store, actor, bad_id)  # type: ignore[arg-type]
            assert "1000" not in str(caught.value) or bad_id != 10**5000
        with raises_code(ValidationError, "bad_int"):
            complete_maintenance(store, actor, bad_id)  # type: ignore[arg-type]
    assert asset_state(store, "EXC-1")[0] == "maintenance"  # running order still holds it
