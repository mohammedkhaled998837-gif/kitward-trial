"""Transfers: planning conflicts, lifecycle, cancellation, listing.

Split from test_upkeep.py; the yard fixture and SQL seed helpers stay
there and are imported so the seeding is defined exactly once.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from conftest import OffsetlessTz as _NoOffset
from conftest import assert_refusals, raises_code
from kitward.errors import ConflictError, NotFoundError, StateError, ValidationError
from kitward.maintenance import schedule_maintenance
from kitward.store import Store
from kitward.transfers import (
    cancel_transfer,
    dispatch_transfer,
    list_transfers,
    plan_transfer,
    receive_transfer,
)
from test_upkeep import asset_row, at, seed_booking, yard

__all__ = ["yard"]


def test_plan_transfer_happy_path(store: Store, actor: str, yard: dict[str, int]) -> None:
    transfer = plan_transfer(
        store, actor, "EXC-1", "SOUTH", at(5), at(6), note="needed for harbour job"
    )
    assert transfer["asset_code"] == "EXC-1"
    assert transfer["from_depot_code"] == "NORTH"
    assert transfer["to_depot_code"] == "SOUTH"
    assert transfer["status"] == "planned"
    assert transfer["starts_at"] == "2026-01-05T09:00:00Z"
    # Planning alone does not move the asset.
    assert asset_row(store, "EXC-1")["depot_id"] == yard["north"]


def test_plan_transfer_validation(store: Store, actor: str, yard: dict[str, int]) -> None:
    with raises_code(ValidationError, "same_depot"):
        plan_transfer(store, actor, "EXC-1", "NORTH", at(5), at(6))
    with raises_code(NotFoundError, "depot_not_found"):
        plan_transfer(store, actor, "EXC-1", "NOWHERE", at(5), at(6))
    with raises_code(StateError, "depot_inactive"):
        plan_transfer(store, actor, "EXC-1", "CLOSED", at(5), at(6))
    with raises_code(NotFoundError, "asset_not_found"):
        plan_transfer(store, actor, "NOPE", "SOUTH", at(5), at(6))
    with raises_code(ValidationError, "bad_window"):
        plan_transfer(store, actor, "EXC-1", "SOUTH", at(6), at(5))


def test_plan_transfer_conflicts_with_booking(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    seed_booking(store, yard["excavator"], at(5), at(8))
    with raises_code(ConflictError, "transfer_conflict"):
        plan_transfer(store, actor, "EXC-1", "SOUTH", at(7), at(9))
    # Touching the booking window is fine.
    transfer = plan_transfer(store, actor, "EXC-1", "SOUTH", at(8), at(9))
    assert transfer["status"] == "planned"


def test_plan_transfer_conflicts_with_maintenance(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    schedule_maintenance(store, actor, "EXC-1", "service", at(5), at(7))
    with raises_code(ConflictError, "transfer_conflict"):
        plan_transfer(store, actor, "EXC-1", "SOUTH", at(6), at(8))


def test_plan_transfer_conflicts_with_other_transfer(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    first = plan_transfer(store, actor, "EXC-1", "SOUTH", at(5), at(6))
    with raises_code(ConflictError, "transfer_conflict"):
        plan_transfer(store, actor, "EXC-1", "SOUTH", at(5, 12), at(7))
    dispatch_transfer(store, actor, int(first["id"]))
    with pytest.raises(ConflictError):
        plan_transfer(store, actor, "EXC-1", "SOUTH", at(5, 12), at(7))
    receive_transfer(store, actor, int(first["id"]))
    # Received transfers no longer block; the asset now leaves from SOUTH.
    second = plan_transfer(store, actor, "EXC-1", "NORTH", at(5, 12), at(7))
    assert second["from_depot_code"] == "SOUTH"


def test_transfer_lifecycle_moves_asset(store: Store, actor: str, yard: dict[str, int]) -> None:
    transfer = plan_transfer(store, actor, "EXC-1", "SOUTH", at(5), at(6))
    dispatched = dispatch_transfer(store, actor, int(transfer["id"]))
    assert dispatched["status"] == "in_transit"
    assert asset_row(store, "EXC-1")["depot_id"] == yard["north"]
    received = receive_transfer(store, actor, int(transfer["id"]))
    assert received["status"] == "received"
    assert asset_row(store, "EXC-1")["depot_id"] == yard["south"]
    actions = [
        row["action"]
        for row in store.fetch_all(
            "SELECT action FROM audit_log WHERE entity = 'transfer' ORDER BY id"
        )
    ]
    assert actions == ["transfer.plan", "transfer.dispatch", "transfer.receive"]


def test_transfer_bad_transitions(store: Store, actor: str, yard: dict[str, int]) -> None:
    transfer = plan_transfer(store, actor, "EXC-1", "SOUTH", at(5), at(6))
    with raises_code(StateError, "bad_transition"):
        receive_transfer(store, actor, int(transfer["id"]))
    dispatch_transfer(store, actor, int(transfer["id"]))
    with pytest.raises(StateError):
        dispatch_transfer(store, actor, int(transfer["id"]))
    receive_transfer(store, actor, int(transfer["id"]))
    with pytest.raises(StateError):
        receive_transfer(store, actor, int(transfer["id"]))
    with pytest.raises(StateError):
        cancel_transfer(store, actor, int(transfer["id"]))
    with pytest.raises(StateError):
        dispatch_transfer(store, actor, int(transfer["id"]))
    for operation in (dispatch_transfer, receive_transfer, cancel_transfer):
        with raises_code(NotFoundError, "transfer_not_found"):
            operation(store, actor, 9999)


def test_cancel_planned_transfer(store: Store, actor: str, yard: dict[str, int]) -> None:
    transfer = plan_transfer(store, actor, "EXC-1", "SOUTH", at(5), at(6))
    cancelled = cancel_transfer(store, actor, int(transfer["id"]))
    assert cancelled["status"] == "cancelled"
    assert asset_row(store, "EXC-1")["depot_id"] == yard["north"]
    # The window is free again.
    again = plan_transfer(store, actor, "EXC-1", "SOUTH", at(5), at(6))
    assert again["status"] == "planned"
    with pytest.raises(StateError):
        cancel_transfer(store, actor, int(transfer["id"]))


def test_cancel_in_transit_transfer_leaves_asset_at_origin(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    transfer = plan_transfer(store, actor, "EXC-1", "SOUTH", at(5), at(6))
    dispatch_transfer(store, actor, int(transfer["id"]))
    cancelled = cancel_transfer(store, actor, int(transfer["id"]))
    assert cancelled["status"] == "cancelled"
    assert asset_row(store, "EXC-1")["depot_id"] == yard["north"]


def test_list_transfers_filters_and_codes(store: Store, actor: str, yard: dict[str, int]) -> None:
    late = plan_transfer(store, actor, "EXC-1", "SOUTH", at(10), at(11))
    early = plan_transfer(store, actor, "GEN-1", "SOUTH", at(5), at(6))
    dispatch_transfer(store, actor, int(early["id"]))

    everything = list_transfers(store)
    assert [row["id"] for row in everything] == [early["id"], late["id"]]
    assert everything[0]["asset_code"] == "GEN-1"
    assert everything[0]["from_depot_code"] == "NORTH"
    assert everything[0]["to_depot_code"] == "SOUTH"
    assert [row["id"] for row in list_transfers(store, asset_code="EXC-1")] == [late["id"]]
    assert [row["id"] for row in list_transfers(store, status="in_transit")] == [early["id"]]
    assert list_transfers(store, asset_code="EXC-1", status="in_transit") == []
    with raises_code(NotFoundError, "asset_not_found"):
        list_transfers(store, asset_code="NOPE")
    with raises_code(ValidationError, "bad_choice"):
        list_transfers(store, status="lost")


def test_transfer_huge_id_and_fractional_window_refused(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    for operation in (dispatch_transfer, receive_transfer, cancel_transfer):
        with raises_code(ValidationError, "bad_int"):
            operation(store, actor, 10**30)
    with raises_code(ValidationError, "bad_time"):
        plan_transfer(store, actor, "EXC-1", "SOUTH", at(5) + timedelta(microseconds=1), at(6))
    assert list_transfers(store) == []


def test_transfer_absurd_digit_id_is_typed_not_raw(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    for operation in (dispatch_transfer, receive_transfer, cancel_transfer):
        for absurd in (10**5000, -(10**5000)):
            with raises_code(ValidationError, "bad_int"):
                operation(store, actor, absurd)


def test_transfer_from_stale_origin_cannot_dispatch_or_receive(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    # Three non-overlapping plans all recorded from NORTH while the
    # asset still sits there.
    first = plan_transfer(store, actor, "EXC-1", "SOUTH", at(5), at(6))
    second = plan_transfer(store, actor, "EXC-1", "SOUTH", at(7), at(8))
    third = plan_transfer(store, actor, "EXC-1", "SOUTH", at(9), at(10))
    dispatch_transfer(store, actor, int(first["id"]))
    dispatch_transfer(store, actor, int(second["id"]))
    receive_transfer(store, actor, int(first["id"]))
    assert asset_row(store, "EXC-1")["depot_id"] == yard["south"]
    # The asset is no longer at the recorded origin of the other two.
    assert_refusals(
        StateError,
        ("asset_not_at_origin", lambda: receive_transfer(store, actor, int(second["id"]))),
        ("asset_not_at_origin", lambda: dispatch_transfer(store, actor, int(third["id"]))),
    )
    statuses = {row["id"]: row["status"] for row in list_transfers(store)}
    assert statuses[second["id"]] == "in_transit"
    assert statuses[third["id"]] == "planned"
    assert asset_row(store, "EXC-1")["depot_id"] == yard["south"]


def test_transfer_cannot_move_asset_out_on_rental(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    reservation_id = seed_booking(store, yard["excavator"], at(5), at(8))
    store.connection.execute(
        "INSERT INTO rentals(reservation_id, checked_out_at, due_at, status, created_at) "
        "VALUES (?, '2026-01-05T09:00:00Z', '2026-01-08T09:00:00Z', 'out', "
        "'2026-01-05T09:00:00Z')",
        (reservation_id,),
    )
    # The window itself is free; the asset is simply not at the depot.
    transfer = plan_transfer(store, actor, "EXC-1", "SOUTH", at(9), at(10))
    with raises_code(StateError, "asset_out_on_rental"):
        dispatch_transfer(store, actor, int(transfer["id"]))
    store.connection.execute("UPDATE rentals SET status = 'returned'")
    dispatch_transfer(store, actor, int(transfer["id"]))
    store.connection.execute("UPDATE rentals SET status = 'out'")
    with raises_code(StateError, "asset_out_on_rental"):
        receive_transfer(store, actor, int(transfer["id"]))
    assert asset_row(store, "EXC-1")["depot_id"] == yard["north"]
    store.connection.execute("UPDATE rentals SET status = 'returned'")
    receive_transfer(store, actor, int(transfer["id"]))
    assert asset_row(store, "EXC-1")["depot_id"] == yard["south"]


def test_transfer_destination_deactivated_after_planning(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    transfer = plan_transfer(store, actor, "EXC-1", "SOUTH", at(5), at(6))
    store.connection.execute("UPDATE depots SET active = 0 WHERE id = ?", (yard["south"],))
    with raises_code(StateError, "depot_inactive"):
        dispatch_transfer(store, actor, int(transfer["id"]))
    store.connection.execute("UPDATE depots SET active = 1 WHERE id = ?", (yard["south"],))
    dispatch_transfer(store, actor, int(transfer["id"]))
    store.connection.execute("UPDATE depots SET active = 0 WHERE id = ?", (yard["south"],))
    with raises_code(StateError, "depot_inactive"):
        receive_transfer(store, actor, int(transfer["id"]))
    assert asset_row(store, "EXC-1")["depot_id"] == yard["north"]
    store.connection.execute("UPDATE depots SET active = 1 WHERE id = ?", (yard["south"],))
    receive_transfer(store, actor, int(transfer["id"]))
    assert asset_row(store, "EXC-1")["depot_id"] == yard["south"]


def test_plan_transfer_offsetless_tzinfo_is_typed_not_raw(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    start = datetime(2026, 1, 5, 9, tzinfo=_NoOffset())
    end = datetime(2026, 1, 6, 9, tzinfo=timezone.utc)
    with raises_code(ValidationError, "bad_time"):
        plan_transfer(store, actor, "EXC-1", "SOUTH", start, end)
    assert list_transfers(store) == []


def test_list_transfers_absurd_status_is_typed_not_raw(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    for absurd in (10**5000, "x" * 10000, ["planned"]):
        with raises_code(ValidationError, "bad_choice") as caught:
            list_transfers(store, status=absurd)  # type: ignore[arg-type]
        assert len(str(caught.value)) < 200


def test_plan_transfer_non_text_note_refused_not_defaulted(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    for note in (None, b"needed", 42):
        with raises_code(ValidationError, "bad_text"):
            plan_transfer(store, actor, "EXC-1", "SOUTH", at(5), at(6), note=note)  # type: ignore[arg-type]
    assert list_transfers(store) == []


def test_retired_or_lost_asset_cannot_be_transferred(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    for status in ("retired", "lost"):
        store.connection.execute("UPDATE assets SET status = ? WHERE code = 'EXC-1'", (status,))
        with raises_code(StateError, f"asset_{status}"):
            plan_transfer(store, actor, "EXC-1", "SOUTH", at(5), at(6))
    assert list_transfers(store) == []


def test_asset_retired_or_lost_meanwhile_cannot_dispatch_or_receive(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    transfer = plan_transfer(store, actor, "EXC-1", "SOUTH", at(5), at(6))
    store.connection.execute("UPDATE assets SET status = 'lost' WHERE code = 'EXC-1'")
    with raises_code(StateError, "asset_lost"):
        dispatch_transfer(store, actor, int(transfer["id"]))
    store.connection.execute("UPDATE assets SET status = 'available' WHERE code = 'EXC-1'")
    dispatch_transfer(store, actor, int(transfer["id"]))
    store.connection.execute("UPDATE assets SET status = 'retired' WHERE code = 'EXC-1'")
    with raises_code(StateError, "asset_retired"):
        receive_transfer(store, actor, int(transfer["id"]))
    assert asset_row(store, "EXC-1")["depot_id"] == yard["north"]
    assert list_transfers(store)[0]["status"] == "in_transit"
