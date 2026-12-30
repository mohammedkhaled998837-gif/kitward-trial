"""Maintenance review: hostile inputs and physical-possession guards.

The main lifecycle suite lives in test_upkeep.py; these tests pin the
defects found by independent review of kitward.maintenance.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone, tzinfo

import pytest

from conftest import CREATED, insert_asset, insert_category, insert_customer, insert_depot
from kitward.errors import StateError, ValidationError
from kitward.maintenance import (
    complete_maintenance,
    list_maintenance,
    schedule_maintenance,
    start_maintenance,
)
from kitward.store import Store

UTC = timezone.utc


class OffsetLess(tzinfo):
    """A tzinfo that names no offset, so the instant is naive in effect."""

    def utcoffset(self, dt: datetime | None) -> timedelta | None:
        return None

    def dst(self, dt: datetime | None) -> timedelta | None:
        return None

    def tzname(self, dt: datetime | None) -> str | None:
        return None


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
    starts = datetime(2026, 1, 10, 9, tzinfo=OffsetLess())
    ends = datetime(2026, 1, 11, 9, tzinfo=OffsetLess())
    with pytest.raises(ValidationError) as caught:
        schedule_maintenance(store, actor, "EXC-1", "service", starts, ends)
    assert caught.value.code == "bad_time"
    with pytest.raises(ValidationError) as caught:
        schedule_maintenance(store, actor, "EXC-1", "service", at(10), ends)
    assert caught.value.code == "bad_time"
    assert list_maintenance(store) == []


def test_list_maintenance_absurd_status_refused_typed(store: Store, asset_id: int) -> None:
    with pytest.raises(ValidationError) as caught:
        list_maintenance(store, status=10**5000)  # type: ignore[arg-type]
    assert caught.value.code == "bad_choice"
    long_status = "x" * 10_000
    with pytest.raises(ValidationError) as caught:
        list_maintenance(store, status=long_status)
    assert caught.value.code == "bad_choice"
    assert long_status not in str(caught.value)


def test_start_maintenance_refuses_asset_out_on_rental(
    store: Store, actor: str, asset_id: int
) -> None:
    # The window sits after the hire, so scheduling is fine; starting the
    # work while the asset is still physically out is not.
    order = schedule_maintenance(store, actor, "EXC-1", "service", at(10), at(11))
    send_out_on_rental(store, asset_id)
    with pytest.raises(StateError) as caught:
        start_maintenance(store, actor, int(order["id"]))
    assert caught.value.code == "asset_out_on_rental"
    assert list_maintenance(store)[0]["status"] == "scheduled"
    assert asset_status(store) == "available"


def test_complete_scheduled_refuses_asset_out_on_rental(
    store: Store, actor: str, asset_id: int
) -> None:
    order = schedule_maintenance(store, actor, "EXC-1", "service", at(10), at(11))
    send_out_on_rental(store, asset_id)
    with pytest.raises(StateError) as caught:
        complete_maintenance(store, actor, int(order["id"]), meter_at_service=130)
    assert caught.value.code == "asset_out_on_rental"
    assert list_maintenance(store)[0]["status"] == "scheduled"
    row = store.fetch_one(
        "SELECT meter_hours, last_service_meter FROM assets WHERE id = ?", (asset_id,)
    )
    assert row is not None
    assert (row["meter_hours"], row["last_service_meter"]) == (120, 0)


def test_start_maintenance_refuses_asset_in_transit(
    store: Store, actor: str, asset_id: int
) -> None:
    order = schedule_maintenance(store, actor, "EXC-1", "service", at(10), at(11))
    send_in_transit(store, asset_id)
    with pytest.raises(StateError) as caught:
        start_maintenance(store, actor, int(order["id"]))
    assert caught.value.code == "asset_in_transit"
    assert list_maintenance(store)[0]["status"] == "scheduled"
    assert asset_status(store) == "available"


def test_complete_scheduled_refuses_asset_in_transit(
    store: Store, actor: str, asset_id: int
) -> None:
    order = schedule_maintenance(store, actor, "EXC-1", "service", at(10), at(11))
    send_in_transit(store, asset_id)
    with pytest.raises(StateError) as caught:
        complete_maintenance(store, actor, int(order["id"]))
    assert caught.value.code == "asset_in_transit"
    assert list_maintenance(store)[0]["status"] == "scheduled"
