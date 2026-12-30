"""Transfers: planning conflicts, lifecycle, cancellation, listing.

Split from test_upkeep.py; the yard fixture and SQL seed helpers stay
there and are imported so the seeding is defined exactly once.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone, tzinfo

import pytest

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
    with pytest.raises(ValidationError) as caught:
        plan_transfer(store, actor, "EXC-1", "NORTH", at(5), at(6))
    assert caught.value.code == "same_depot"
    with pytest.raises(NotFoundError) as caught:
        plan_transfer(store, actor, "EXC-1", "NOWHERE", at(5), at(6))
    assert caught.value.code == "depot_not_found"
    with pytest.raises(StateError) as caught:
        plan_transfer(store, actor, "EXC-1", "CLOSED", at(5), at(6))
    assert caught.value.code == "depot_inactive"
    with pytest.raises(NotFoundError) as caught:
        plan_transfer(store, actor, "NOPE", "SOUTH", at(5), at(6))
    assert caught.value.code == "asset_not_found"
    with pytest.raises(ValidationError) as caught:
        plan_transfer(store, actor, "EXC-1", "SOUTH", at(6), at(5))
    assert caught.value.code == "bad_window"


def test_plan_transfer_conflicts_with_booking(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    seed_booking(store, yard["excavator"], at(5), at(8))
    with pytest.raises(ConflictError) as caught:
        plan_transfer(store, actor, "EXC-1", "SOUTH", at(7), at(9))
    assert caught.value.code == "transfer_conflict"
    # Touching the booking window is fine.
    transfer = plan_transfer(store, actor, "EXC-1", "SOUTH", at(8), at(9))
    assert transfer["status"] == "planned"


def test_plan_transfer_conflicts_with_maintenance(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    schedule_maintenance(store, actor, "EXC-1", "service", at(5), at(7))
    with pytest.raises(ConflictError) as caught:
        plan_transfer(store, actor, "EXC-1", "SOUTH", at(6), at(8))
    assert caught.value.code == "transfer_conflict"


def test_plan_transfer_conflicts_with_other_transfer(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    first = plan_transfer(store, actor, "EXC-1", "SOUTH", at(5), at(6))
    with pytest.raises(ConflictError) as caught:
        plan_transfer(store, actor, "EXC-1", "SOUTH", at(5, 12), at(7))
    assert caught.value.code == "transfer_conflict"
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
    with pytest.raises(StateError) as caught:
        receive_transfer(store, actor, int(transfer["id"]))
    assert caught.value.code == "bad_transition"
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
        with pytest.raises(NotFoundError) as caught:
            operation(store, actor, 9999)
        assert caught.value.code == "transfer_not_found"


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
    with pytest.raises(NotFoundError) as caught:
        list_transfers(store, asset_code="NOPE")
    assert caught.value.code == "asset_not_found"
    with pytest.raises(ValidationError) as caught:
        list_transfers(store, status="lost")
    assert caught.value.code == "bad_choice"


def test_transfer_huge_id_and_fractional_window_refused(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    for operation in (dispatch_transfer, receive_transfer, cancel_transfer):
        with pytest.raises(ValidationError) as caught:
            operation(store, actor, 10**30)
        assert caught.value.code == "bad_int"
    with pytest.raises(ValidationError) as caught:
        plan_transfer(store, actor, "EXC-1", "SOUTH", at(5) + timedelta(microseconds=1), at(6))
    assert caught.value.code == "bad_time"
    assert list_transfers(store) == []


def test_transfer_absurd_digit_id_is_typed_not_raw(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    for operation in (dispatch_transfer, receive_transfer, cancel_transfer):
        for absurd in (10**5000, -(10**5000)):
            with pytest.raises(ValidationError) as caught:
                operation(store, actor, absurd)
            assert caught.value.code == "bad_int"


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
    with pytest.raises(StateError) as caught:
        receive_transfer(store, actor, int(second["id"]))
    assert caught.value.code == "asset_not_at_origin"
    with pytest.raises(StateError) as caught:
        dispatch_transfer(store, actor, int(third["id"]))
    assert caught.value.code == "asset_not_at_origin"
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
    with pytest.raises(StateError) as caught:
        dispatch_transfer(store, actor, int(transfer["id"]))
    assert caught.value.code == "asset_out_on_rental"
    store.connection.execute("UPDATE rentals SET status = 'returned'")
    dispatch_transfer(store, actor, int(transfer["id"]))
    store.connection.execute("UPDATE rentals SET status = 'out'")
    with pytest.raises(StateError) as caught:
        receive_transfer(store, actor, int(transfer["id"]))
    assert caught.value.code == "asset_out_on_rental"
    assert asset_row(store, "EXC-1")["depot_id"] == yard["north"]
    store.connection.execute("UPDATE rentals SET status = 'returned'")
    receive_transfer(store, actor, int(transfer["id"]))
    assert asset_row(store, "EXC-1")["depot_id"] == yard["south"]


def test_transfer_destination_deactivated_after_planning(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    transfer = plan_transfer(store, actor, "EXC-1", "SOUTH", at(5), at(6))
    store.connection.execute("UPDATE depots SET active = 0 WHERE id = ?", (yard["south"],))
    with pytest.raises(StateError) as caught:
        dispatch_transfer(store, actor, int(transfer["id"]))
    assert caught.value.code == "depot_inactive"
    store.connection.execute("UPDATE depots SET active = 1 WHERE id = ?", (yard["south"],))
    dispatch_transfer(store, actor, int(transfer["id"]))
    store.connection.execute("UPDATE depots SET active = 0 WHERE id = ?", (yard["south"],))
    with pytest.raises(StateError) as caught:
        receive_transfer(store, actor, int(transfer["id"]))
    assert caught.value.code == "depot_inactive"
    assert asset_row(store, "EXC-1")["depot_id"] == yard["north"]
    store.connection.execute("UPDATE depots SET active = 1 WHERE id = ?", (yard["south"],))
    receive_transfer(store, actor, int(transfer["id"]))
    assert asset_row(store, "EXC-1")["depot_id"] == yard["south"]


class _NoOffset(tzinfo):
    """A tzinfo that reports no offset: the datetime is naive in effect."""

    def utcoffset(self, moment: datetime | None) -> timedelta | None:
        return None

    def dst(self, moment: datetime | None) -> timedelta | None:
        return None

    def tzname(self, moment: datetime | None) -> str | None:
        return None


def test_plan_transfer_offsetless_tzinfo_is_typed_not_raw(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    start = datetime(2026, 1, 5, 9, tzinfo=_NoOffset())
    end = datetime(2026, 1, 6, 9, tzinfo=timezone.utc)
    with pytest.raises(ValidationError) as caught:
        plan_transfer(store, actor, "EXC-1", "SOUTH", start, end)
    assert caught.value.code == "bad_time"
    assert list_transfers(store) == []


def test_list_transfers_absurd_status_is_typed_not_raw(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    for absurd in (10**5000, "x" * 10000, ["planned"]):
        with pytest.raises(ValidationError) as caught:
            list_transfers(store, status=absurd)  # type: ignore[arg-type]
        assert caught.value.code == "bad_choice"
        assert len(str(caught.value)) < 200


def test_plan_transfer_non_text_note_refused_not_defaulted(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    for note in (None, b"needed", 42):
        with pytest.raises(ValidationError) as caught:
            plan_transfer(store, actor, "EXC-1", "SOUTH", at(5), at(6), note=note)  # type: ignore[arg-type]
        assert caught.value.code == "bad_text"
    assert list_transfers(store) == []


def test_retired_or_lost_asset_cannot_be_transferred(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    for status in ("retired", "lost"):
        store.connection.execute("UPDATE assets SET status = ? WHERE code = 'EXC-1'", (status,))
        with pytest.raises(StateError) as caught:
            plan_transfer(store, actor, "EXC-1", "SOUTH", at(5), at(6))
        assert caught.value.code == f"asset_{status}"
    assert list_transfers(store) == []


def test_asset_retired_or_lost_meanwhile_cannot_dispatch_or_receive(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    transfer = plan_transfer(store, actor, "EXC-1", "SOUTH", at(5), at(6))
    store.connection.execute("UPDATE assets SET status = 'lost' WHERE code = 'EXC-1'")
    with pytest.raises(StateError) as caught:
        dispatch_transfer(store, actor, int(transfer["id"]))
    assert caught.value.code == "asset_lost"
    store.connection.execute("UPDATE assets SET status = 'available' WHERE code = 'EXC-1'")
    dispatch_transfer(store, actor, int(transfer["id"]))
    store.connection.execute("UPDATE assets SET status = 'retired' WHERE code = 'EXC-1'")
    with pytest.raises(StateError) as caught:
        receive_transfer(store, actor, int(transfer["id"]))
    assert caught.value.code == "asset_retired"
    assert asset_row(store, "EXC-1")["depot_id"] == yard["north"]
    assert list_transfers(store)[0]["status"] == "in_transit"
