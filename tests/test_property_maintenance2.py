"""Property laws for maintenance boundaries, possession, and listing.

Companion to test_property_maintenance (blocking, lifecycle, and
transition laws), split at the meter-and-cost seam; the yard fixture,
seed helpers, and snapshot proof live there and are imported, never
restated. This half pins meter and cost boundaries, the service-due
report as a pure function of the register, physical possession
guards, hostile schedule inputs, and listing as an exact projection.
Every refusal must leave the whole snapshot untouched.
"""

# ruff: noqa: S311 -- seeded generators produce test cases, not secrets
from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone
from typing import Any

from conftest import CREATED, OffsetlessTz, raises_code, stamp
from kitward.errors import ConflictError, NotFoundError, StateError, ValidationError
from kitward.ledger import MAX_AMOUNT_CENTS
from kitward.maintenance import (
    cancel_maintenance,
    complete_maintenance,
    list_maintenance,
    maintenance_due,
    schedule_maintenance,
    start_maintenance,
)
from kitward.store import Store
from test_property_maintenance import add_asset, asset_state, moment, snapshot, yard

__all__ = ["yard"]


# ---------------------------------------------------------------------------
# Meter and cost boundaries
# ---------------------------------------------------------------------------


def test_meter_law_at_the_boundary(store: Store, actor: str, yard: dict[str, int]) -> None:
    # (current meter, reading given, accepted?) - the meter never runs
    # backwards, equality is fine, and no reading stamps the current one.
    cases = [
        (0, None, True),
        (0, 0, True),
        (500, None, True),
        (500, 500, True),
        (500, 501, True),
        (500, 499, False),
        (500, 0, False),
    ]
    for index, (current, reading, accepted) in enumerate(cases):
        code = f"M{index}"
        add_asset(
            store,
            yard,
            code,
            meter_hours=current,
            service_interval_hours=250,
            last_service_meter=max(0, current - 300),
        )
        order = schedule_maintenance(store, actor, code, "service", moment(1), moment(2))
        before = snapshot(store)
        if not accepted:
            with raises_code(ValidationError, "meter_regression"):
                complete_maintenance(store, actor, int(order["id"]), meter_at_service=reading)
            assert snapshot(store) == before
            continue
        done = complete_maintenance(store, actor, int(order["id"]), meter_at_service=reading)
        effective = current if reading is None else reading
        assert done["meter_at_service"] == effective
        assert asset_state(store, code) == ("available", max(current, effective), effective)
        # A completed service always clears the due flag for that asset.
        assert code not in {str(row["asset_code"]) for row in maintenance_due(store)}
    # Hostile readings refuse typed and move nothing.
    add_asset(store, yard, "HOSTILE-1", meter_hours=500)
    order = schedule_maintenance(store, actor, "HOSTILE-1", "service", moment(1), moment(2))
    for bad in (-1, True, 1.5, "500", 10**5000):
        before = snapshot(store)
        with raises_code(ValidationError, "bad_int"):
            complete_maintenance(store, actor, int(order["id"]), meter_at_service=bad)  # type: ignore[arg-type]
        assert snapshot(store) == before


def test_cost_law_at_the_boundary(store: Store, actor: str, yard: dict[str, int]) -> None:
    add_asset(store, yard, "EXC-1", meter_hours=120)
    # Zero and the storable maximum are exact; one cent past refuses.
    free = schedule_maintenance(
        store, actor, "EXC-1", "service", moment(1), moment(2), cost_cents=0
    )
    assert complete_maintenance(store, actor, int(free["id"]))["cost_cents"] == 0
    dear = schedule_maintenance(
        store, actor, "EXC-1", "rebuild", moment(3), moment(4), cost_cents=MAX_AMOUNT_CENTS
    )
    assert complete_maintenance(store, actor, int(dear["id"]))["cost_cents"] == MAX_AMOUNT_CENTS
    quoted = schedule_maintenance(
        store, actor, "EXC-1", "service", moment(5), moment(6), cost_cents=40000
    )
    # No override keeps the quote; an override replaces it exactly.
    assert complete_maintenance(store, actor, int(quoted["id"]), cost_cents=0)["cost_cents"] == 0
    for bad in (-1, MAX_AMOUNT_CENTS + 1, True, 1.5, "100", 10**5000, -(10**5000)):
        before = snapshot(store)
        with raises_code(ValidationError, "bad_money"):
            schedule_maintenance(
                store,
                actor,
                "EXC-1",
                "service",
                moment(7),
                moment(8),
                cost_cents=bad,  # type: ignore[arg-type]
            )
        assert snapshot(store) == before
    pending = schedule_maintenance(store, actor, "EXC-1", "service", moment(7), moment(8))
    for bad in (-1, MAX_AMOUNT_CENTS + 1, True, 1.5, "100", 10**5000):
        before = snapshot(store)
        with raises_code(ValidationError, "bad_money"):
            complete_maintenance(store, actor, int(pending["id"]), cost_cents=bad)  # type: ignore[arg-type]
        assert snapshot(store) == before
    assert (
        complete_maintenance(store, actor, int(pending["id"]), cost_cents=MAX_AMOUNT_CENTS)[
            "cost_cents"
        ]
        == MAX_AMOUNT_CENTS
    )


# ---------------------------------------------------------------------------
# Service-due report as a pure function of the register
# ---------------------------------------------------------------------------


def test_due_report_matches_register_model(store: Store, actor: str, yard: dict[str, int]) -> None:
    rng = random.Random(20260304)
    register: dict[str, tuple[str, int, int | None, int, str]] = {}
    # Boundary sweep around a 250-hour interval, last serviced at 100.
    for since in (248, 249, 250, 251, 252):
        code = f"EDGE-{since}"
        add_asset(
            store,
            yard,
            code,
            meter_hours=100 + since,
            service_interval_hours=250,
            last_service_meter=100,
        )
        register[code] = ("available", 100 + since, 250, 100, "NORTH")
    for index in range(40):
        code = f"FLEET-{index:02d}"
        status = rng.choice(("available", "available", "maintenance", "retired", "lost"))
        interval = rng.choice((None, 100, 250, 500))
        last = rng.randrange(0, 400)
        meter = last + rng.randrange(0, 900)
        depot = rng.choice(("north", "south"))
        add_asset(
            store,
            yard,
            code,
            status=status,
            meter_hours=meter,
            service_interval_hours=interval,
            last_service_meter=last,
            depot=depot,
        )
        register[code] = (status, meter, interval, last, depot.upper())
    expected = []
    for code, (status, meter, interval, last, depot) in register.items():
        if interval is None or status in ("retired", "lost"):
            continue
        since = meter - last
        if since >= interval:
            expected.append((interval - since, code, status, meter, interval, last, depot))
    expected.sort()
    due = maintenance_due(store)
    assert [
        (
            int(row["hours_remaining"]),
            str(row["asset_code"]),
            str(row["status"]),
            int(row["meter_hours"]),
            int(row["service_interval_hours"]),
            int(row["last_service_meter"]),
            str(row["depot_code"]),
        )
        for row in due
    ] == expected
    assert all(
        int(row["hours_since_service"]) == row["meter_hours"] - row["last_service_meter"]
        for row in due
    )
    assert len(due) >= 5
    # Servicing the most overdue asset removes exactly that row; the
    # rest of the report is unchanged and still ordered.
    if due:
        worst = str(due[0]["asset_code"])
        if register[worst][0] == "maintenance":
            store.connection.execute(
                "UPDATE assets SET status = 'available' WHERE code = ?", (worst,)
            )
        order = schedule_maintenance(store, actor, worst, "service", moment(1), moment(2))
        complete_maintenance(store, actor, int(order["id"]))
        remaining = maintenance_due(store)
        assert [str(row["asset_code"]) for row in remaining] == [
            str(row["asset_code"]) for row in due[1:]
        ]
    # The report itself writes nothing.
    before = snapshot(store)
    maintenance_due(store)
    assert snapshot(store) == before


# ---------------------------------------------------------------------------
# Physical possession: scheduling ahead is fine, working absent is not
# ---------------------------------------------------------------------------


def send_out(store: Store, yard: dict[str, int], asset_id: int) -> int:
    reservation = store.connection.execute(
        "INSERT INTO reservations(customer_id, starts_at, ends_at, status, created_at) "
        "VALUES (?, ?, ?, 'fulfilled', ?)",
        (yard["customer"], stamp(moment(0)), stamp(moment(3)), CREATED),
    )
    reservation_id = int(reservation.lastrowid or 0)
    store.connection.execute(
        "INSERT INTO reservation_lines(reservation_id, asset_id, daily_rate_cents, "
        "deposit_cents) VALUES (?, ?, 10000, 50000)",
        (reservation_id, asset_id),
    )
    rental = store.connection.execute(
        "INSERT INTO rentals(reservation_id, checked_out_at, due_at, status, created_at) "
        "VALUES (?, ?, ?, 'out', ?)",
        (reservation_id, stamp(moment(0)), stamp(moment(3)), CREATED),
    )
    store.connection.commit()
    return int(rental.lastrowid or 0)


def send_in_transit(store: Store, asset_id: int) -> int:
    transfer = store.connection.execute(
        "INSERT INTO transfers(asset_id, from_depot_id, to_depot_id, starts_at, "
        "ends_at, status, created_at) VALUES (?, 1, 2, ?, ?, 'in_transit', ?)",
        (asset_id, stamp(moment(0)), stamp(moment(1)), CREATED),
    )
    store.connection.commit()
    return int(transfer.lastrowid or 0)


def test_possession_guards_and_release(store: Store, actor: str, yard: dict[str, int]) -> None:
    out_id = add_asset(store, yard, "OUT-1", meter_hours=120)
    transit_id = add_asset(store, yard, "ROAD-1", meter_hours=120)
    # Scheduling a future window while absent is allowed for both.
    rental_id = send_out(store, yard, out_id)
    transfer_id = send_in_transit(store, transit_id)
    out_order = schedule_maintenance(store, actor, "OUT-1", "service", moment(5), moment(6))
    road_order = schedule_maintenance(store, actor, "ROAD-1", "service", moment(5), moment(6))
    for order, code in ((out_order, "asset_out_on_rental"), (road_order, "asset_in_transit")):
        before = snapshot(store)
        with raises_code(StateError, code):
            start_maintenance(store, actor, int(order["id"]))
        assert snapshot(store) == before
        with raises_code(StateError, code):
            complete_maintenance(store, actor, int(order["id"]), meter_at_service=200)
        assert snapshot(store) == before
    # Cancelling while absent is always allowed and frees the window.
    cancel_maintenance(store, actor, int(road_order["id"]))
    again = schedule_maintenance(store, actor, "ROAD-1", "service", moment(5), moment(6))
    # Once the asset is back, the same orders start and complete.
    store.connection.execute(
        "UPDATE rentals SET status = 'returned', returned_at = ? WHERE id = ?",
        (stamp(moment(3)), rental_id),
    )
    store.connection.execute(
        "UPDATE transfers SET status = 'received' WHERE id = ?", (transfer_id,)
    )
    store.connection.commit()
    start_maintenance(store, actor, int(out_order["id"]))
    assert asset_state(store, "OUT-1")[0] == "maintenance"
    complete_maintenance(store, actor, int(out_order["id"]), meter_at_service=200)
    assert asset_state(store, "OUT-1") == ("available", 200, 200)
    complete_maintenance(store, actor, int(again["id"]))
    assert asset_state(store, "ROAD-1") == ("available", 120, 120)
    # An in-progress order whose asset is then sent out cannot complete
    # until it returns; the asset stays held by the workshop meanwhile.
    held = schedule_maintenance(store, actor, "OUT-1", "repair", moment(7), moment(8))
    start_maintenance(store, actor, int(held["id"]))
    second_rental = send_out(store, yard, out_id)
    before = snapshot(store)
    with raises_code(StateError, "asset_out_on_rental"):
        complete_maintenance(store, actor, int(held["id"]))
    assert snapshot(store) == before
    assert asset_state(store, "OUT-1")[0] == "maintenance"
    store.connection.execute(
        "UPDATE rentals SET status = 'returned', returned_at = ? WHERE id = ?",
        (stamp(moment(3)), second_rental),
    )
    store.connection.commit()
    complete_maintenance(store, actor, int(held["id"]))
    assert asset_state(store, "OUT-1")[0] == "available"


# ---------------------------------------------------------------------------
# Instants, text, and hostile schedule inputs
# ---------------------------------------------------------------------------


def test_offset_equivalence_and_touching_across_zones(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    # The same window written in five offsets stores one UTC window.
    offsets = (14, 2, 0, -5, -12)
    for index, offset in enumerate(offsets):
        code = f"ZONE-{index}"
        add_asset(store, yard, code)
        zone = timezone(timedelta(hours=offset))
        order = schedule_maintenance(
            store,
            actor,
            code,
            "service",
            moment(2).astimezone(zone),
            moment(4).astimezone(zone),
        )
        assert order["starts_at"] == stamp(moment(2))
        assert order["ends_at"] == stamp(moment(4))
    # Touching windows in mixed offsets both schedule on one asset.
    add_asset(store, yard, "MIXED-1")
    east = timezone(timedelta(hours=14))
    west = timezone(timedelta(hours=-12))
    schedule_maintenance(
        store, actor, "MIXED-1", "service", moment(2).astimezone(east), moment(4).astimezone(east)
    )
    touching = schedule_maintenance(
        store, actor, "MIXED-1", "paint", moment(4).astimezone(west), moment(6).astimezone(west)
    )
    assert touching["starts_at"] == stamp(moment(4))
    # One second of overlap across zones is still a conflict.
    with raises_code(ConflictError, "maintenance_conflict"):
        schedule_maintenance(
            store,
            actor,
            "MIXED-1",
            "extra",
            moment(4, seconds=-1).astimezone(west),
            moment(5).astimezone(west),
        )


def test_hostile_schedule_inputs_refuse_without_trace(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    add_asset(store, yard, "EXC-1", meter_hours=120)
    add_asset(store, yard, "OLD-1", status="retired")
    add_asset(store, yard, "GONE-1", status="lost")
    naive = datetime(2026, 3, 4, 9, 0)
    attempts: list[tuple[dict[str, Any], type[Exception], str]] = [
        ({"starts_at": naive}, ValidationError, "bad_time"),
        ({"ends_at": naive}, ValidationError, "bad_time"),
        ({"starts_at": moment(2) + timedelta(microseconds=1)}, ValidationError, "bad_time"),
        ({"ends_at": moment(4) + timedelta(microseconds=500)}, ValidationError, "bad_time"),
        (
            {"starts_at": datetime(2026, 3, 4, 9, tzinfo=OffsetlessTz())},
            ValidationError,
            "bad_time",
        ),
        ({"starts_at": "2026-03-04T09:00:00Z"}, ValidationError, "bad_time"),
        ({"starts_at": 20260304}, ValidationError, "bad_time"),
        ({"starts_at": moment(4), "ends_at": moment(4)}, ValidationError, "bad_window"),
        ({"starts_at": moment(5), "ends_at": moment(4)}, ValidationError, "bad_window"),
        ({"kind": "  "}, ValidationError, "blank"),
        ({"kind": None}, ValidationError, "blank"),
        ({"kind": "x" * 81}, ValidationError, "too_long"),
        ({"note": 42}, ValidationError, "bad_text"),
        ({"note": "x" * 501}, ValidationError, "too_long"),
        ({"actor": " "}, ValidationError, "blank"),
        ({"asset_code": "NOPE"}, NotFoundError, "asset_not_found"),
        ({"asset_code": "bad code!"}, ValidationError, "bad_code"),
        ({"asset_code": "OLD-1"}, StateError, "asset_retired"),
        ({"asset_code": "GONE-1"}, StateError, "asset_lost"),
    ]
    for overrides, error, code in attempts:
        call: dict[str, Any] = {
            "actor": actor,
            "asset_code": "EXC-1",
            "kind": "service",
            "starts_at": moment(2),
            "ends_at": moment(4),
        }
        call.update(overrides)
        before = snapshot(store)
        with raises_code(error, code):
            schedule_maintenance(store, **call)
        assert snapshot(store) == before
    # Text is stored stripped, at the exact length limits.
    order = schedule_maintenance(
        store,
        actor,
        "EXC-1",
        "  " + "k" * 80 + "  ",
        moment(2),
        moment(4),
        note="  " + "n" * 500 + "  ",
    )
    assert order["kind"] == "k" * 80
    assert order["note"] == "n" * 500


def test_retired_or_lost_meanwhile_blocks_start_not_cancel(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    add_asset(store, yard, "EXC-1", meter_hours=120)
    for status in ("retired", "lost"):
        order = schedule_maintenance(store, actor, "EXC-1", "service", moment(2), moment(4))
        store.connection.execute("UPDATE assets SET status = ? WHERE code = 'EXC-1'", (status,))
        store.connection.commit()
        before = snapshot(store)
        with raises_code(StateError, f"asset_{status}"):
            start_maintenance(store, actor, int(order["id"]))
        assert snapshot(store) == before
        # Cancelling is still allowed, and never resurrects the asset.
        cancel_maintenance(store, actor, int(order["id"]))
        assert asset_state(store, "EXC-1")[0] == status
        store.connection.execute("UPDATE assets SET status = 'available' WHERE code = 'EXC-1'")
        store.connection.commit()


# ---------------------------------------------------------------------------
# Listing as an exact projection
# ---------------------------------------------------------------------------


def test_listing_filters_order_and_read_only(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    rng = random.Random(20260305)
    codes = ["GEN-1", "GEN-2", "SAW-1"]
    for code in codes:
        add_asset(store, yard, code)
    model: list[tuple[str, int, str, str]] = []  # starts, id, asset, status
    for index in range(60):
        code = codes[index % len(codes)]
        starts = moment(days=index // len(codes))
        order = schedule_maintenance(
            store, actor, code, "service", starts, starts + timedelta(hours=6)
        )
        status = "scheduled"
        fate = rng.choice(("leave", "start", "complete", "cancel"))
        if fate == "start":
            start_maintenance(store, actor, int(order["id"]))
            status = "in_progress"
        elif fate == "complete":
            complete_maintenance(store, actor, int(order["id"]))
            status = "done"
        elif fate == "cancel":
            cancel_maintenance(store, actor, int(order["id"]))
            status = "cancelled"
        model.append((stamp(starts), int(order["id"]), code, status))
    model.sort()
    before = snapshot(store)
    assert [(str(r["starts_at"]), int(r["id"])) for r in list_maintenance(store)] == [
        (starts, order_id) for starts, order_id, _, _ in model
    ]
    for code in codes:
        assert [int(r["id"]) for r in list_maintenance(store, asset_code=code)] == [
            order_id for _, order_id, asset, _ in model if asset == code
        ]
    for status in ("scheduled", "in_progress", "done", "cancelled"):
        assert [int(r["id"]) for r in list_maintenance(store, status=status)] == [
            order_id for _, order_id, _, held in model if held == status
        ]
        for code in codes:
            assert [
                int(r["id"]) for r in list_maintenance(store, asset_code=code, status=status)
            ] == [
                order_id for _, order_id, asset, held in model if asset == code and held == status
            ]
    assert {status for _, _, _, status in model} == {
        "scheduled",
        "in_progress",
        "done",
        "cancelled",
    }
    with raises_code(NotFoundError, "asset_not_found"):
        list_maintenance(store, asset_code="NOPE")
    for bad_status in ("pending", "", "DONE", 10**5000, "x" * 10000):
        with raises_code(ValidationError, "bad_choice") as caught:
            list_maintenance(store, status=bad_status)  # type: ignore[arg-type]
        assert "xxxx" not in str(caught.value)
    assert snapshot(store) == before
