"""Booking availability: confirmation conflicts and free-asset search.

Split from test_bookings.py; the seeded fixture and draft helper stay
there and are imported so the seeding is defined exactly once.
"""

from __future__ import annotations

from datetime import datetime

import pytest

from conftest import START, at, confirm_ok, raises_code, set_asset_status, set_reservation_status
from conftest import insert_maintenance as add_maintenance
from conftest import insert_transfer as add_transfer
from kitward import bookings
from kitward.errors import ConflictError, NotFoundError, StateError, ValidationError
from kitward.store import Store
from test_bookings import draft, seeded

__all__ = ["seeded"]


# -- confirming --------------------------------------------------------------


def test_confirm_happy_path(seeded: Store, actor: str) -> None:
    result = draft(seeded, actor, kits=["KIT-A"])
    confirmed = bookings.confirm_reservation(seeded, actor, result["id"])
    assert confirmed["status"] == "confirmed"
    assert confirmed["quoted_cents"] == 28000
    actions = [
        row["action"] for row in seeded.fetch_all("SELECT action FROM audit_log ORDER BY id")
    ]
    assert actions == ["reservation.created", "reservation.confirmed"]


def test_confirm_second_overlapping_booking_conflicts(seeded: Store, actor: str) -> None:
    first = draft(seeded, actor, assets=["GEN-1"])
    second = draft(
        seeded,
        actor,
        customer="CUST-2",
        starts=at(days=1),
        ends=at(days=3),
        assets=["GEN-1"],
    )
    bookings.confirm_reservation(seeded, actor, first["id"])
    with raises_code(ConflictError, "booking_conflict") as raised:
        bookings.confirm_reservation(seeded, actor, second["id"])
    assert "GEN-1" in raised.value.message
    assert bookings.get_reservation(seeded, second["id"])["status"] == "draft"


def test_confirm_drafts_do_not_block_each_other(seeded: Store, actor: str) -> None:
    draft(seeded, actor, assets=["GEN-1"])
    other = draft(seeded, actor, customer="CUST-2", assets=["GEN-1"])
    confirm_ok(seeded, actor, other["id"])


def test_confirm_back_to_back_windows_both_succeed(seeded: Store, actor: str) -> None:
    first = draft(seeded, actor, ends=at(days=2), assets=["GEN-1"])
    second = draft(
        seeded,
        actor,
        customer="CUST-2",
        starts=at(days=2),
        ends=at(days=4),
        assets=["GEN-1"],
    )
    before = draft(
        seeded,
        actor,
        customer="CUST-2",
        starts=at(days=-2),
        ends=START,
        assets=["GEN-1"],
    )
    for reservation in (first, second, before):
        confirm_ok(seeded, actor, reservation["id"])


def test_confirm_fulfilled_reservation_blocks(seeded: Store, actor: str) -> None:
    first = draft(seeded, actor, assets=["GEN-1"])
    bookings.confirm_reservation(seeded, actor, first["id"])
    set_reservation_status(seeded, first["id"], "fulfilled")
    second = draft(seeded, actor, customer="CUST-2", assets=["GEN-1"])
    with raises_code(ConflictError, "booking_conflict"):
        bookings.confirm_reservation(seeded, actor, second["id"])


@pytest.mark.parametrize("released", ["cancelled", "expired"])
def test_confirm_cancelled_or_expired_reservation_releases_asset(
    seeded: Store, actor: str, released: str
) -> None:
    first = draft(seeded, actor, assets=["GEN-1"])
    bookings.confirm_reservation(seeded, actor, first["id"])
    set_reservation_status(seeded, first["id"], released)
    second = draft(seeded, actor, customer="CUST-2", assets=["GEN-1"])
    confirm_ok(seeded, actor, second["id"])


# Maintenance and transfer rows block confirmation the same way: an
# overlapping row in a live status conflicts, a finished or merely
# touching row does not. The draft window is START..START+2 days.
_BLOCKERS = [
    (add_maintenance, "maintenance", at(days=1), at(days=3)),
    (add_transfer, "transfer", at(hours=12), at(days=1)),
]


@pytest.mark.parametrize(
    ("add_blocker", "word", "starts", "ends", "status"),
    [
        (add, word, starts, ends, status)
        for add, word, starts, ends in _BLOCKERS
        for status in (
            ["scheduled", "in_progress"] if word == "maintenance" else ["planned", "in_transit"]
        )
    ],
)
def test_confirm_overlapping_blocker_blocks(  # type: ignore[no-untyped-def]
    seeded: Store, actor: str, add_blocker, word: str, starts, ends, status: str
) -> None:
    add_blocker(seeded, 1, starts, ends, status)
    result = draft(seeded, actor, assets=["GEN-1"])
    with raises_code(ConflictError, "booking_conflict") as raised:
        bookings.confirm_reservation(seeded, actor, result["id"])
    assert "GEN-1" in raised.value.message
    assert word in raised.value.message


@pytest.mark.parametrize(
    ("add_blocker", "starts", "ends", "status"),
    [
        (add_maintenance, at(days=1), at(days=3), "done"),
        (add_maintenance, at(days=1), at(days=3), "cancelled"),
        (add_maintenance, at(days=2), at(days=3), "scheduled"),
        (add_maintenance, at(days=-1), START, "in_progress"),
        (add_transfer, at(hours=12), at(days=1), "received"),
        (add_transfer, at(hours=12), at(days=1), "cancelled"),
        (add_transfer, at(days=2), at(days=3), "planned"),
    ],
)
def test_confirm_finished_or_touching_blocker_does_not_block(  # type: ignore[no-untyped-def]
    seeded: Store, actor: str, add_blocker, starts, ends, status: str
) -> None:
    add_blocker(seeded, 1, starts, ends, status)
    result = draft(seeded, actor, assets=["GEN-1"])
    confirm_ok(seeded, actor, result["id"])


@pytest.mark.parametrize("status", ["maintenance", "retired", "lost"])
def test_confirm_asset_status_change_blocks(seeded: Store, actor: str, status: str) -> None:
    result = draft(seeded, actor, assets=["GEN-1"])
    set_asset_status(seeded, "GEN-1", status)
    with raises_code(ConflictError, "booking_conflict") as raised:
        bookings.confirm_reservation(seeded, actor, result["id"])
    assert "GEN-1" in raised.value.message
    assert status in raised.value.message


def test_confirm_conflict_on_one_kit_member_names_that_asset(seeded: Store, actor: str) -> None:
    add_maintenance(seeded, 3, at(days=1), at(days=2), "scheduled")
    result = draft(seeded, actor, kits=["KIT-A"])
    with raises_code(ConflictError, "booking_conflict") as raised:
        bookings.confirm_reservation(seeded, actor, result["id"])
    assert "DRILL-1" in raised.value.message


def test_confirm_blocked_customer_is_refused(seeded: Store, actor: str) -> None:
    result = draft(seeded, actor, customer="CUST-BAD", assets=["GEN-1"])
    with raises_code(StateError, "customer_blocked"):
        bookings.confirm_reservation(seeded, actor, result["id"])
    assert bookings.get_reservation(seeded, result["id"])["status"] == "draft"


# -- availability ------------------------------------------------------------


def available_codes(store: Store, starts: datetime, ends: datetime, **kwargs) -> list:  # type: ignore[no-untyped-def]
    return [row["code"] for row in bookings.find_available_assets(store, starts, ends, **kwargs)]


def test_availability_lists_everything_when_nothing_blocks(
    seeded: Store,
) -> None:
    assert available_codes(seeded, START, at(days=2)) == [
        "DRILL-1",
        "GEN-1",
        "GEN-2",
        "SAW-1",
    ]


def test_availability_excludes_each_blocking_source(seeded: Store, actor: str) -> None:
    booked = draft(seeded, actor, assets=["GEN-1"])
    bookings.confirm_reservation(seeded, actor, booked["id"])
    add_maintenance(seeded, 2, at(days=1), at(days=3), "scheduled")
    add_transfer(seeded, 3, at(hours=6), at(days=1), "planned")
    set_asset_status(seeded, "SAW-1", "maintenance")
    assert available_codes(seeded, START, at(days=2)) == []


def test_availability_ignores_drafts_and_finished_work(seeded: Store, actor: str) -> None:
    draft(seeded, actor, assets=["GEN-1"])
    add_maintenance(seeded, 2, START, at(days=2), "done")
    add_transfer(seeded, 3, START, at(days=2), "received")
    assert available_codes(seeded, START, at(days=2)) == [
        "DRILL-1",
        "GEN-1",
        "GEN-2",
        "SAW-1",
    ]


def test_availability_back_to_back_window_is_free(seeded: Store, actor: str) -> None:
    booked = draft(seeded, actor, assets=["GEN-1"])
    bookings.confirm_reservation(seeded, actor, booked["id"])
    assert "GEN-1" not in available_codes(seeded, at(days=1), at(days=3))
    assert "GEN-1" in available_codes(seeded, at(days=2), at(days=4))
    assert "GEN-1" in available_codes(seeded, at(days=-2), START)


def test_availability_cancelling_frees_the_asset(seeded: Store, actor: str) -> None:
    booked = draft(seeded, actor, assets=["GEN-1"])
    bookings.confirm_reservation(seeded, actor, booked["id"])
    assert "GEN-1" not in available_codes(seeded, START, at(days=2))
    bookings.cancel_reservation(seeded, actor, booked["id"])
    assert "GEN-1" in available_codes(seeded, START, at(days=2))


def test_availability_depot_filter_and_row_shape(seeded: Store) -> None:
    rows = bookings.find_available_assets(seeded, START, at(days=2), depot_code="NORTH")
    assert [row["code"] for row in rows] == ["GEN-1", "GEN-2"]
    assert rows[0]["depot_code"] == "NORTH"
    assert rows[0]["category_code"] == "POWER"
    assert rows[0]["daily_rate_cents"] == 10000
    assert rows[0]["deposit_cents"] == 50000
    assert rows[0]["status"] == "available"


def test_availability_unknown_depot_and_bad_window(seeded: Store) -> None:
    with pytest.raises(NotFoundError):
        bookings.find_available_assets(seeded, START, at(days=2), depot_code="EAST")
    with raises_code(ValidationError, "bad_window"):
        bookings.find_available_assets(seeded, at(days=2), START)
