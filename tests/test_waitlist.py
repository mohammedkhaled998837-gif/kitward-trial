from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone, tzinfo

import pytest

from conftest import CREATED, START, UTC, OffsetlessTz, at, audit_actions, seed_fleet, stamp
from kitward import bookings, pricing, waitlist
from kitward.errors import ConflictError, NotFoundError, StateError, ValidationError
from kitward.store import Store

NOW = CREATED
# Waitlist windows start at START unless a test says otherwise; sweeps
# run a week earlier so the window is still in the future.
SWEEP_AT = START - timedelta(days=7)


@pytest.fixture()
def seeded(store: Store) -> Store:
    seed_fleet(store, pump_in_maintenance=True)
    return store


def join(
    store: Store,
    actor: str,
    customer: str = "CUST-1",
    asset: str = "GEN-1",
    starts: datetime = START,
    ends: datetime | None = None,
    note: str = "",
) -> dict:
    return waitlist.join_waitlist(
        store,
        actor,
        customer,
        asset,
        starts,
        ends if ends is not None else at(days=2),
        note=note,
    )


def block_with_reservation(
    store: Store,
    asset_id: int,
    starts: datetime,
    ends: datetime,
    status: str = "confirmed",
    customer_id: int = 2,
) -> int:
    """A reservation holding one asset, inserted directly."""
    with store.transaction() as conn:
        cursor = conn.execute(
            "INSERT INTO reservations(customer_id, starts_at, ends_at, status, "
            "quoted_cents, deposit_cents, note, created_at) "
            "VALUES (?, ?, ?, ?, 0, 0, '', ?)",
            (customer_id, stamp(starts), stamp(ends), status, NOW),
        )
        reservation_id = int(cursor.lastrowid or 0)
        conn.execute(
            "INSERT INTO reservation_lines(reservation_id, asset_id, "
            "daily_rate_cents, deposit_cents) VALUES (?, ?, 10000, 50000)",
            (reservation_id, asset_id),
        )
    return reservation_id


# -- schema ---------------------------------------------------------------


def test_migration_two_creates_tables_with_checks(seeded: Store) -> None:
    versions = {
        int(row["version"]) for row in seeded.fetch_all("SELECT version FROM schema_migrations")
    }
    assert {1, 2} <= versions
    tables = {
        str(row["name"])
        for row in seeded.fetch_all("SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    assert {"waitlist_entries", "notifications"} <= tables

    with pytest.raises(sqlite3.IntegrityError), seeded.transaction() as conn:
        conn.execute(
            "INSERT INTO waitlist_entries(customer_id, asset_id, starts_at, "
            "ends_at, created_at) VALUES (1, 1, ?, ?, ?)",
            (stamp(at(days=2)), stamp(START), NOW),
        )
    with pytest.raises(sqlite3.IntegrityError), seeded.transaction() as conn:
        conn.execute(
            "INSERT INTO waitlist_entries(customer_id, asset_id, starts_at, "
            "ends_at, status, created_at) VALUES (1, 1, ?, ?, 'pending', ?)",
            (stamp(START), stamp(at(days=2)), NOW),
        )
    with pytest.raises(sqlite3.IntegrityError), seeded.transaction() as conn:
        conn.execute(
            "INSERT INTO notifications(customer_id, kind, message, created_at) "
            "VALUES (999, 'waitlist_promoted', 'hello', ?)",
            (NOW,),
        )


# -- joining --------------------------------------------------------------


def test_join_records_entry_and_audit(seeded: Store, actor: str) -> None:
    entry = join(seeded, actor, note="Need it for the tower job")
    assert entry["customer_code"] == "CUST-1"
    assert entry["asset_code"] == "GEN-1"
    assert entry["starts_at"] == stamp(START)
    assert entry["ends_at"] == stamp(at(days=2))
    assert entry["status"] == "waiting"
    assert entry["note"] == "Need it for the tower job"
    assert audit_actions(seeded, "waitlist_entry", entry["id"]) == ["waitlist.joined"]


def test_join_rejects_unknown_customer_and_asset(seeded: Store, actor: str) -> None:
    with pytest.raises(NotFoundError):
        join(seeded, actor, customer="CUST-404")
    with pytest.raises(NotFoundError):
        join(seeded, actor, asset="GEN-404")
    assert waitlist.list_waitlist(seeded) == []


def test_join_rejects_blocked_customer(seeded: Store, actor: str) -> None:
    with pytest.raises(StateError) as raised:
        join(seeded, actor, customer="CUST-BAD")
    assert raised.value.code == "customer_blocked"


def test_join_rejects_bad_window_actor_and_codes(seeded: Store, actor: str) -> None:
    with pytest.raises(ValidationError):
        join(seeded, actor, ends=START)
    with pytest.raises(ValidationError):
        join(seeded, actor, starts=at(days=2), ends=START)
    with pytest.raises(ValidationError):
        waitlist.join_waitlist(seeded, " ", "CUST-1", "GEN-1", START, at(days=2))
    with pytest.raises(ValidationError):
        join(seeded, actor, customer="not a code!")


def test_join_allows_asset_currently_in_maintenance(seeded: Store, actor: str) -> None:
    # Availability is judged at promotion time, not when queueing.
    entry = join(seeded, actor, asset="PUMP-1")
    assert entry["status"] == "waiting"


def test_join_rejects_retired_asset_but_allows_lost(seeded: Store, actor: str) -> None:
    # Retirement is final, so the offer could never be made; a lost
    # asset can be found again and queues like one in maintenance.
    with seeded.transaction() as conn:
        conn.execute("UPDATE assets SET status = 'retired' WHERE code = 'GEN-2'")
        conn.execute("UPDATE assets SET status = 'lost' WHERE code = 'DRILL-1'")
    with pytest.raises(StateError) as raised:
        join(seeded, actor, asset="GEN-2")
    assert raised.value.code == "asset_unavailable"
    assert join(seeded, actor, asset="DRILL-1")["status"] == "waiting"
    assert [row["asset_code"] for row in waitlist.list_waitlist(seeded)] == ["DRILL-1"]


def test_join_rejects_subsecond_and_non_datetime_windows(seeded: Store, actor: str) -> None:
    # Stored instants have second precision: a window inside one second
    # would collapse to zero length. That is a validation error, not a
    # raw schema-check failure.
    with pytest.raises(ValidationError) as raised:
        join(
            seeded,
            actor,
            starts=START + timedelta(milliseconds=100),
            ends=START + timedelta(milliseconds=900),
        )
    assert raised.value.code == "bad_time"
    with pytest.raises(ValidationError) as raised:
        waitlist.join_waitlist(
            seeded,
            actor,
            "CUST-1",
            "GEN-1",
            "2026-02-02T09:00:00Z",  # type: ignore[arg-type]
            at(days=2),
        )
    assert raised.value.code == "bad_time"
    with pytest.raises(ValidationError) as raised:
        waitlist.promote_waitlist(seeded, actor, now="soon")  # type: ignore[arg-type]
    assert raised.value.code == "bad_time"
    assert waitlist.list_waitlist(seeded) == []


def test_duplicate_waiting_entry_is_a_conflict(seeded: Store, actor: str) -> None:
    first = join(seeded, actor)
    with pytest.raises(ConflictError) as raised:
        join(seeded, actor)
    assert raised.value.code == "duplicate_waitlist"
    assert str(first["id"]) in raised.value.message

    # A different window, a different asset, or a different customer is
    # a different place in line and queues normally.
    join(seeded, actor, starts=at(days=3), ends=at(days=5))
    join(seeded, actor, asset="GEN-2")
    join(seeded, actor, customer="CUST-2")
    assert len(waitlist.list_waitlist(seeded, status="waiting")) == 4


def test_rejoin_after_leaving(seeded: Store, actor: str) -> None:
    first = join(seeded, actor)
    waitlist.leave_waitlist(seeded, actor, first["id"])
    rejoined = join(seeded, actor)
    assert rejoined["id"] != first["id"]
    assert rejoined["status"] == "waiting"


# -- leaving and listing ----------------------------------------------------


def test_leave_waitlist_cancels_and_audits(seeded: Store, actor: str) -> None:
    entry = join(seeded, actor)
    left = waitlist.leave_waitlist(seeded, actor, entry["id"])
    assert left["status"] == "cancelled"
    assert audit_actions(seeded, "waitlist_entry", entry["id"]) == [
        "waitlist.joined",
        "waitlist.cancelled",
    ]
    with pytest.raises(StateError) as raised:
        waitlist.leave_waitlist(seeded, actor, entry["id"])
    assert raised.value.code == "bad_transition"
    with pytest.raises(NotFoundError):
        waitlist.leave_waitlist(seeded, actor, 9999)


def test_list_waitlist_fifo_order_and_filters(seeded: Store, actor: str) -> None:
    second_customer_first = join(seeded, actor, customer="CUST-2")
    other_asset = join(seeded, actor, asset="GEN-2")
    first_customer_last = join(seeded, actor)
    waitlist.leave_waitlist(seeded, actor, other_asset["id"])

    everything = waitlist.list_waitlist(seeded)
    assert [row["id"] for row in everything] == [
        second_customer_first["id"],
        other_asset["id"],
        first_customer_last["id"],
    ]
    gen1 = waitlist.list_waitlist(seeded, asset_code="GEN-1")
    assert [row["id"] for row in gen1] == [
        second_customer_first["id"],
        first_customer_last["id"],
    ]
    cancelled = waitlist.list_waitlist(seeded, status="cancelled")
    assert [row["id"] for row in cancelled] == [other_asset["id"]]
    assert waitlist.list_waitlist(seeded, asset_code="GEN-404") == []
    with pytest.raises(ValidationError):
        waitlist.list_waitlist(seeded, status="pending")


# -- promotion --------------------------------------------------------------


def test_promotion_creates_draft_offer_and_notification(seeded: Store, actor: str) -> None:
    entry = join(seeded, actor, note="Tower job")
    promoted = waitlist.promote_waitlist(seeded, actor, now=SWEEP_AT)

    assert len(promoted) == 1
    offer = promoted[0]
    assert offer["id"] == entry["id"]
    assert offer["status"] == "promoted"
    reservation_id = offer["reservation_id"]

    expected = pricing.quote_window(START, at(days=2), [10000], [50000])
    reservation = seeded.fetch_one(
        "SELECT customer_id, starts_at, ends_at, status, quoted_cents, "
        "deposit_cents, note FROM reservations WHERE id = ?",
        (reservation_id,),
    )
    assert reservation is not None
    assert reservation["customer_id"] == 1
    assert reservation["starts_at"] == stamp(START)
    assert reservation["ends_at"] == stamp(at(days=2))
    assert reservation["status"] == "draft"
    assert reservation["quoted_cents"] == expected["rental_cents"] == 20000
    assert reservation["deposit_cents"] == expected["deposit_cents"] == 50000
    assert f"waitlist entry {entry['id']}" in reservation["note"]
    assert "Tower job" in reservation["note"]

    lines = seeded.fetch_all(
        "SELECT asset_id, daily_rate_cents, deposit_cents "
        "FROM reservation_lines WHERE reservation_id = ?",
        (reservation_id,),
    )
    assert lines == [{"asset_id": 1, "daily_rate_cents": 10000, "deposit_cents": 50000}]

    notes = waitlist.list_notifications(seeded, "CUST-1")
    assert len(notes) == 1
    assert notes[0]["kind"] == "waitlist_promoted"
    assert notes[0]["read_at"] is None
    assert "GEN-1" in notes[0]["message"]
    assert str(reservation_id) in notes[0]["message"]

    assert audit_actions(seeded, "waitlist_entry", entry["id"]) == [
        "waitlist.joined",
        "waitlist.promoted",
    ]
    # A second sweep has nothing left to offer this entry.
    assert waitlist.promote_waitlist(seeded, actor, now=SWEEP_AT) == []
    # And a promoted entry can no longer leave; its draft is the offer.
    with pytest.raises(StateError):
        waitlist.leave_waitlist(seeded, actor, entry["id"])


def test_promotion_snapshots_rates_at_promotion_time(seeded: Store, actor: str) -> None:
    join(seeded, actor)
    with seeded.transaction() as conn:
        conn.execute(
            "UPDATE assets SET daily_rate_cents = 12000, deposit_cents = 60000 WHERE id = 1"
        )
    promoted = waitlist.promote_waitlist(seeded, actor, now=SWEEP_AT)
    reservation = seeded.fetch_one(
        "SELECT quoted_cents, deposit_cents FROM reservations WHERE id = ?",
        (promoted[0]["reservation_id"],),
    )
    assert reservation == {"quoted_cents": 24000, "deposit_cents": 60000}


def test_blocked_assets_stay_waiting(seeded: Store, actor: str) -> None:
    # GEN-1 held by a confirmed booking, GEN-2 by maintenance, DRILL-1
    # by a transfer, PUMP-1 by its own maintenance status.
    block_with_reservation(seeded, 1, at(days=1), at(days=3))
    with seeded.transaction() as conn:
        conn.execute(
            "INSERT INTO maintenance_orders(asset_id, kind, starts_at, ends_at, "
            "status, created_at) VALUES (2, 'service', ?, ?, 'scheduled', ?)",
            (stamp(at(days=1)), stamp(at(days=3)), NOW),
        )
        conn.execute(
            "INSERT INTO transfers(asset_id, from_depot_id, to_depot_id, "
            "starts_at, ends_at, status, created_at) "
            "VALUES (3, 2, 1, ?, ?, 'planned', ?)",
            (stamp(at(days=1)), stamp(at(days=3)), NOW),
        )
    entries = [join(seeded, actor, asset=code) for code in ("GEN-1", "GEN-2", "DRILL-1", "PUMP-1")]

    assert waitlist.promote_waitlist(seeded, actor, now=SWEEP_AT) == []
    assert [row["status"] for row in waitlist.list_waitlist(seeded)] == ["waiting"] * 4
    assert [row["id"] for row in waitlist.list_waitlist(seeded)] == [
        entry["id"] for entry in entries
    ]
    assert seeded.fetch_one("SELECT COUNT(*) AS n FROM notifications") == {"n": 0}
    assert seeded.fetch_one("SELECT COUNT(*) AS n FROM reservations WHERE status = 'draft'") == {
        "n": 0
    }


def test_touching_booking_does_not_block_promotion(seeded: Store, actor: str) -> None:
    # Half-open windows: a booking ending exactly when the waitlist
    # window starts, and a draft overlapping it, both leave it free.
    block_with_reservation(seeded, 1, at(days=-2), START)
    block_with_reservation(seeded, 1, START, at(days=2), status="draft")
    join(seeded, actor)
    promoted = waitlist.promote_waitlist(seeded, actor, now=SWEEP_AT)
    assert len(promoted) == 1


def test_fairness_blocked_head_does_not_block_queue(seeded: Store, actor: str) -> None:
    block_with_reservation(seeded, 1, START, at(days=2))
    head = join(seeded, actor, asset="GEN-1")
    behind = join(seeded, actor, customer="CUST-2", asset="GEN-2")

    promoted = waitlist.promote_waitlist(seeded, actor, now=SWEEP_AT)
    assert [row["id"] for row in promoted] == [behind["id"]]
    statuses = {row["id"]: row["status"] for row in waitlist.list_waitlist(seeded)}
    assert statuses == {head["id"]: "waiting", behind["id"]: "promoted"}


def test_promoted_order_is_fifo(seeded: Store, actor: str) -> None:
    first = join(seeded, actor, asset="GEN-2")
    second = join(seeded, actor, customer="CUST-2", asset="GEN-1")
    third = join(seeded, actor, asset="DRILL-1")
    promoted = waitlist.promote_waitlist(seeded, actor, now=SWEEP_AT)
    assert [row["id"] for row in promoted] == [
        first["id"],
        second["id"],
        third["id"],
    ]


def test_same_asset_offers_are_drafts_first_confirm_wins(seeded: Store, actor: str) -> None:
    # Promotion is an offer, not a hold: both customers queueing for
    # the same asset and window receive drafts, and confirmation is
    # what decides who takes the asset.
    first = join(seeded, actor)
    second = join(seeded, actor, customer="CUST-2")
    promoted = waitlist.promote_waitlist(seeded, actor, now=SWEEP_AT)
    assert [row["id"] for row in promoted] == [first["id"], second["id"]]

    confirmed = bookings.confirm_reservation(seeded, actor, promoted[0]["reservation_id"])
    assert confirmed["status"] == "confirmed"
    with pytest.raises(ConflictError) as raised:
        bookings.confirm_reservation(seeded, actor, promoted[1]["reservation_id"])
    assert raised.value.code == "booking_conflict"


def test_customer_blocked_since_joining_is_skipped(seeded: Store, actor: str) -> None:
    entry = join(seeded, actor)
    with seeded.transaction() as conn:
        conn.execute("UPDATE customers SET blocked = 1 WHERE id = 1")
    assert waitlist.promote_waitlist(seeded, actor, now=SWEEP_AT) == []
    assert waitlist.list_waitlist(seeded)[0]["status"] == "waiting"
    assert waitlist.list_notifications(seeded, "CUST-1") == []

    with seeded.transaction() as conn:
        conn.execute("UPDATE customers SET blocked = 0 WHERE id = 1")
    promoted = waitlist.promote_waitlist(seeded, actor, now=SWEEP_AT)
    assert [row["id"] for row in promoted] == [entry["id"]]


def test_sweep_is_one_transaction(
    seeded: Store, actor: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    join(seeded, actor, asset="GEN-1")
    join(seeded, actor, asset="GEN-2")
    real_quote = pricing.quote_window
    calls = 0

    def failing_quote(*args: object, **kwargs: object) -> dict:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("pricing unavailable")
        return real_quote(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(pricing, "quote_window", failing_quote)
    with pytest.raises(RuntimeError):
        waitlist.promote_waitlist(seeded, actor, now=SWEEP_AT)

    # The first promotion rolled back with the rest of the sweep.
    assert [row["status"] for row in waitlist.list_waitlist(seeded)] == [
        "waiting",
        "waiting",
    ]
    assert seeded.fetch_one("SELECT COUNT(*) AS n FROM reservations") == {"n": 0}
    assert seeded.fetch_one("SELECT COUNT(*) AS n FROM notifications") == {"n": 0}


def test_promote_defaults_to_current_time(seeded: Store, actor: str) -> None:
    far_future = datetime(2099, 1, 4, 9, 0, tzinfo=UTC)
    join(
        seeded,
        actor,
        starts=far_future,
        ends=far_future + timedelta(days=1),
    )
    promoted = waitlist.promote_waitlist(seeded, actor)
    assert len(promoted) == 1
    with pytest.raises(ValidationError):
        waitlist.promote_waitlist(seeded, actor, now=datetime(2026, 2, 1, 9, 0))


# -- expiry -----------------------------------------------------------------


def test_expired_window_expires_with_notification(seeded: Store, actor: str) -> None:
    stale = join(seeded, actor, starts=at(days=-10), ends=at(days=-8))
    ends_exactly_now = join(
        seeded,
        actor,
        asset="GEN-2",
        starts=at(days=-2),
        ends=START,
    )
    fresh = join(seeded, actor, asset="DRILL-1")

    promoted = waitlist.promote_waitlist(seeded, actor, now=START - timedelta(days=1))
    # The fresh entry's window is still ahead of this sweep, so it is
    # the only promotion; both stale entries expired instead.
    assert [row["id"] for row in promoted] == [fresh["id"]]
    statuses = {row["id"]: row["status"] for row in waitlist.list_waitlist(seeded)}
    assert statuses[stale["id"]] == "expired"
    assert statuses[ends_exactly_now["id"]] == "waiting"

    promoted = waitlist.promote_waitlist(seeded, actor, now=START)
    assert promoted == []
    statuses = {row["id"]: row["status"] for row in waitlist.list_waitlist(seeded)}
    assert statuses[ends_exactly_now["id"]] == "expired"

    notes = waitlist.list_notifications(seeded, "CUST-1")
    expired_notes = [n for n in notes if n["kind"] == "waitlist_expired"]
    assert len(expired_notes) == 2
    assert "GEN-1" in expired_notes[0]["message"]
    assert "GEN-2" in expired_notes[1]["message"]
    assert audit_actions(seeded, "waitlist_entry", stale["id"]) == [
        "waitlist.joined",
        "waitlist.expired",
    ]


def test_started_but_unfinished_window_stays_waiting(seeded: Store, actor: str) -> None:
    entry = join(seeded, actor)
    # One day into the two-day window: too late to offer it at the
    # full-window quote, too early to expire it.
    assert waitlist.promote_waitlist(seeded, actor, now=at(days=1)) == []
    assert waitlist.list_waitlist(seeded)[0]["status"] == "waiting"
    assert waitlist.list_notifications(seeded, "CUST-1") == []

    waitlist.promote_waitlist(seeded, actor, now=at(days=2))
    assert waitlist.list_waitlist(seeded)[0]["id"] == entry["id"]
    assert waitlist.list_waitlist(seeded)[0]["status"] == "expired"


def test_asset_retired_while_waiting_expires_with_notification(seeded: Store, actor: str) -> None:
    entry = join(seeded, actor)
    with seeded.transaction() as conn:
        conn.execute("UPDATE assets SET status = 'retired' WHERE code = 'GEN-1'")

    # The window is still in the future, but the offer can never be
    # made, so the sweep expires the entry now instead of at window end.
    assert waitlist.promote_waitlist(seeded, actor, now=SWEEP_AT) == []
    assert waitlist.list_waitlist(seeded)[0]["status"] == "expired"
    notes = waitlist.list_notifications(seeded, "CUST-1")
    assert len(notes) == 1
    assert notes[0]["kind"] == "waitlist_unavailable"
    assert "retired" in notes[0]["message"]
    assert seeded.fetch_one("SELECT COUNT(*) AS n FROM reservations") == {"n": 0}
    assert audit_actions(seeded, "waitlist_entry", entry["id"]) == [
        "waitlist.joined",
        "waitlist.expired",
    ]


# -- notifications ------------------------------------------------------------


def test_notifications_listing_and_marking_read(seeded: Store, actor: str) -> None:
    join(seeded, actor)
    join(seeded, actor, customer="CUST-2", asset="GEN-2")
    waitlist.promote_waitlist(seeded, actor, now=SWEEP_AT)

    mine = waitlist.list_notifications(seeded, "CUST-1")
    assert len(mine) == 1
    assert mine[0]["customer_code"] == "CUST-1"
    assert waitlist.list_notifications(seeded, "CUST-1", unread_only=True) == mine

    read = waitlist.mark_notification_read(seeded, actor, mine[0]["id"])
    assert read["read_at"] is not None
    assert waitlist.list_notifications(seeded, "CUST-1", unread_only=True) == []
    assert len(waitlist.list_notifications(seeded, "CUST-1")) == 1
    assert audit_actions(seeded, "notification", mine[0]["id"]) == ["notification.read"]

    # Reading again keeps the first read time and adds no audit row.
    reread = waitlist.mark_notification_read(seeded, actor, mine[0]["id"])
    assert reread["read_at"] == read["read_at"]
    assert audit_actions(seeded, "notification", mine[0]["id"]) == ["notification.read"]

    # The other customer's inbox is untouched.
    theirs = waitlist.list_notifications(seeded, "CUST-2", unread_only=True)
    assert len(theirs) == 1

    with pytest.raises(NotFoundError):
        waitlist.mark_notification_read(seeded, actor, 9999)
    with pytest.raises(NotFoundError):
        waitlist.list_notifications(seeded, "CUST-404")
    with pytest.raises(ValidationError):
        waitlist.mark_notification_read(seeded, actor, 0)


def test_leave_waitlist_huge_id_is_typed(seeded: Store, actor: str) -> None:
    with pytest.raises(ValidationError) as caught:
        waitlist.leave_waitlist(seeded, actor, 10**30)
    assert caught.value.code == "bad_int"


def test_join_refuses_fractional_instants(seeded: Store, actor: str) -> None:
    with pytest.raises(ValidationError) as caught:
        join(seeded, actor, starts=START + timedelta(microseconds=500_000))
    assert caught.value.code == "bad_time"
    assert waitlist.list_waitlist(seeded) == []


def test_promote_fractional_now_does_not_offer_started_window(seeded: Store, actor: str) -> None:
    entry = join(seeded, actor)
    with pytest.raises(ValidationError) as caught:
        waitlist.promote_waitlist(seeded, actor, now=START + timedelta(microseconds=500_000))
    assert caught.value.code == "bad_time"
    assert waitlist.list_waitlist(seeded)[0]["status"] == "waiting"
    assert entry["status"] == "waiting"


def test_promote_sweep_rerun_promotes_nothing_twice(seeded: Store, actor: str) -> None:
    join(seeded, actor)
    first = waitlist.promote_waitlist(seeded, actor, now=SWEEP_AT)
    second = waitlist.promote_waitlist(seeded, actor, now=SWEEP_AT)
    assert len(first) == 1
    assert second == []
    assert len(seeded.fetch_all("SELECT id FROM reservations")) == 1


def test_leave_absurd_digit_count_is_typed_not_raw(seeded: Store, actor: str) -> None:
    with pytest.raises(ValidationError) as caught:
        waitlist.leave_waitlist(seeded, actor, 10**5000)
    assert caught.value.code == "bad_int"


def test_join_note_none_is_refused_not_defaulted(seeded: Store, actor: str) -> None:
    with pytest.raises(ValidationError) as caught:
        join(seeded, actor, note=None)  # type: ignore[arg-type]
    assert caught.value.code == "bad_text" and waitlist.list_waitlist(seeded) == []


def test_absurd_instant_and_status_are_typed_not_raw(seeded: Store, actor: str) -> None:
    calls = [
        (lambda: join(seeded, actor, starts=10**5000), "bad_time"),  # type: ignore[arg-type]
        (lambda: waitlist.promote_waitlist(seeded, actor, now=10**5000), "bad_time"),  # type: ignore[arg-type]
        (lambda: waitlist.list_waitlist(seeded, status=10**5000), "bad_choice"),  # type: ignore[arg-type]
    ]
    for call, code in calls:
        with pytest.raises(ValidationError) as caught:
            call()
        assert (caught.value.code, len(caught.value.message) < 200) == (code, True)


class _BrokenOffset(tzinfo):
    def __init__(self, offset: object) -> None:
        self._offset = offset

    def utcoffset(self, dt: datetime | None) -> timedelta:
        if isinstance(self._offset, Exception):
            raise self._offset
        return self._offset  # type: ignore[return-value]


def test_broken_tzinfo_is_typed_not_raw(seeded: Store, actor: str) -> None:
    broken_offsets = (_BrokenOffset(RuntimeError("broken")), _BrokenOffset("UTC"))
    for broken in (*broken_offsets, _BrokenOffset(timedelta(hours=24)), OffsetlessTz()):
        with pytest.raises(ValidationError) as caught:
            join(seeded, actor, starts=START.replace(tzinfo=broken))
        assert caught.value.code == "bad_time"
        with pytest.raises(ValidationError) as caught:
            waitlist.promote_waitlist(seeded, actor, now=SWEEP_AT.replace(tzinfo=broken))
        assert caught.value.code == "bad_time"
    edge = datetime(9999, 12, 31, 23, tzinfo=timezone(timedelta(hours=-14)))
    with pytest.raises(ValidationError) as caught:
        join(seeded, actor, starts=edge)
    assert caught.value.code == "bad_time"


def test_mark_read_absurd_id_is_typed_not_raw(seeded: Store, actor: str) -> None:
    for absurd in (10**5000, 2**63, True):
        with pytest.raises(ValidationError) as caught:
            waitlist.mark_notification_read(seeded, actor, absurd)  # type: ignore[arg-type]
        assert (caught.value.code, len(caught.value.message) < 200) == ("bad_int", True)
