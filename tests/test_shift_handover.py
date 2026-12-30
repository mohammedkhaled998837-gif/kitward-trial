"""Shift handover snapshot: exact counts, ids and audit record."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from conftest import CREATED, seed_fleet
from kitward import shift_handover
from kitward.errors import ValidationError
from kitward.store import Store

UTC = timezone.utc
AS_OF = datetime(2026, 2, 4, 12, 0, tzinfo=UTC)


def seed(store: Store) -> None:
    seed_fleet(store)
    with store.transaction() as conn:
        conn.executemany(
            "INSERT INTO reservations(id, customer_id, starts_at, ends_at, status, "
            "quoted_cents, created_at) VALUES (?, ?, ?, ?, 'fulfilled', 0, ?)",
            [
                (1, 1, "2026-02-01T09:00:00Z", "2026-02-03T09:00:00Z", CREATED),
                (2, 2, "2026-02-02T09:00:00Z", "2026-02-04T17:00:00Z", CREATED),
                (3, 1, "2026-02-03T09:00:00Z", "2026-02-04T12:00:00Z", CREATED),
                (4, 2, "2026-02-03T09:00:00Z", "2026-02-05T00:00:00Z", CREATED),
                (5, 1, "2026-01-20T09:00:00Z", "2026-01-22T09:00:00Z", CREATED),
            ],
        )
        conn.executemany(
            "INSERT INTO reservation_lines(reservation_id, asset_id, daily_rate_cents, "
            "deposit_cents) VALUES (?, ?, 10000, 0)",
            [(1, 1), (1, 3), (2, 2), (3, 4), (4, 1), (5, 2)],
        )
        conn.executemany(
            "INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, "
            "returned_at, status, deposit_held_cents, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (1, 1, "2026-02-01T09:00:00Z", "2026-02-03T09:00:00Z", None, "out", 50000, CREATED),
                (2, 2, "2026-02-02T09:00:00Z", "2026-02-04T17:00:00Z", None, "out", 75000, CREATED),
                (3, 3, "2026-02-03T09:00:00Z", "2026-02-04T12:00:00Z", None, "out", 10000, CREATED),
                (4, 4, "2026-02-03T09:00:00Z", "2026-02-05T00:00:00Z", None, "out", 0, CREATED),
                (
                    5,
                    5,
                    "2026-01-20T09:00:00Z",
                    "2026-01-22T09:00:00Z",
                    "2026-01-25T09:00:00Z",
                    "returned",
                    99900,
                    CREATED,
                ),
            ],
        )
        conn.executemany(
            "INSERT INTO maintenance_orders(id, asset_id, kind, starts_at, ends_at, "
            "status, cost_cents, note, created_at) VALUES (?, ?, 'service', ?, ?, ?, ?, '', ?)",
            [
                (
                    1,
                    1,
                    "2026-02-04T08:00:00Z",
                    "2026-02-04T16:00:00Z",
                    "in_progress",
                    12000,
                    CREATED,
                ),
                (2, 2, "2026-02-05T08:00:00Z", "2026-02-05T16:00:00Z", "scheduled", 0, CREATED),
                (3, 3, "2026-02-01T08:00:00Z", "2026-02-01T16:00:00Z", "done", 5000, CREATED),
                (
                    4,
                    4,
                    "2026-02-04T07:00:00Z",
                    "2026-02-04T13:00:00Z",
                    "in_progress",
                    3000,
                    CREATED,
                ),
            ],
        )
        conn.executemany(
            "INSERT INTO deliveries(id, rental_id, kind, address, scheduled_at, "
            "status, fee_cents, created_at) VALUES (?, ?, ?, '1 Yard Road', ?, ?, 2500, ?)",
            [
                (1, 1, "collection", "2026-02-04T10:00:00Z", "scheduled", CREATED),
                (2, 2, "delivery", "2026-02-04T15:00:00Z", "en_route", CREATED),
                (3, 3, "delivery", "2026-02-04T09:00:00Z", "done", CREATED),
                (4, 4, "collection", "2026-02-04T11:00:00Z", "cancelled", CREATED),
                (5, 2, "collection", "2026-02-04T12:00:00Z", "scheduled", CREATED),
                (6, 1, "delivery", "2026-02-04T08:00:00Z", "failed", CREATED),
            ],
        )
        conn.executemany(
            "INSERT INTO notifications(id, customer_id, kind, message, created_at, read_at) "
            "VALUES (?, ?, 'waitlist_promoted', 'hello', ?, ?)",
            [
                (1, 1, "2026-02-04T08:00:00Z", None),
                (2, 2, "2026-02-04T08:30:00Z", "2026-02-04T09:00:00Z"),
                (3, 2, "2026-02-04T09:30:00Z", None),
            ],
        )
        conn.executemany(
            "INSERT INTO claims(id, rental_id, asset_id, status, claimed_cents, "
            "assessed_cents, insurer, created_at) VALUES (?, ?, ?, ?, ?, ?, 'Acme', ?)",
            [
                (1, 1, 1, "open", 10000, None, "2026-02-02T10:00:00Z"),
                (2, 2, 2, "assessed", 20000, 15000, "2026-02-03T10:00:00Z"),
                (3, 3, 4, "approved", 5000, 4000, "2026-02-03T11:00:00Z"),
                (4, 5, 2, "settled", 7000, 7000, "2026-01-23T10:00:00Z"),
                (5, 5, 2, "rejected", 9000, None, "2026-01-24T10:00:00Z"),
            ],
        )


def audit_count(store: Store) -> int:
    row = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert row is not None
    return int(row["n"])


def test_handover_report_exact_sections(store: Store) -> None:
    seed(store)
    before = audit_count(store)
    report = shift_handover.handover_report(store, AS_OF)

    assert report["as_of"] == "2026-02-04T12:00:00Z"
    assert report["day_ends_at"] == "2026-02-05T00:00:00Z"
    # Out rentals oldest due first; the returned rental never appears.
    assert report["out_rentals"]["count"] == 4
    assert report["out_rentals"]["ids"] == [1, 3, 2, 4]
    # Due exactly at as_of is due today, not overdue; due exactly at
    # day end belongs to tomorrow.
    assert report["overdue_rentals"]["ids"] == [1]
    assert report["due_today"]["ids"] == [3, 2]
    first = report["out_rentals"]["items"][0]
    assert first == {
        "id": 1,
        "reservation_id": 1,
        "customer_code": "CUST-1",
        "customer_name": "Alpha Builders",
        "checked_out_at": "2026-02-01T09:00:00Z",
        "due_at": "2026-02-03T09:00:00Z",
        "asset_codes": ["DRILL-1", "GEN-1"],
        "deposit_held_cents": 50000,
    }
    # In-progress maintenance only, earliest finish first.
    assert report["maintenance_in_progress"]["ids"] == [4, 1]
    assert report["maintenance_in_progress"]["items"][1]["asset_code"] == "GEN-1"
    assert report["maintenance_in_progress"]["items"][1]["cost_cents"] == 12000
    # Pending deliveries in scheduled order; exactly-now is not late.
    assert report["pending_deliveries"]["ids"] == [1, 5, 2]
    assert [item["overdue"] for item in report["pending_deliveries"]["items"]] == [
        True,
        False,
        False,
    ]
    assert report["unread_notifications"]["ids"] == [1, 3]
    assert report["open_claims"]["ids"] == [1, 2, 3]
    assert report["open_claims"]["items"][0]["assessed_cents"] is None
    assert report["summary"] == {
        "out_rentals": 4,
        "overdue_rentals": 1,
        "due_today": 2,
        "maintenance_in_progress": 2,
        "pending_deliveries": 3,
        "overdue_deliveries": 1,
        "unread_notifications": 2,
        "open_claims": 3,
        "deposits_held_cents": 135000,
        "open_claims_claimed_cents": 35000,
        "open_claims_assessed_cents": 19000,
    }
    assert audit_count(store) == before


def test_handover_report_empty_database(store: Store) -> None:
    report = shift_handover.handover_report(store, AS_OF)
    for section in (
        "out_rentals",
        "overdue_rentals",
        "due_today",
        "maintenance_in_progress",
        "pending_deliveries",
        "unread_notifications",
        "open_claims",
    ):
        assert report[section] == {"count": 0, "ids": [], "items": []}
    assert report["summary"]["deposits_held_cents"] == 0
    assert report["summary"]["open_claims_claimed_cents"] == 0


def test_handover_as_of_offset_text_matches_utc(store: Store) -> None:
    seed(store)
    by_offset = shift_handover.handover_report(store, "2026-02-04T14:00:00+02:00")
    by_utc = shift_handover.handover_report(store, AS_OF)
    assert by_offset == by_utc


@pytest.mark.parametrize(
    "bad",
    [
        datetime(2026, 2, 4, 12, 0),  # naive
        AS_OF + timedelta(microseconds=500),  # fractional second
        "not-a-time",
        "2026-02-04T12:00:00",  # no offset
        20260204,
    ],
)
def test_handover_refuses_bad_as_of(store: Store, bad: Any) -> None:
    with pytest.raises(ValidationError) as raised:
        shift_handover.handover_report(store, bad)
    assert raised.value.code == "bad_time"
    assert raised.value.exit_status == 2


def test_record_handover_audits_exact_snapshot(store: Store) -> None:
    seed(store)
    result = shift_handover.record_handover(store, "ada", AS_OF, note="keys in office")
    assert result["recorded"] is True
    assert result["actor"] == "ada"
    assert result["summary"]["out_rentals"] == 4
    row = store.fetch_one("SELECT * FROM audit_log WHERE id = ?", (result["audit_id"],))
    assert row is not None
    assert row["actor"] == "ada"
    assert row["action"] == "shift_handover.record"
    assert row["entity"] == "shift_handover"
    assert row["entity_id"] is None
    assert row["detail"] == (
        "as_of 2026-02-04T12:00:00Z, out 4 (1, 3, 2, 4), overdue 1 (1), "
        "due_today 2 (3, 2), maintenance 2 (4, 1), deliveries 3 (1, 5, 2), "
        "unread 2 (1, 3), claims 3 (1, 2, 3); note: keys in office"
    )


def test_record_handover_empty_and_refusals_write_nothing(store: Store) -> None:
    result = shift_handover.record_handover(store, "ada", AS_OF)
    row = store.fetch_one("SELECT detail FROM audit_log WHERE id = ?", (result["audit_id"],))
    assert row is not None
    assert row["detail"] == (
        "as_of 2026-02-04T12:00:00Z, out 0 (none), overdue 0 (none), "
        "due_today 0 (none), maintenance 0 (none), deliveries 0 (none), "
        "unread 0 (none), claims 0 (none)"
    )
    before = audit_count(store)
    with pytest.raises(ValidationError) as raised:
        shift_handover.record_handover(store, "  ", AS_OF)
    assert raised.value.code == "blank"
    with pytest.raises(ValidationError) as raised:
        shift_handover.record_handover(store, "ada", "not-a-time")
    assert raised.value.code == "bad_time"
    assert audit_count(store) == before
