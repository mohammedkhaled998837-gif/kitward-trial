"""Upkeep: maintenance windows, lifecycle and service-due maths.

Inspection and transfer suites live in test_inspections.py and
test_transfers.py; they import the yard fixture and seed helpers from
here. Rows other modules own (depots, assets, bookings, rentals) are
seeded with direct SQL so these tests exercise upkeep rules in isolation.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from conftest import CREATED, insert_asset, insert_category, insert_depot
from kitward.errors import ConflictError, NotFoundError, StateError, ValidationError
from kitward.inspections import record_inspection
from kitward.maintenance import (
    cancel_maintenance,
    complete_maintenance,
    list_maintenance,
    maintenance_due,
    schedule_maintenance,
    start_maintenance,
)
from kitward.store import Store
from kitward.transfers import cancel_transfer, dispatch_transfer, plan_transfer

UTC = timezone.utc
NOW = CREATED


def at(day: int, hour: int = 9) -> datetime:
    return datetime(2026, 1, day, hour, tzinfo=UTC)


def seed_depot(store: Store, code: str, *, active: int = 1) -> int:
    return insert_depot(store, code, active=active)


def seed_category(store: Store) -> int:
    return insert_category(store, "GEN", name="General")


def seed_asset(
    store: Store,
    code: str,
    depot_id: int,
    category_id: int,
    *,
    status: str = "available",
    meter_hours: int = 0,
    service_interval_hours: int | None = None,
    last_service_meter: int = 0,
) -> int:
    return insert_asset(
        store,
        code,
        depot_id,
        category_id,
        status=status,
        meter_hours=meter_hours,
        service_interval_hours=service_interval_hours,
        last_service_meter=last_service_meter,
    )


def seed_booking(
    store: Store,
    asset_id: int,
    starts_at: datetime,
    ends_at: datetime,
    *,
    status: str = "confirmed",
) -> int:
    customer = store.connection.execute(
        "INSERT INTO customers(code, name, created_at) VALUES (?, 'Customer', ?)",
        (f"C{asset_id}-{status}-{starts_at.day}", NOW),
    )
    reservation = store.connection.execute(
        "INSERT INTO reservations(customer_id, starts_at, ends_at, status, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (
            int(customer.lastrowid or 0),
            starts_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
            ends_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
            status,
            NOW,
        ),
    )
    reservation_id = int(reservation.lastrowid or 0)
    store.connection.execute(
        "INSERT INTO reservation_lines(reservation_id, asset_id, daily_rate_cents, "
        "deposit_cents) VALUES (?, ?, 10000, 50000)",
        (reservation_id, asset_id),
    )
    return reservation_id


def seed_rental(store: Store, reservation_id: int) -> int:
    cursor = store.connection.execute(
        "INSERT INTO rentals(reservation_id, checked_out_at, due_at, status, created_at) "
        "VALUES (?, ?, ?, 'returned', ?)",
        (reservation_id, NOW, "2026-01-03T09:00:00Z", NOW),
    )
    return int(cursor.lastrowid or 0)


def asset_row(store: Store, code: str) -> dict[str, object]:
    row = store.fetch_one("SELECT * FROM assets WHERE code = ?", (code,))
    assert row is not None
    return row


@pytest.fixture()
def yard(store: Store) -> dict[str, int]:
    north = seed_depot(store, "NORTH")
    south = seed_depot(store, "SOUTH")
    closed = seed_depot(store, "CLOSED", active=0)
    category = seed_category(store)
    excavator = seed_asset(store, "EXC-1", north, category, meter_hours=120)
    generator = seed_asset(store, "GEN-1", north, category)
    return {
        "north": north,
        "south": south,
        "closed": closed,
        "category": category,
        "excavator": excavator,
        "generator": generator,
    }


# ---------------------------------------------------------------------------
# Scheduling maintenance
# ---------------------------------------------------------------------------


def test_schedule_maintenance_happy_path(store: Store, actor: str, yard: dict[str, int]) -> None:
    order = schedule_maintenance(
        store,
        actor,
        "EXC-1",
        "hydraulic service",
        at(5),
        at(6),
        cost_cents=45000,
        note="replace filters",
    )
    assert order["asset_code"] == "EXC-1"
    assert order["kind"] == "hydraulic service"
    assert order["starts_at"] == "2026-01-05T09:00:00Z"
    assert order["ends_at"] == "2026-01-06T09:00:00Z"
    assert order["status"] == "scheduled"
    assert order["cost_cents"] == 45000
    assert order["meter_at_service"] is None
    assert order["note"] == "replace filters"
    # Scheduling alone does not take the asset off hire.
    assert asset_row(store, "EXC-1")["status"] == "available"
    audit = store.fetch_all(
        "SELECT * FROM audit_log WHERE entity = 'maintenance_order' AND entity_id = ?",
        (order["id"],),
    )
    assert [row["action"] for row in audit] == ["maintenance.schedule"]
    assert audit[0]["actor"] == actor


def test_schedule_unknown_asset(store: Store, actor: str, yard: dict[str, int]) -> None:
    with pytest.raises(NotFoundError) as caught:
        schedule_maintenance(store, actor, "NOPE", "service", at(5), at(6))
    assert caught.value.code == "asset_not_found"


@pytest.mark.parametrize("status", ["retired", "lost"])
def test_schedule_refuses_retired_and_lost(
    store: Store, actor: str, yard: dict[str, int], status: str
) -> None:
    seed_asset(store, "OLD-1", yard["north"], yard["category"], status=status)
    with pytest.raises(StateError) as caught:
        schedule_maintenance(store, actor, "OLD-1", "service", at(5), at(6))
    assert caught.value.code == f"asset_{status}"


def test_schedule_validation(store: Store, actor: str, yard: dict[str, int]) -> None:
    with pytest.raises(ValidationError) as caught:
        schedule_maintenance(store, actor, "EXC-1", "service", at(6), at(6))
    assert caught.value.code == "bad_window"
    with pytest.raises(ValidationError) as caught:
        schedule_maintenance(store, actor, "EXC-1", "service", at(7), at(6))
    assert caught.value.code == "bad_window"
    naive = datetime(2026, 1, 5, 9)
    with pytest.raises(ValidationError) as caught:
        schedule_maintenance(store, actor, "EXC-1", "service", naive, at(6))
    assert caught.value.code == "bad_time"
    with pytest.raises(ValidationError) as caught:
        schedule_maintenance(store, actor, "EXC-1", "  ", at(5), at(6))
    assert caught.value.code == "blank"
    with pytest.raises(ValidationError) as caught:
        schedule_maintenance(store, actor, "EXC-1", "service", at(5), at(6), cost_cents=-1)
    assert caught.value.code == "bad_money"
    with pytest.raises(ValidationError) as caught:
        schedule_maintenance(store, " ", "EXC-1", "service", at(5), at(6))
    assert caught.value.code == "blank"


@pytest.mark.parametrize("status", ["confirmed", "fulfilled"])
def test_schedule_conflicts_with_live_booking(
    store: Store, actor: str, yard: dict[str, int], status: str
) -> None:
    seed_booking(store, yard["excavator"], at(5), at(8), status=status)
    with pytest.raises(ConflictError) as caught:
        schedule_maintenance(store, actor, "EXC-1", "service", at(7), at(9))
    assert caught.value.code == "maintenance_conflict"


@pytest.mark.parametrize("status", ["draft", "cancelled", "expired"])
def test_schedule_ignores_dead_booking(
    store: Store, actor: str, yard: dict[str, int], status: str
) -> None:
    seed_booking(store, yard["excavator"], at(5), at(8), status=status)
    order = schedule_maintenance(store, actor, "EXC-1", "service", at(6), at(7))
    assert order["status"] == "scheduled"


def test_schedule_touching_booking_window_is_free(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    seed_booking(store, yard["excavator"], at(5), at(7))
    # Maintenance starts exactly when the booking ends, and vice versa.
    after = schedule_maintenance(store, actor, "EXC-1", "service", at(7), at(8))
    before = schedule_maintenance(store, actor, "EXC-1", "inspection prep", at(4), at(5))
    assert after["status"] == before["status"] == "scheduled"


def test_schedule_conflicts_with_other_maintenance(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    first = schedule_maintenance(store, actor, "EXC-1", "service", at(5), at(7))
    with pytest.raises(ConflictError) as caught:
        schedule_maintenance(store, actor, "EXC-1", "paint", at(6), at(8))
    assert caught.value.code == "maintenance_conflict"
    # In-progress orders block too.
    start_maintenance(store, actor, int(first["id"]))
    with pytest.raises(ConflictError) as caught:
        schedule_maintenance(store, actor, "EXC-1", "paint", at(6, 12), at(8))
    assert caught.value.code == "maintenance_conflict"
    # Once done, the window is free again.
    complete_maintenance(store, actor, int(first["id"]))
    freed = schedule_maintenance(store, actor, "EXC-1", "paint", at(6), at(8))
    assert freed["status"] == "scheduled"


def test_schedule_conflicts_with_transfer(store: Store, actor: str, yard: dict[str, int]) -> None:
    transfer = plan_transfer(store, actor, "EXC-1", "SOUTH", at(5), at(6))
    with pytest.raises(ConflictError) as caught:
        schedule_maintenance(store, actor, "EXC-1", "service", at(5, 12), at(7))
    assert caught.value.code == "maintenance_conflict"
    dispatch_transfer(store, actor, int(transfer["id"]))
    with pytest.raises(ConflictError):
        schedule_maintenance(store, actor, "EXC-1", "service", at(5, 12), at(7))
    cancel_transfer(store, actor, int(transfer["id"]))
    order = schedule_maintenance(store, actor, "EXC-1", "service", at(5, 12), at(7))
    assert order["status"] == "scheduled"


def test_schedule_other_asset_booking_does_not_block(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    seed_booking(store, yard["generator"], at(5), at(8))
    order = schedule_maintenance(store, actor, "EXC-1", "service", at(6), at(7))
    assert order["status"] == "scheduled"


def test_schedule_with_offset_input_stores_utc(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    cairo = timezone(timedelta(hours=2))
    order = schedule_maintenance(
        store,
        actor,
        "EXC-1",
        "service",
        datetime(2026, 1, 5, 11, tzinfo=cairo),
        datetime(2026, 1, 5, 13, tzinfo=cairo),
    )
    assert order["starts_at"] == "2026-01-05T09:00:00Z"
    assert order["ends_at"] == "2026-01-05T11:00:00Z"


# ---------------------------------------------------------------------------
# Maintenance lifecycle
# ---------------------------------------------------------------------------


def test_start_maintenance_takes_asset_off_hire(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    order = schedule_maintenance(store, actor, "EXC-1", "service", at(5), at(6))
    started = start_maintenance(store, actor, int(order["id"]))
    assert started["status"] == "in_progress"
    assert asset_row(store, "EXC-1")["status"] == "maintenance"


def test_start_maintenance_bad_transitions(store: Store, actor: str, yard: dict[str, int]) -> None:
    order = schedule_maintenance(store, actor, "EXC-1", "service", at(5), at(6))
    start_maintenance(store, actor, int(order["id"]))
    with pytest.raises(StateError) as caught:
        start_maintenance(store, actor, int(order["id"]))
    assert caught.value.code == "bad_transition"
    complete_maintenance(store, actor, int(order["id"]))
    with pytest.raises(StateError):
        start_maintenance(store, actor, int(order["id"]))
    other = schedule_maintenance(store, actor, "EXC-1", "paint", at(8), at(9))
    cancel_maintenance(store, actor, int(other["id"]))
    with pytest.raises(StateError):
        start_maintenance(store, actor, int(other["id"]))
    with pytest.raises(NotFoundError) as caught:
        start_maintenance(store, actor, 9999)
    assert caught.value.code == "maintenance_not_found"


def test_start_maintenance_asset_retired_meanwhile(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    order = schedule_maintenance(store, actor, "EXC-1", "service", at(5), at(6))
    store.connection.execute("UPDATE assets SET status = 'retired' WHERE code = 'EXC-1'")
    with pytest.raises(StateError) as caught:
        start_maintenance(store, actor, int(order["id"]))
    assert caught.value.code == "asset_retired"
    assert list_maintenance(store)[0]["status"] == "scheduled"
    assert asset_row(store, "EXC-1")["status"] == "retired"


def test_maintenance_absurd_digit_counts_refused_typed(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    huge = 10**5000
    order = schedule_maintenance(store, actor, "EXC-1", "service", at(5), at(6))
    for operation in (start_maintenance, cancel_maintenance):
        with pytest.raises(ValidationError) as caught:
            operation(store, actor, huge)
        assert caught.value.code == "bad_int"
    with pytest.raises(ValidationError) as caught:
        complete_maintenance(store, actor, int(order["id"]), meter_at_service=huge)
    assert caught.value.code == "bad_int"
    with pytest.raises(ValidationError) as caught:
        schedule_maintenance(store, actor, "EXC-1", "service", at(7), at(8), cost_cents=-huge)
    assert caught.value.code == "bad_money"
    with pytest.raises(ValidationError) as caught:
        complete_maintenance(store, actor, int(order["id"]), cost_cents=-huge)
    assert caught.value.code == "bad_money"
    assert list_maintenance(store)[0]["status"] == "scheduled"


def test_complete_maintenance_full_cycle(store: Store, actor: str, yard: dict[str, int]) -> None:
    order = schedule_maintenance(store, actor, "EXC-1", "service", at(5), at(6), cost_cents=40000)
    start_maintenance(store, actor, int(order["id"]))
    done = complete_maintenance(
        store, actor, int(order["id"]), cost_cents=47500, meter_at_service=150
    )
    assert done["status"] == "done"
    assert done["cost_cents"] == 47500
    assert done["meter_at_service"] == 150
    asset = asset_row(store, "EXC-1")
    assert asset["status"] == "available"
    assert asset["meter_hours"] == 150  # raised to the service reading
    assert asset["last_service_meter"] == 150


def test_complete_from_scheduled_stamps_current_meter(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    order = schedule_maintenance(store, actor, "EXC-1", "service", at(5), at(6), cost_cents=40000)
    done = complete_maintenance(store, actor, int(order["id"]))
    assert done["status"] == "done"
    assert done["cost_cents"] == 40000  # quoted cost kept when none given
    assert done["meter_at_service"] == 120  # the asset's current reading
    asset = asset_row(store, "EXC-1")
    assert asset["status"] == "available"
    assert asset["meter_hours"] == 120
    assert asset["last_service_meter"] == 120


def test_complete_meter_equal_to_current_is_allowed(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    order = schedule_maintenance(store, actor, "EXC-1", "service", at(5), at(6))
    done = complete_maintenance(store, actor, int(order["id"]), meter_at_service=120)
    assert done["meter_at_service"] == 120
    assert asset_row(store, "EXC-1")["meter_hours"] == 120


def test_complete_meter_regression_refused(store: Store, actor: str, yard: dict[str, int]) -> None:
    order = schedule_maintenance(store, actor, "EXC-1", "service", at(5), at(6))
    start_maintenance(store, actor, int(order["id"]))
    with pytest.raises(ValidationError) as caught:
        complete_maintenance(store, actor, int(order["id"]), meter_at_service=119)
    assert caught.value.code == "meter_regression"
    # Nothing moved: order still in progress, asset still off hire.
    assert list_maintenance(store)[0]["status"] == "in_progress"
    asset = asset_row(store, "EXC-1")
    assert asset["status"] == "maintenance"
    assert asset["last_service_meter"] == 0


def test_complete_bad_inputs_and_transitions(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    order = schedule_maintenance(store, actor, "EXC-1", "service", at(5), at(6))
    with pytest.raises(ValidationError) as caught:
        complete_maintenance(store, actor, int(order["id"]), cost_cents=-5)
    assert caught.value.code == "bad_money"
    with pytest.raises(ValidationError) as caught:
        complete_maintenance(store, actor, int(order["id"]), meter_at_service=-1)
    assert caught.value.code == "bad_int"
    complete_maintenance(store, actor, int(order["id"]))
    with pytest.raises(StateError) as caught:
        complete_maintenance(store, actor, int(order["id"]))
    assert caught.value.code == "bad_transition"
    other = schedule_maintenance(store, actor, "EXC-1", "paint", at(8), at(9))
    cancel_maintenance(store, actor, int(other["id"]))
    with pytest.raises(StateError):
        complete_maintenance(store, actor, int(other["id"]))
    with pytest.raises(NotFoundError) as caught:
        complete_maintenance(store, actor, 9999)
    assert caught.value.code == "maintenance_not_found"


def test_complete_keeps_asset_off_hire_while_another_order_runs(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    first = schedule_maintenance(store, actor, "EXC-1", "service", at(5), at(6))
    second = schedule_maintenance(store, actor, "EXC-1", "paint", at(7), at(8))
    start_maintenance(store, actor, int(first["id"]))
    start_maintenance(store, actor, int(second["id"]))
    complete_maintenance(store, actor, int(first["id"]))
    assert asset_row(store, "EXC-1")["status"] == "maintenance"
    complete_maintenance(store, actor, int(second["id"]))
    assert asset_row(store, "EXC-1")["status"] == "available"


def test_cancel_scheduled_maintenance(store: Store, actor: str, yard: dict[str, int]) -> None:
    order = schedule_maintenance(store, actor, "EXC-1", "service", at(5), at(6))
    cancelled = cancel_maintenance(store, actor, int(order["id"]))
    assert cancelled["status"] == "cancelled"
    assert asset_row(store, "EXC-1")["status"] == "available"
    # The freed window can be rebooked.
    again = schedule_maintenance(store, actor, "EXC-1", "service", at(5), at(6))
    assert again["status"] == "scheduled"


def test_cancel_in_progress_maintenance_frees_asset(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    order = schedule_maintenance(store, actor, "EXC-1", "service", at(5), at(6))
    start_maintenance(store, actor, int(order["id"]))
    assert asset_row(store, "EXC-1")["status"] == "maintenance"
    cancel_maintenance(store, actor, int(order["id"]))
    assert asset_row(store, "EXC-1")["status"] == "available"


def test_cancel_one_of_two_running_orders_keeps_asset_off_hire(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    first = schedule_maintenance(store, actor, "EXC-1", "service", at(5), at(6))
    second = schedule_maintenance(store, actor, "EXC-1", "paint", at(7), at(8))
    start_maintenance(store, actor, int(first["id"]))
    start_maintenance(store, actor, int(second["id"]))
    cancel_maintenance(store, actor, int(first["id"]))
    assert asset_row(store, "EXC-1")["status"] == "maintenance"
    cancel_maintenance(store, actor, int(second["id"]))
    assert asset_row(store, "EXC-1")["status"] == "available"


def test_cancel_scheduled_order_does_not_clear_inspection_hold(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    record_inspection(store, actor, "EXC-1", "fail", note="cracked boom")
    assert asset_row(store, "EXC-1")["status"] == "maintenance"
    order = schedule_maintenance(store, actor, "EXC-1", "repair", at(5), at(6))
    cancel_maintenance(store, actor, int(order["id"]))
    # The asset is held by the failed inspection, not by this order.
    assert asset_row(store, "EXC-1")["status"] == "maintenance"


def test_cancel_bad_transitions(store: Store, actor: str, yard: dict[str, int]) -> None:
    order = schedule_maintenance(store, actor, "EXC-1", "service", at(5), at(6))
    complete_maintenance(store, actor, int(order["id"]))
    with pytest.raises(StateError) as caught:
        cancel_maintenance(store, actor, int(order["id"]))
    assert caught.value.code == "bad_transition"
    with pytest.raises(NotFoundError) as caught:
        cancel_maintenance(store, actor, 9999)
    assert caught.value.code == "maintenance_not_found"


def test_list_maintenance_filters_and_order(store: Store, actor: str, yard: dict[str, int]) -> None:
    late = schedule_maintenance(store, actor, "EXC-1", "paint", at(10), at(11))
    early = schedule_maintenance(store, actor, "EXC-1", "service", at(5), at(6))
    other = schedule_maintenance(store, actor, "GEN-1", "service", at(6), at(7))
    start_maintenance(store, actor, int(early["id"]))

    everything = list_maintenance(store)
    assert [row["id"] for row in everything] == [early["id"], other["id"], late["id"]]
    assert [row["id"] for row in list_maintenance(store, asset_code="EXC-1")] == [
        early["id"],
        late["id"],
    ]
    assert [row["id"] for row in list_maintenance(store, status="in_progress")] == [early["id"]]
    assert list_maintenance(store, asset_code="GEN-1", status="in_progress") == []
    with pytest.raises(NotFoundError) as caught:
        list_maintenance(store, asset_code="NOPE")
    assert caught.value.code == "asset_not_found"
    with pytest.raises(ValidationError) as caught:
        list_maintenance(store, status="pending")
    assert caught.value.code == "bad_choice"


# ---------------------------------------------------------------------------
# Maintenance due
# ---------------------------------------------------------------------------


def test_maintenance_due_empty_when_nothing_due(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    assert maintenance_due(store) == []


def test_maintenance_due_boundary_and_overdue_maths(store: Store, yard: dict[str, int]) -> None:
    # Exactly at the interval: due, zero hours remaining.
    seed_asset(
        store,
        "DUE-EXACT",
        yard["north"],
        yard["category"],
        meter_hours=350,
        service_interval_hours=250,
        last_service_meter=100,
    )
    # One hour short: not due.
    seed_asset(
        store,
        "NOT-YET",
        yard["north"],
        yard["category"],
        meter_hours=349,
        service_interval_hours=250,
        last_service_meter=100,
    )
    # Well past: overdue by 150 hours.
    seed_asset(
        store,
        "OVERDUE",
        yard["south"],
        yard["category"],
        meter_hours=600,
        service_interval_hours=250,
        last_service_meter=200,
    )
    due = maintenance_due(store)
    assert [row["asset_code"] for row in due] == ["OVERDUE", "DUE-EXACT"]
    overdue, exact = due
    assert overdue["hours_since_service"] == 400
    assert overdue["hours_remaining"] == -150
    assert overdue["depot_code"] == "SOUTH"
    assert overdue["meter_hours"] == 600
    assert overdue["last_service_meter"] == 200
    assert overdue["service_interval_hours"] == 250
    assert exact["hours_since_service"] == 250
    assert exact["hours_remaining"] == 0


def test_maintenance_due_ordering_most_overdue_first(store: Store, yard: dict[str, int]) -> None:
    seed_asset(
        store,
        "A-LITTLE",
        yard["north"],
        yard["category"],
        meter_hours=260,
        service_interval_hours=250,
        last_service_meter=0,
    )
    seed_asset(
        store,
        "B-MOST",
        yard["north"],
        yard["category"],
        meter_hours=900,
        service_interval_hours=250,
        last_service_meter=0,
    )
    seed_asset(
        store,
        "C-MIDDLE",
        yard["north"],
        yard["category"],
        meter_hours=500,
        service_interval_hours=250,
        last_service_meter=0,
    )
    due = maintenance_due(store)
    assert [row["asset_code"] for row in due] == ["B-MOST", "C-MIDDLE", "A-LITTLE"]
    assert [row["hours_remaining"] for row in due] == [-650, -250, -10]


def test_maintenance_due_exclusions(store: Store, yard: dict[str, int]) -> None:
    # No interval set: never due however high the meter.
    seed_asset(store, "NO-INTERVAL", yard["north"], yard["category"], meter_hours=99999)
    # Retired and lost assets are out of the fleet.
    seed_asset(
        store,
        "RETIRED",
        yard["north"],
        yard["category"],
        status="retired",
        meter_hours=9999,
        service_interval_hours=100,
        last_service_meter=0,
    )
    seed_asset(
        store,
        "LOST",
        yard["north"],
        yard["category"],
        status="lost",
        meter_hours=9999,
        service_interval_hours=100,
        last_service_meter=0,
    )
    # An asset already in maintenance is still reported until serviced.
    seed_asset(
        store,
        "IN-SHOP",
        yard["north"],
        yard["category"],
        status="maintenance",
        meter_hours=300,
        service_interval_hours=250,
        last_service_meter=0,
    )
    due = maintenance_due(store)
    assert [row["asset_code"] for row in due] == ["IN-SHOP"]
    assert due[0]["status"] == "maintenance"
    assert due[0]["hours_remaining"] == -50


def test_completing_service_clears_due_flag(store: Store, actor: str, yard: dict[str, int]) -> None:
    seed_asset(
        store,
        "PUMP-1",
        yard["north"],
        yard["category"],
        meter_hours=400,
        service_interval_hours=250,
        last_service_meter=100,
    )
    assert [row["asset_code"] for row in maintenance_due(store)] == ["PUMP-1"]
    order = schedule_maintenance(store, actor, "PUMP-1", "service", at(5), at(6))
    start_maintenance(store, actor, int(order["id"]))
    complete_maintenance(store, actor, int(order["id"]), meter_at_service=410)
    assert maintenance_due(store) == []
    asset = asset_row(store, "PUMP-1")
    assert asset["last_service_meter"] == 410
    assert asset["meter_hours"] == 410


def test_maintenance_huge_inputs_and_fractional_window_refused(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    with pytest.raises(ValidationError) as caught:
        schedule_maintenance(
            store, actor, "EXC-1", "service", at(5) + timedelta(microseconds=1), at(6)
        )
    assert caught.value.code == "bad_time"
    with pytest.raises(ValidationError) as caught:
        schedule_maintenance(store, actor, "EXC-1", "service", at(5), at(6), cost_cents=10**30)
    assert caught.value.code == "bad_money"
    order = schedule_maintenance(store, actor, "EXC-1", "service", at(5), at(6))
    for operation in (start_maintenance, cancel_maintenance):
        with pytest.raises(ValidationError) as caught:
            operation(store, actor, 10**30)
        assert caught.value.code == "bad_int"
    with pytest.raises(ValidationError) as caught:
        complete_maintenance(store, actor, int(order["id"]), cost_cents=10**30)
    assert caught.value.code == "bad_money"
    with pytest.raises(ValidationError) as caught:
        complete_maintenance(store, actor, int(order["id"]), meter_at_service=10**30)
    assert caught.value.code == "bad_int"
    assert list_maintenance(store)[0]["status"] == "scheduled"
