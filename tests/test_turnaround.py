"""Turnaround queue: returned equipment waits for cleaning/inspection."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from conftest import (
    audit_actions,
    cli_ok,
    ensure_depot_category,
    insert_asset,
    insert_customer,
    insert_reservation,
    raises_code,
    run_cli_json,
    seed_cli,
)
from kitward import bookings, rentals, turnaround
from kitward.errors import ConflictError, EnvironmentError_, StateError
from kitward.store import Store

UTC = timezone.utc
START = datetime(2026, 1, 5, 9, 0, tzinfo=UTC)
END = datetime(2026, 1, 7, 9, 0, tzinfo=UTC)


def seed(store: Store) -> tuple[int, int]:
    depot_id, category_id = ensure_depot_category(store)
    asset_id = insert_asset(
        store,
        "EXC-1",
        depot_id,
        category_id,
        daily_rate_cents=15_000,
        deposit_cents=0,
        replacement_cents=0,
    )
    customer_id = insert_customer(store, "CUST-1")
    return asset_id, customer_id


def reservation(
    store: Store,
    asset_id: int,
    customer_id: int,
    *,
    status: str,
    starts: datetime = START,
) -> int:
    return insert_reservation(
        store,
        customer_id,
        [(asset_id, 15_000)],
        starts_at=starts.strftime("%Y-%m-%dT%H:%M:%SZ"),
        ends_at=(starts + timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        status=status,
        quoted_cents=30_000,
    )


def returned_rental(store: Store, actor: str) -> tuple[int, int]:
    asset_id, customer_id = seed(store)
    rental = rentals.checkout(
        store, actor, reservation(store, asset_id, customer_id, status="confirmed"), START
    )
    result = rentals.return_rental(store, actor, int(rental["id"]), END)
    assert result["turnaround_asset_codes"] == ["EXC-1"]
    return asset_id, customer_id


def test_return_queues_asset_and_blocks_confirm_and_checkout(store: Store, actor: str) -> None:
    asset_id, customer_id = returned_rental(store, actor)

    queue = turnaround.list_turnaround(store, timezone_name="Africa/Cairo")
    assert [row["asset_code"] for row in queue] == ["EXC-1"]
    assert queue[0]["queued_at"] == "2026-01-07T09:00:00Z"
    assert queue[0]["queued_at_local"] == "2026-01-07 11:00 EET"
    assert bookings.find_available_assets(store, END, END + timedelta(days=2)) == []

    draft = reservation(
        store, asset_id, customer_id, status="draft", starts=END + timedelta(days=1)
    )
    with raises_code(ConflictError, "booking_conflict"):
        bookings.confirm_reservation(store, actor, draft)

    confirmed = reservation(
        store, asset_id, customer_id, status="confirmed", starts=END + timedelta(days=1)
    )
    with raises_code(StateError, "asset_in_turnaround"):
        rentals.checkout(store, actor, confirmed, END + timedelta(days=1))


def test_mark_ready_clears_queue_with_audit_and_reopens_booking(store: Store, actor: str) -> None:
    asset_id, customer_id = returned_rental(store, actor)

    ready = turnaround.mark_ready(store, actor, "EXC-1", at=END + timedelta(hours=3))
    assert ready["ready_at"] == "2026-01-07T12:00:00Z"
    assert ready["ready_by"] == actor
    assert turnaround.list_turnaround(store) == []
    assert audit_actions(store, "asset", asset_id)[-2:] == [
        "turnaround.queue",
        "turnaround.ready",
    ]

    draft = reservation(
        store, asset_id, customer_id, status="draft", starts=END + timedelta(days=1)
    )
    assert bookings.confirm_reservation(store, actor, draft)["status"] == "confirmed"


def test_manual_queue_and_state_errors(store: Store, actor: str) -> None:
    seed(store)
    row = turnaround.queue_asset(store, actor, "EXC-1", at=START, note="muddy")
    assert row["rental_id"] is None
    assert row["note"] == "muddy"
    with raises_code(StateError, "already_in_turnaround"):
        turnaround.queue_asset(store, actor, "EXC-1", at=START)
    turnaround.mark_ready(store, actor, "EXC-1", at=START + timedelta(hours=1))
    with raises_code(StateError, "not_in_turnaround"):
        turnaround.mark_ready(store, actor, "EXC-1", at=START + timedelta(hours=2))


def test_corrupt_queue_row_is_read_error_not_empty(store: Store, actor: str) -> None:
    seed(store)
    turnaround.queue_asset(store, actor, "EXC-1", at=START)
    store.connection.execute("UPDATE turnaround_queue SET queued_at = 'garbage'")
    with raises_code(EnvironmentError_, "turnaround_read_failed"):
        turnaround.list_turnaround(store)


def test_cli_turnaround_round_trip(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "kitward.db")
    seed_cli(db, capsys)
    queued = cli_ok(
        db, capsys, "turnaround", "queue", "DRILL-1", "--at", "2026-01-05T09:00:00+02:00"
    )
    assert queued["asset_code"] == "DRILL-1"
    assert queued["queued_at"] == "2026-01-05T07:00:00Z"

    listed = cli_ok(db, capsys, "turnaround", "list", "--timezone", "Africa/Cairo")
    assert [row["asset_code"] for row in listed] == ["DRILL-1"]
    assert listed[0]["queued_at_local"] == "2026-01-05 09:00 EET"

    ready = cli_ok(
        db, capsys, "turnaround", "ready", "DRILL-1", "--at", "2026-01-05T12:00:00+02:00"
    )
    assert ready["ready_at"] == "2026-01-05T10:00:00Z"
    code, document = run_cli_json(db, capsys, "turnaround", "list")
    assert code == 0
    assert document == []


def test_turnaround_blocks_now_but_not_a_future_booking(store: Store, actor: str) -> None:
    from kitward.store import utc_now

    asset_id, customer_id = seed(store)
    now = utc_now().replace(microsecond=0)
    turnaround.queue_asset(store, actor, "EXC-1", at=now - timedelta(hours=1))

    # (1) A booking starting now or in the past is refused.
    for starts in (now - timedelta(days=1), now):
        draft = reservation(store, asset_id, customer_id, status="draft", starts=starts)
        with raises_code(ConflictError, "booking_conflict"):
            bookings.confirm_reservation(store, actor, draft)

    # (2) A future booking is allowed, with the turnaround line.
    future = now + timedelta(days=30)
    draft = reservation(store, asset_id, customer_id, status="draft", starts=future)
    confirmed = bookings.confirm_reservation(store, actor, draft)
    assert confirmed["status"] == "confirmed"
    assert len(confirmed["turnaround_notes"]) == 1
    assert "still in turnaround since" in confirmed["turnaround_notes"][0]
    assert "EXC-1" in confirmed["turnaround_notes"][0]

    # (3) Availability hides it for now, shows it with the line later.
    assert bookings.find_available_assets(store, now, now + timedelta(days=2)) == []
    later = bookings.find_available_assets(
        store, future + timedelta(days=7), future + timedelta(days=9)
    )
    assert [row["code"] for row in later] == ["EXC-1"]
    assert "still in turnaround since" in later[0]["turnaround_note"]
