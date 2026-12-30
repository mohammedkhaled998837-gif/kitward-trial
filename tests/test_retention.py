"""Retention report ages/candidates and the guarded notification purge."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from conftest import insert_customer
from kitward import retention
from kitward.errors import StateError, ValidationError
from kitward.store import Store

UTC = timezone.utc
CUTOFF = "2026-06-01T00:00:00Z"
NOW = datetime(2026, 7, 1, tzinfo=UTC)


def seed(store: Store) -> None:
    insert_customer(store, "CUST-1")
    with store.transaction() as conn:
        conn.executemany(
            "INSERT INTO audit_log(id, actor, action, entity, entity_id, detail, created_at) "
            "VALUES (?, 'tester', 'thing.done', 'thing', ?, '', ?)",
            [
                (1, 1, "2025-01-01T00:00:00Z"),
                (2, 2, "2026-05-31T23:59:59Z"),
                (3, 3, CUTOFF),
                (4, 4, "2026-06-02T00:00:00Z"),
            ],
        )
        conn.executemany(
            "INSERT INTO notifications(id, customer_id, kind, message, created_at, read_at) "
            "VALUES (?, 1, 'waitlist_promoted', 'hello', ?, ?)",
            [
                (1, "2025-02-01T00:00:00Z", "2025-02-02T00:00:00Z"),
                (2, "2025-02-01T00:00:00Z", CUTOFF),
                (3, "2025-03-01T00:00:00Z", None),
                (4, CUTOFF, CUTOFF),
                (5, "2026-06-02T00:00:00Z", None),
                (6, "2026-05-01T00:00:00Z", "2026-05-02T00:00:00Z"),
            ],
        )
        conn.executemany(
            "INSERT INTO reservations(id, customer_id, starts_at, ends_at, status, created_at) "
            "VALUES (?, 1, ?, ?, ?, '2025-01-01T00:00:00Z')",
            [
                (1, "2025-03-30T00:00:00Z", "2025-04-01T00:00:00Z", "cancelled"),
                (2, "2026-05-30T00:00:00Z", CUTOFF, "cancelled"),
                (3, "2026-06-02T00:00:00Z", "2026-06-04T00:00:00Z", "cancelled"),
                (4, "2025-03-30T00:00:00Z", "2025-04-01T00:00:00Z", "confirmed"),
                (5, "2025-03-30T00:00:00Z", "2025-04-01T00:00:00Z", "expired"),
                (6, "2025-04-29T00:00:00Z", "2025-05-01T00:00:00Z", "fulfilled"),
                (7, "2026-05-30T00:00:00Z", CUTOFF, "fulfilled"),
                (8, "2026-06-02T00:00:00Z", "2026-06-04T00:00:00Z", "fulfilled"),
                (9, "2024-01-01T00:00:00Z", "2024-01-03T00:00:00Z", "fulfilled"),
            ],
        )
        conn.executemany(
            "INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, returned_at, "
            "status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    1,
                    6,
                    "2025-04-29T00:00:00Z",
                    "2025-05-01T00:00:00Z",
                    "2025-05-01T00:00:00Z",
                    "returned",
                    "2025-04-29T00:00:00Z",
                ),
                (
                    2,
                    7,
                    "2026-05-30T00:00:00Z",
                    CUTOFF,
                    CUTOFF,
                    "returned",
                    "2026-05-30T00:00:00Z",
                ),
                (
                    3,
                    8,
                    "2026-06-02T00:00:00Z",
                    "2026-06-04T00:00:00Z",
                    "2026-06-04T00:00:00Z",
                    "returned",
                    "2026-06-02T00:00:00Z",
                ),
                (
                    4,
                    9,
                    "2024-01-01T00:00:00Z",
                    "2024-01-03T00:00:00Z",
                    None,
                    "out",
                    "2024-01-01T00:00:00Z",
                ),
            ],
        )


def test_report_counts_ages_and_exact_candidates(store: Store) -> None:
    seed(store)
    report = retention.retention_report(store, CUTOFF)

    assert report["cutoff"] == CUTOFF
    assert report["audit_log"] == {
        "total": 4,
        "before_cutoff": 2,
        "at_or_after_cutoff": 2,
        "oldest_at": "2025-01-01T00:00:00Z",
        "oldest_age_seconds": 516 * 86400,
        "oldest_age_days": 516,
        "newest_at": "2026-06-02T00:00:00Z",
        "candidate_count": 2,
    }
    notifications = report["notifications"]
    assert notifications["total"] == 6
    assert notifications["before_cutoff"] == 4
    assert notifications["at_or_after_cutoff"] == 2
    assert notifications["read"] == 4
    assert notifications["unread"] == 2
    # Read exactly at the cutoff (id 2) and unread however old (id 3)
    # are kept; only ids 1 and 6 were created and read before it.
    assert notifications["purgeable"] == 2
    assert notifications["unread_before_cutoff"] == 1
    assert notifications["oldest_unread_at"] == "2025-03-01T00:00:00Z"

    cancelled = report["cancelled_reservations"]
    assert cancelled["total"] == 3
    assert cancelled["before_cutoff"] == 1
    assert cancelled["oldest_at"] == "2025-04-01T00:00:00Z"
    assert cancelled["oldest_age_days"] == 426

    rentals = report["rentals"]
    assert rentals["returned"] == 3
    assert rentals["out"] == 1
    assert rentals["all_rentals"] == 4
    assert rentals["before_cutoff"] == 1
    assert rentals["oldest_at"] == "2025-05-01T00:00:00Z"
    assert rentals["oldest_out_at"] == "2024-01-01T00:00:00Z"

    assert report["archive_candidates"] == {
        "audit_log": [1, 2],
        "notifications": [1, 6],
        "cancelled_reservations": [1],
        "returned_rentals": [1],
    }
    assert report["candidate_counts"] == {
        "audit_log": 2,
        "notifications": 2,
        "cancelled_reservations": 1,
        "returned_rentals": 1,
    }
    assert report["total_candidates"] == 6


def test_report_is_read_only_and_accepts_offsets(store: Store) -> None:
    seed(store)
    before = {
        table: store.fetch_one(f"SELECT COUNT(*) AS n FROM {table}")["n"]  # noqa: S608
        for table in ("audit_log", "notifications", "reservations", "rentals")
    }
    report = retention.retention_report(store, "2026-06-01T02:00:00+02:00")
    after = {
        table: store.fetch_one(f"SELECT COUNT(*) AS n FROM {table}")["n"]  # noqa: S608
        for table in ("audit_log", "notifications", "reservations", "rentals")
    }
    assert report["cutoff"] == CUTOFF
    assert (
        before
        == after
        == {
            "audit_log": 4,
            "notifications": 6,
            "reservations": 9,
            "rentals": 4,
        }
    )


def test_empty_database_reports_zeroes_and_no_ages(store: Store) -> None:
    report = retention.retention_report(store, datetime(2026, 6, 1, tzinfo=UTC))
    for section in ("audit_log", "notifications", "cancelled_reservations", "rentals"):
        assert report[section]["total"] == 0
        assert report[section]["oldest_at"] is None
        assert report[section]["oldest_age_seconds"] is None
        assert report[section]["oldest_age_days"] is None
        assert report[section]["newest_at"] is None
    assert report["notifications"]["oldest_unread_at"] is None
    assert report["rentals"]["oldest_out_at"] is None
    assert report["total_candidates"] == 0


@pytest.mark.parametrize(
    "cutoff",
    [datetime(2026, 6, 1), "2026-06-01", "not a time", 20260601],
)
def test_bad_cutoff_is_typed(store: Store, cutoff: object) -> None:
    with pytest.raises(ValidationError) as raised:
        retention.retention_report(store, cutoff)  # type: ignore[arg-type]
    assert raised.value.code == "bad_time"
    assert raised.value.exit_status == 2


def test_purge_deletes_exactly_the_purgeable_set_and_audits(store: Store) -> None:
    seed(store)
    result = retention.purge_notifications(store, "tester", CUTOFF, now=NOW)

    assert result == {
        "before": CUTOFF,
        "purged": 2,
        "notification_ids": [1, 6],
        "minimum_retention_days": 30,
    }
    remaining = [row["id"] for row in store.fetch_all("SELECT id FROM notifications ORDER BY id")]
    assert remaining == [2, 3, 4, 5]
    audit = store.fetch_all(
        "SELECT actor, action, entity, entity_id, detail FROM audit_log "
        "WHERE action = 'notification.purge'"
    )
    assert audit == [
        {
            "actor": "tester",
            "action": "notification.purge",
            "entity": "notification",
            "entity_id": None,
            "detail": ("purged 2 read notifications created and read before 2026-06-01T00:00:00Z"),
        }
    ]
    # A second purge at the same cutoff finds nothing and says so.
    again = retention.purge_notifications(store, "tester", CUTOFF, now=NOW)
    assert again["purged"] == 0
    assert again["notification_ids"] == []


@pytest.mark.parametrize(
    "before",
    ["2026-06-02T00:00:00Z", "2026-07-01T00:00:00Z", "2027-01-01T00:00:00Z"],
)
def test_purge_refuses_recent_cutoff_and_deletes_nothing(store: Store, before: str) -> None:
    seed(store)
    with pytest.raises(StateError) as raised:
        retention.purge_notifications(store, "tester", before, now=NOW)
    assert raised.value.code == "retention_too_recent"
    assert raised.value.exit_status == 1
    assert store.fetch_one("SELECT COUNT(*) AS n FROM notifications")["n"] == 6
    assert (
        store.fetch_one("SELECT COUNT(*) AS n FROM audit_log WHERE action = 'notification.purge'")[
            "n"
        ]
        == 0
    )


def test_purge_boundary_is_exactly_thirty_days(store: Store) -> None:
    seed(store)
    # One second inside thirty days is refused; exactly thirty is not.
    with pytest.raises(StateError):
        retention.purge_notifications(store, "tester", "2026-06-01T00:00:01Z", now=NOW)
    result = retention.purge_notifications(store, "tester", CUTOFF, now=NOW)
    assert result["purged"] == 2


def test_purge_refuses_blank_actor_and_naive_now(store: Store) -> None:
    seed(store)
    with pytest.raises(ValidationError) as raised:
        retention.purge_notifications(store, "  ", CUTOFF, now=NOW)
    assert raised.value.code == "blank"
    with pytest.raises(ValidationError) as raised:
        retention.purge_notifications(store, "tester", CUTOFF, now=datetime(2026, 7, 1))
    assert raised.value.code == "bad_time"
    assert store.fetch_one("SELECT COUNT(*) AS n FROM notifications")["n"] == 6
