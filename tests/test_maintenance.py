"""Maintenance review: hostile inputs and physical-possession guards.

The main lifecycle suite lives in test_upkeep.py; these tests pin the
defects found by independent review of kitward.maintenance.
"""

from __future__ import annotations

from datetime import datetime

import pytest

from conftest import (
    CREATED,
    UTC,
    OffsetlessTz,
    assert_validation_refusals,
    insert_asset,
    insert_category,
    insert_customer,
    insert_depot,
    raises_code,
)
from kitward.errors import StateError, ValidationError
from kitward.maintenance import (
    complete_maintenance,
    list_maintenance,
    schedule_maintenance,
    start_maintenance,
)
from kitward.store import Store


def at(day: int, hour: int = 9) -> datetime:
    return datetime(2026, 1, day, hour, tzinfo=UTC)


@pytest.fixture()
def asset_id(store: Store) -> int:
    depot = insert_depot(store, "NORTH")
    insert_depot(store, "SOUTH")
    category = insert_category(store, "GEN", name="General")
    return insert_asset(store, "EXC-1", depot, category, meter_hours=120)


def asset_status(store: Store) -> str:
    row = store.fetch_one("SELECT status FROM assets WHERE code = 'EXC-1'")
    assert row is not None
    return str(row["status"])


def send_out_on_rental(store: Store, asset: int) -> int:
    customer = insert_customer(store, "CUST-1")
    reservation = store.connection.execute(
        "INSERT INTO reservations(customer_id, starts_at, ends_at, status, created_at) "
        "VALUES (?, ?, ?, 'fulfilled', ?)",
        (customer, "2026-01-05T09:00:00Z", "2026-01-08T09:00:00Z", CREATED),
    )
    reservation_id = int(reservation.lastrowid or 0)
    store.connection.execute(
        "INSERT INTO reservation_lines(reservation_id, asset_id, daily_rate_cents, "
        "deposit_cents) VALUES (?, ?, 10000, 50000)",
        (reservation_id, asset),
    )
    rental = store.connection.execute(
        "INSERT INTO rentals(reservation_id, checked_out_at, due_at, status, created_at) "
        "VALUES (?, ?, ?, 'out', ?)",
        (reservation_id, "2026-01-05T09:00:00Z", "2026-01-08T09:00:00Z", CREATED),
    )
    return int(rental.lastrowid or 0)


def send_in_transit(store: Store, asset: int) -> int:
    depots = store.fetch_all("SELECT id FROM depots ORDER BY id")
    transfer = store.connection.execute(
        "INSERT INTO transfers(asset_id, from_depot_id, to_depot_id, starts_at, "
        "ends_at, status, created_at) VALUES (?, ?, ?, ?, ?, 'in_transit', ?)",
        (
            asset,
            depots[0]["id"],
            depots[1]["id"],
            "2026-01-05T09:00:00Z",
            "2026-01-06T09:00:00Z",
            CREATED,
        ),
    )
    return int(transfer.lastrowid or 0)


def test_schedule_refuses_offset_less_tzinfo(store: Store, actor: str, asset_id: int) -> None:
    # An offset-less tzinfo is naive in effect; accepting it would store
    # the window shifted by the host's local zone.
    starts = datetime(2026, 1, 10, 9, tzinfo=OffsetlessTz())
    ends = datetime(2026, 1, 11, 9, tzinfo=OffsetlessTz())
    assert_validation_refusals(
        ("bad_time", lambda: schedule_maintenance(store, actor, "EXC-1", "service", starts, ends)),
        ("bad_time", lambda: schedule_maintenance(store, actor, "EXC-1", "service", at(10), ends)),
    )
    assert list_maintenance(store) == []


def test_list_maintenance_absurd_status_refused_typed(store: Store, asset_id: int) -> None:
    with raises_code(ValidationError, "bad_choice"):
        list_maintenance(store, status=10**5000)  # type: ignore[arg-type]
    long_status = "x" * 10_000
    with raises_code(ValidationError, "bad_choice") as caught:
        list_maintenance(store, status=long_status)
    assert long_status not in str(caught.value)


@pytest.mark.parametrize(
    ("send", "code"),
    [(send_out_on_rental, "asset_out_on_rental"), (send_in_transit, "asset_in_transit")],
)
@pytest.mark.parametrize("action", ["start", "complete"])
def test_maintenance_refuses_asset_not_physically_present(
    store: Store, actor: str, asset_id: int, send: object, code: str, action: str
) -> None:
    # The window sits after the hire, so scheduling is fine; starting or
    # completing the work while the asset is not physically here is not.
    order = schedule_maintenance(store, actor, "EXC-1", "service", at(10), at(11))
    send(store, asset_id)  # type: ignore[operator]
    with raises_code(StateError, code):
        if action == "start":
            start_maintenance(store, actor, int(order["id"]))
        elif code == "asset_out_on_rental":
            complete_maintenance(store, actor, int(order["id"]), meter_at_service=130)
        else:
            complete_maintenance(store, actor, int(order["id"]))
    assert list_maintenance(store)[0]["status"] == "scheduled"
    if action == "start":
        assert asset_status(store) == "available"
    elif code == "asset_out_on_rental":
        row = store.fetch_one(
            "SELECT meter_hours, last_service_meter FROM assets WHERE id = ?", (asset_id,)
        )
        assert row is not None
        assert (row["meter_hours"], row["last_service_meter"]) == (120, 0)
