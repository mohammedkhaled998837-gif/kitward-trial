"""Maintenance scheduling assistant: proposals and exact conflicts.

Seeded world on GEN-1 (asset 1), anchored at START = Mon 2026-02-02
09:00 UTC: a confirmed booking Tue 09:00 to Thu 09:00, a scheduled
maintenance order Fri 09:00-17:00, and a planned transfer Sat 09:00 to
Sun 09:00. Drafts, cancellations, finished maintenance and received
transfers are seeded over the same windows and must never block.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from conftest import (
    at,
    insert_maintenance,
    insert_reservation,
    insert_transfer,
    raises_code,
    seed_fleet,
    set_asset_status,
    stamp,
)
from kitward import maintenance_scheduling
from kitward.errors import NotFoundError, StateError, ValidationError
from kitward.store import Store


def seed_world(store: Store) -> int:
    """Seed the fleet and GEN-1 holds; return the maintenance order id."""
    seed_fleet(store)
    insert_reservation(
        store,
        1,
        [(1, 10000)],
        starts_at=stamp(at(1)),
        ends_at=stamp(at(3)),
        quoted_cents=20000,
    )
    insert_maintenance(store, 1, at(4), at(4, hours=8), "scheduled")
    insert_transfer(store, 1, at(5), at(6), "planned")
    # None of these hold anything.
    insert_reservation(
        store,
        1,
        [(1, 10000)],
        starts_at=stamp(at(3)),
        ends_at=stamp(at(4)),
        status="draft",
        quoted_cents=10000,
    )
    insert_maintenance(store, 1, at(3), at(4), "done")
    insert_maintenance(store, 1, at(3), at(4), "cancelled")
    insert_transfer(store, 1, at(3), at(4), "received")
    row = store.fetch_one(
        "SELECT id FROM maintenance_orders WHERE asset_id = 1 AND status = 'scheduled'"
    )
    assert row is not None
    return int(row["id"])


def audit_count(store: Store) -> int:
    row = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert row is not None
    return int(row["n"])


def test_proposals_avoid_bookings_exactly(store: Store) -> None:
    seed_world(store)
    before = audit_count(store)
    report = maintenance_scheduling.propose_maintenance_windows(
        store, "GEN-1", duration_hours=16, earliest=at(1), latest=at(6), count=2
    )
    assert audit_count(store) == before
    assert report["proposal_count"] == 2
    assert report["hold_count"] == 3
    assert report["free_gap_count"] == 2
    assert report["largest_free_gap_seconds"] == 24 * 3600
    first, second = report["proposals"]
    # Starts the instant the booking ends.
    assert first["starts_at"] == "2026-02-05T09:00:00Z"
    assert first["ends_at"] == "2026-02-06T01:00:00Z"
    assert first["gap_seconds"] == 24 * 3600
    assert first["slack_seconds"] == 8 * 3600
    assert first["previous_hold"]["kind"] == "reservation"
    assert first["next_hold"]["kind"] == "maintenance"
    # Ends the instant the transfer begins.
    assert second["starts_at"] == "2026-02-06T17:00:00Z"
    assert second["ends_at"] == "2026-02-07T09:00:00Z"
    assert second["gap_seconds"] == 16 * 3600
    assert second["slack_seconds"] == 0
    assert second["previous_hold"]["kind"] == "maintenance"
    assert second["next_hold"]["kind"] == "transfer"


def test_buffer_keeps_clear_space_from_holds(store: Store) -> None:
    seed_world(store)
    report = maintenance_scheduling.propose_maintenance_windows(
        store,
        "GEN-1",
        duration_hours=24,
        earliest=at(1),
        latest=at(6),
        count=3,
        buffer_hours=12,
    )
    # Booking buffer runs to Thu 21:00, maintenance buffer Fri 21:00 to
    # Sat 05:00 and the transfer buffer starts Fri 21:00, so the first
    # clear day starts only after the transfer plus its buffer.
    assert report["proposal_count"] == 0
    assert report["largest_free_gap_seconds"] == 0
    relaxed = maintenance_scheduling.propose_maintenance_windows(
        store,
        "GEN-1",
        duration_hours=8,
        earliest=at(3),
        latest=at(4),
        count=1,
        buffer_hours=4,
    )
    proposal = relaxed["proposals"][0]
    assert proposal["starts_at"] == "2026-02-05T13:00:00Z"
    assert proposal["ends_at"] == "2026-02-05T21:00:00Z"


def test_workday_windows_fit_inside_one_day(store: Store) -> None:
    seed_fleet(store)
    report = maintenance_scheduling.propose_maintenance_windows(
        store,
        "GEN-2",
        duration_hours=4,
        earliest=at(hours=6),
        latest=at(2),
        count=2,
        workday_start_hour=8,
        workday_end_hour=17,
    )
    starts = [row["starts_at"] for row in report["proposals"]]
    # Mon 15:00 + 4h would run past 17:00, so work starts Tue 08:00.
    assert starts == ["2026-02-03T08:00:00Z", "2026-02-03T12:00:00Z"]
    too_long = maintenance_scheduling.propose_maintenance_windows(
        store,
        "GEN-2",
        duration_hours=10,
        earliest=at(),
        latest=at(5),
        workday_start_hour=8,
        workday_end_hour=17,
    )
    assert too_long["proposal_count"] == 0


def test_check_lists_every_conflict_exactly(store: Store) -> None:
    seed_world(store)
    result = maintenance_scheduling.check_maintenance_window(
        store, "GEN-1", at(2), at(4, hours=3), buffer_hours=24
    )
    assert result["free"] is False
    assert result["serviceable"] is True
    assert result["duration_seconds"] == 51 * 3600
    assert [(row["kind"], row["overlap_seconds"]) for row in result["conflicts"]] == [
        ("reservation", 24 * 3600),
        ("maintenance", 3 * 3600),
    ]
    assert [(row["kind"], row["gap_seconds"]) for row in result["buffer_violations"]] == [
        ("transfer", 21 * 3600)
    ]


def test_touching_window_is_free_and_dead_holds_ignored(store: Store) -> None:
    seed_world(store)
    result = maintenance_scheduling.check_maintenance_window(store, "GEN-1", at(3), at(4))
    assert result["free"] is True
    assert result["conflicts"] == []
    assert result["buffer_violations"] == []


def test_exclude_order_supports_rescheduling(store: Store) -> None:
    order_id = seed_world(store)
    window = (at(4), at(4, hours=8))
    assert not maintenance_scheduling.check_maintenance_window(store, "GEN-1", *window)["free"]
    assert maintenance_scheduling.check_maintenance_window(
        store, "GEN-1", *window, exclude_order_id=order_id
    )["free"]
    with raises_code(NotFoundError, "maintenance_not_found"):
        maintenance_scheduling.check_maintenance_window(
            store, "GEN-1", *window, exclude_order_id=9999
        )
    insert_maintenance(store, 2, at(4), at(4, hours=8), "scheduled")
    other = store.fetch_one(
        "SELECT id FROM maintenance_orders WHERE asset_id = 2 AND status = 'scheduled'"
    )
    assert other is not None
    with raises_code(ValidationError, "exclude_mismatch"):
        maintenance_scheduling.check_maintenance_window(
            store, "GEN-1", *window, exclude_order_id=int(other["id"])
        )
    with raises_code(ValidationError, "bad_int"):
        maintenance_scheduling.check_maintenance_window(
            store, "GEN-1", *window, exclude_order_id=10**30
        )


def test_no_fit_reports_largest_gap(store: Store) -> None:
    seed_world(store)
    report = maintenance_scheduling.propose_maintenance_windows(
        store, "GEN-1", duration_hours=48, earliest=at(1), latest=at(3)
    )
    assert report["proposal_count"] == 0
    assert report["requested_count"] == 3
    assert report["largest_free_gap_seconds"] == 0
    assert report["free_gap_count"] == 0


def test_retired_asset_gets_no_proposals(store: Store) -> None:
    seed_world(store)
    set_asset_status(store, "GEN-1", "retired")
    with raises_code(StateError, "asset_retired"):
        maintenance_scheduling.propose_maintenance_windows(
            store, "GEN-1", duration_hours=8, earliest=at(), latest=at(7)
        )
    result = maintenance_scheduling.check_maintenance_window(store, "GEN-1", at(3), at(4))
    assert result["serviceable"] is False
    assert result["free"] is False
    assert result["conflicts"] == []


def test_offset_text_instants_match_utc(store: Store) -> None:
    seed_world(store)
    report = maintenance_scheduling.propose_maintenance_windows(
        store,
        "GEN-1",
        duration_hours=24,
        earliest="2026-02-03T11:00:00+02:00",
        latest="2026-02-07T11:00:00+02:00",
        count=1,
    )
    assert report["earliest"] == "2026-02-03T09:00:00Z"
    assert report["proposals"][0]["starts_at"] == "2026-02-05T09:00:00Z"


def test_proposal_rows_flatten(store: Store) -> None:
    seed_world(store)
    report = maintenance_scheduling.propose_maintenance_windows(
        store, "GEN-1", duration_hours=24, earliest=at(1), latest=at(5), count=1
    )
    assert maintenance_scheduling.proposal_rows(report) == [
        {
            "asset_code": "GEN-1",
            "starts_at": "2026-02-05T09:00:00Z",
            "ends_at": "2026-02-06T09:00:00Z",
            "duration_seconds": 86400,
            "gap_seconds": 86400,
            "slack_seconds": 0,
        }
    ]
    with raises_code(ValidationError, "bad_report"):
        maintenance_scheduling.proposal_rows({"proposals": "nope"})


@pytest.mark.parametrize(
    ("kwargs", "code"),
    [
        ({"duration_hours": 0}, "bad_int"),
        ({"duration_hours": 24 * 31 + 1}, "bad_int"),
        ({"duration_hours": True}, "bad_int"),
        ({"duration_hours": 8, "count": 0}, "bad_int"),
        ({"duration_hours": 8, "count": 21}, "bad_int"),
        ({"duration_hours": 8, "buffer_hours": -1}, "bad_int"),
        ({"duration_hours": 8, "workday_start_hour": 8}, "bad_workday"),
        (
            {"duration_hours": 8, "workday_start_hour": 17, "workday_end_hour": 8},
            "bad_workday",
        ),
        (
            {"duration_hours": 8, "workday_start_hour": 24, "workday_end_hour": 24},
            "bad_int",
        ),
    ],
)
def test_proposal_validation_matrix(store: Store, kwargs: dict[str, object], code: str) -> None:
    seed_fleet(store)
    with raises_code(ValidationError, code):
        maintenance_scheduling.propose_maintenance_windows(
            store,
            "GEN-1",
            earliest=at(),
            latest=at(7),
            **kwargs,  # type: ignore[arg-type]
        )


def test_bad_instants_and_unknown_asset(store: Store) -> None:
    seed_fleet(store)
    with raises_code(ValidationError, "bad_window"):
        maintenance_scheduling.propose_maintenance_windows(
            store, "GEN-1", duration_hours=8, earliest=at(2), latest=at(1)
        )
    with raises_code(ValidationError, "bad_time"):
        maintenance_scheduling.propose_maintenance_windows(
            store,
            "GEN-1",
            duration_hours=8,
            earliest=at() + timedelta(microseconds=500000),
            latest=at(7),
        )
    with raises_code(ValidationError, "bad_time"):
        maintenance_scheduling.check_maintenance_window(
            store, "GEN-1", "2026-02-02T09:00:00.5Z", at(1)
        )
    with raises_code(NotFoundError, "asset_not_found"):
        maintenance_scheduling.propose_maintenance_windows(
            store, "NOPE-1", duration_hours=8, earliest=at(), latest=at(7)
        )
