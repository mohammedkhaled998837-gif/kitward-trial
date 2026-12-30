"""Booking lead time: exact leads, same-day share and cancellations."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import pytest

from conftest import insert_customer, raises_code
from kitward import booking_lead_time
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

START = datetime(2026, 2, 1, tzinfo=timezone.utc)
END = datetime(2026, 3, 1, tzinfo=timezone.utc)


def _reservation(
    store: Store,
    customer_id: int,
    *,
    created_at: str,
    starts_at: str,
    ends_at: str,
    status: str,
    quoted_cents: int,
) -> int:
    cursor = store.connection.execute(
        "INSERT INTO reservations(customer_id, starts_at, ends_at, status, "
        "quoted_cents, deposit_cents, created_at) VALUES (?, ?, ?, ?, ?, 0, ?)",
        (customer_id, starts_at, ends_at, status, quoted_cents, created_at),
    )
    return int(cursor.lastrowid or 0)


def _audit(store: Store, action: str, reservation_id: int, detail: str, created_at: str) -> None:
    store.connection.execute(
        "INSERT INTO audit_log(actor, action, entity, entity_id, detail, created_at) "
        "VALUES ('tester', ?, 'reservation', ?, ?, ?)",
        (action, reservation_id, detail, created_at),
    )


@pytest.fixture()
def world(store: Store) -> Store:
    alpha = insert_customer(store, "ALPHA")
    beta = insert_customer(store, "BETA")
    gamma = insert_customer(store, "GAMMA")

    # Same UTC date, six hours ahead.
    _reservation(
        store,
        alpha,
        created_at="2026-02-01T09:00:00Z",
        starts_at="2026-02-01T15:00:00Z",
        ends_at="2026-02-02T15:00:00Z",
        status="confirmed",
        quoted_cents=10000,
    )
    # Exactly seven days ahead.
    _reservation(
        store,
        alpha,
        created_at="2026-02-01T09:00:00Z",
        starts_at="2026-02-08T09:00:00Z",
        ends_at="2026-02-10T09:00:00Z",
        status="fulfilled",
        quoted_cents=70000,
    )
    # One day ahead, confirmed, then cancelled twelve hours before start.
    cancelled = _reservation(
        store,
        alpha,
        created_at="2026-02-02T09:00:00Z",
        starts_at="2026-02-03T09:00:00Z",
        ends_at="2026-02-04T09:00:00Z",
        status="cancelled",
        quoted_cents=20000,
    )
    _audit(
        store,
        "reservation.confirmed",
        cancelled,
        "customer ALPHA, 1 asset(s)",
        "2026-02-02T10:00:00Z",
    )
    _audit(
        store,
        "reservation.cancelled",
        cancelled,
        "was confirmed",
        "2026-02-02T21:00:00Z",
    )
    # Zero lead, same day, cancelled an hour after the start.
    walk_in = _reservation(
        store,
        beta,
        created_at="2026-02-10T09:00:00Z",
        starts_at="2026-02-10T09:00:00Z",
        ends_at="2026-02-11T09:00:00Z",
        status="cancelled",
        quoted_cents=5000,
    )
    _audit(store, "reservation.cancelled", walk_in, "was draft", "2026-02-10T10:00:00Z")
    # Exactly thirty days ahead; the hire starts outside the window but
    # the booking was created inside it, so it belongs to the cohort.
    _reservation(
        store,
        beta,
        created_at="2026-02-10T09:00:00Z",
        starts_at="2026-03-12T09:00:00Z",
        ends_at="2026-03-13T09:00:00Z",
        status="draft",
        quoted_cents=300000,
    )
    # Recorded a day after the hire nominally started: negative lead.
    _reservation(
        store,
        beta,
        created_at="2026-02-15T09:00:00Z",
        starts_at="2026-02-14T09:00:00Z",
        ends_at="2026-02-16T09:00:00Z",
        status="expired",
        quoted_cents=4000,
    )
    # Seven days ahead, confirmed a day after creation.
    confirmed = _reservation(
        store,
        gamma,
        created_at="2026-02-20T09:00:00Z",
        starts_at="2026-02-27T09:00:00Z",
        ends_at="2026-02-28T09:00:00Z",
        status="confirmed",
        quoted_cents=70000,
    )
    _audit(
        store,
        "reservation.confirmed",
        confirmed,
        "customer GAMMA, 1 asset(s)",
        "2026-02-21T09:00:00Z",
    )

    # Created before the window and exactly at its end: both excluded,
    # even though the first hire starts inside the window.
    _reservation(
        store,
        alpha,
        created_at="2026-01-31T09:00:00Z",
        starts_at="2026-02-05T09:00:00Z",
        ends_at="2026-02-06T09:00:00Z",
        status="cancelled",
        quoted_cents=999999,
    )
    _reservation(
        store,
        alpha,
        created_at="2026-03-01T00:00:00Z",
        starts_at="2026-03-01T09:00:00Z",
        ends_at="2026-03-02T09:00:00Z",
        status="confirmed",
        quoted_cents=888888,
    )
    return store


def _buckets(report: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {row["bucket"]: row for row in report["buckets"]}


def test_totals_and_lead_statistics_exact(world: Store) -> None:
    report = booking_lead_time.booking_lead_time(world, START, END)
    assert report["starts_at"] == "2026-02-01T00:00:00Z"
    assert report["ends_at"] == "2026-03-01T00:00:00Z"
    assert report["customer_code"] is None
    assert report["truncated"] is False
    assert report["reservation_count"] == 7

    totals = report["totals"]
    assert totals["reservation_count"] == 7
    assert totals["cancelled_count"] == 2
    assert totals["cancellation_rate_percent"] == 28.57
    assert totals["same_day_count"] == 2
    assert totals["same_day_share_percent"] == 28.57
    # The one-day lead is not within 24 hours; the negative lead is not
    # either, however close to the start it was recorded.
    assert totals["within_24h_count"] == 2
    assert totals["within_24h_share_percent"] == 28.57
    assert totals["negative_lead_count"] == 1
    assert totals["at_least_7_days_count"] == 3
    assert totals["at_least_30_days_count"] == 1
    assert totals["quoted_cents"] == 479000
    assert totals["cancelled_quoted_cents"] == 25000
    assert totals["same_day_quoted_cents"] == 15000
    assert totals["asset_line_count"] == 0

    lead = report["lead"]
    assert lead["count"] == 7
    assert lead["total_seconds"] == 3823200
    assert lead["min_seconds"] == -86400
    assert lead["max_seconds"] == 2592000
    assert lead["mean_seconds"] == 546171.43
    assert lead["mean_days"] == 6.32
    assert lead["median_seconds"] == 86400.0
    assert lead["p90_seconds"] == 2592000


def test_entries_exact_and_in_creation_order(world: Store) -> None:
    report = booking_lead_time.booking_lead_time(world, START, END)
    entries = report["reservations"]
    assert [entry["lead_seconds"] for entry in entries] == [
        21600,
        604800,
        86400,
        0,
        2592000,
        -86400,
        604800,
    ]
    assert [entry["bucket"] for entry in entries] == [
        "under_24h",
        "days_7_to_13",
        "days_1_to_6",
        "under_24h",
        "days_30_plus",
        "negative",
        "days_7_to_13",
    ]
    assert [entry["same_day"] for entry in entries] == [
        True,
        False,
        False,
        True,
        False,
        False,
        False,
    ]
    first = entries[0]
    assert first["customer_code"] == "ALPHA"
    assert first["status"] == "confirmed"
    assert first["lead_days"] == 0.25
    assert first["hire_seconds"] == 86400
    assert first["confirmed_at"] is None
    assert first["confirmed_lead_seconds"] is None
    cancelled = entries[2]
    assert cancelled["confirmed_at"] == "2026-02-02T10:00:00Z"
    assert cancelled["confirmed_lead_seconds"] == 82800
    assert cancelled["cancelled_at"] == "2026-02-02T21:00:00Z"
    assert cancelled["cancellation_notice_seconds"] == 43200


def test_buckets_and_statuses_exact(world: Store) -> None:
    report = booking_lead_time.booking_lead_time(world, START, END)
    buckets = _buckets(report)
    assert list(buckets) == [
        "negative",
        "under_24h",
        "days_1_to_6",
        "days_7_to_13",
        "days_14_to_29",
        "days_30_plus",
    ]
    assert buckets["negative"]["count"] == 1
    assert buckets["negative"]["share_percent"] == 14.29
    assert buckets["negative"]["cancelled_count"] == 0
    assert buckets["negative"]["cancellation_rate_percent"] == 0.0
    assert buckets["negative"]["quoted_cents"] == 4000
    assert buckets["negative"]["min_lead_seconds"] is None
    assert buckets["negative"]["max_lead_seconds_exclusive"] == 0

    assert buckets["under_24h"]["count"] == 2
    assert buckets["under_24h"]["cancelled_count"] == 1
    assert buckets["under_24h"]["cancellation_rate_percent"] == 50.0
    assert buckets["under_24h"]["same_day_count"] == 2
    assert buckets["under_24h"]["quoted_cents"] == 15000

    assert buckets["days_1_to_6"]["count"] == 1
    assert buckets["days_1_to_6"]["cancellation_rate_percent"] == 100.0
    assert buckets["days_7_to_13"]["count"] == 2
    assert buckets["days_7_to_13"]["quoted_cents"] == 140000
    assert buckets["days_14_to_29"]["count"] == 0
    assert buckets["days_14_to_29"]["share_percent"] == 0.0
    # No bookings in the bucket: the rate is unknown, not zero.
    assert buckets["days_14_to_29"]["cancellation_rate_percent"] is None
    assert buckets["days_30_plus"]["count"] == 1
    assert buckets["days_30_plus"]["max_lead_seconds_exclusive"] is None
    assert sum(row["count"] for row in buckets.values()) == 7
    assert sum(row["quoted_cents"] for row in buckets.values()) == 479000

    by_status = report["by_status"]
    assert {status: row["count"] for status, row in by_status.items()} == {
        "draft": 1,
        "confirmed": 2,
        "cancelled": 2,
        "fulfilled": 1,
        "expired": 1,
    }
    assert by_status["confirmed"]["share_percent"] == 28.57
    assert by_status["confirmed"]["same_day_count"] == 1
    assert by_status["confirmed"]["same_day_share_percent"] == 50.0
    assert by_status["cancelled"]["lead"]["median_seconds"] == 43200.0
    assert by_status["draft"]["lead"]["mean_days"] == 30.0


def test_by_customer_exact(world: Store) -> None:
    report = booking_lead_time.booking_lead_time(world, START, END)
    rows = report["by_customer"]
    assert [row["customer_code"] for row in rows] == ["ALPHA", "BETA", "GAMMA"]
    alpha, beta, gamma = rows
    assert alpha["reservation_count"] == 3
    assert alpha["cancelled_count"] == 1
    assert alpha["cancellation_rate_percent"] == 33.33
    assert alpha["same_day_count"] == 1
    assert alpha["same_day_share_percent"] == 33.33
    assert alpha["quoted_cents"] == 100000
    assert alpha["lead"]["mean_seconds"] == 237600.0
    assert alpha["lead"]["median_seconds"] == 86400.0

    assert beta["reservation_count"] == 3
    assert beta["cancellation_rate_percent"] == 33.33
    assert beta["quoted_cents"] == 309000
    assert beta["lead"]["mean_seconds"] == 835200.0
    assert beta["lead"]["median_seconds"] == 0.0
    assert beta["lead"]["min_seconds"] == -86400

    assert gamma["reservation_count"] == 1
    assert gamma["cancelled_count"] == 0
    assert gamma["cancellation_rate_percent"] == 0.0
    assert gamma["lead"]["mean_days"] == 7.0


def test_confirmed_and_cancellation_views_exact(world: Store) -> None:
    report = booking_lead_time.booking_lead_time(world, START, END)
    confirmed = report["confirmed"]
    assert confirmed["with_audit_count"] == 2
    # ALPHA's confirmed and fulfilled reservations have no confirmation
    # audit row in this seeded world; GAMMA's does.
    assert confirmed["missing_audit_count"] == 2
    assert confirmed["lead"]["count"] == 2
    assert confirmed["lead"]["total_seconds"] == 601200
    assert confirmed["lead"]["mean_seconds"] == 300600.0
    assert confirmed["lead"]["median_seconds"] == 300600.0
    assert confirmed["lead"]["min_seconds"] == 82800
    assert confirmed["lead"]["max_seconds"] == 518400

    cancellation = report["cancellation"]
    assert cancellation["with_audit_count"] == 2
    assert cancellation["missing_audit_count"] == 0
    assert cancellation["cancelled_from"] == {"draft": 1, "confirmed": 1, "unknown": 0}
    assert cancellation["after_start_count"] == 1
    assert cancellation["within_24h_of_start_count"] == 1
    assert cancellation["notice"]["total_seconds"] == 39600
    assert cancellation["notice"]["mean_seconds"] == 19800.0
    assert cancellation["notice"]["median_seconds"] == 19800.0
    assert cancellation["notice"]["min_seconds"] == -3600
    assert cancellation["notice"]["max_seconds"] == 43200


def test_customer_filter_and_limit(world: Store) -> None:
    report = booking_lead_time.booking_lead_time(world, START, END, customer_code="ALPHA")
    assert report["customer_code"] == "ALPHA"
    assert report["totals"]["reservation_count"] == 3
    assert report["totals"]["cancellation_rate_percent"] == 33.33
    assert report["totals"]["same_day_share_percent"] == 33.33
    assert [row["customer_code"] for row in report["by_customer"]] == ["ALPHA"]

    limited = booking_lead_time.booking_lead_time(world, START, END, limit=2)
    assert limited["reservation_count"] == 2
    assert limited["truncated"] is True
    assert [entry["lead_seconds"] for entry in limited["reservations"]] == [21600, 604800]
    # Totals still describe the whole cohort.
    assert limited["totals"]["reservation_count"] == 7
    assert limited["lead"]["count"] == 7

    with raises_code(NotFoundError, "customer_not_found"):
        booking_lead_time.booking_lead_time(world, START, END, customer_code="NOPE-1")


def test_same_day_is_calendar_date_not_duration(store: Store) -> None:
    customer = insert_customer(store, "CUST-1")
    # Two hours ahead but across midnight: within 24h, not same-day.
    _reservation(
        store,
        customer,
        created_at="2026-02-01T23:00:00Z",
        starts_at="2026-02-02T01:00:00Z",
        ends_at="2026-02-03T01:00:00Z",
        status="confirmed",
        quoted_cents=1000,
    )
    # Twenty-three hours ahead on one calendar date: both.
    _reservation(
        store,
        customer,
        created_at="2026-02-03T00:30:00Z",
        starts_at="2026-02-03T23:30:00Z",
        ends_at="2026-02-04T23:30:00Z",
        status="confirmed",
        quoted_cents=1000,
    )
    report = booking_lead_time.booking_lead_time(store, START, END)
    assert report["totals"]["same_day_count"] == 1
    assert report["totals"]["same_day_share_percent"] == 50.0
    assert report["totals"]["within_24h_count"] == 2
    assert report["totals"]["within_24h_share_percent"] == 100.0


def test_offset_text_and_read_only(world: Store) -> None:
    before = world.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert before is not None
    report = booking_lead_time.booking_lead_time(
        world, "2026-02-01T02:00:00+02:00", "2026-03-01T02:00:00+02:00"
    )
    assert report["totals"]["reservation_count"] == 7
    after = world.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert after is not None
    assert after["n"] == before["n"]


def test_rows_flatten(world: Store) -> None:
    report = booking_lead_time.booking_lead_time(world, START, END)
    rows = booking_lead_time.lead_time_rows(report)
    assert [row["bucket"] for row in rows] == [
        "negative",
        "under_24h",
        "days_1_to_6",
        "days_7_to_13",
        "days_14_to_29",
        "days_30_plus",
    ]
    assert rows[1]["cancellation_rate_percent"] == 50.0
    with raises_code(ValidationError, "bad_report"):
        booking_lead_time.lead_time_rows({"buckets": "nope"})
    with raises_code(ValidationError, "bad_report"):
        booking_lead_time.lead_time_rows({})


def test_empty_store(store: Store) -> None:
    report = booking_lead_time.booking_lead_time(store, START, END)
    assert report["reservations"] == []
    assert report["by_customer"] == []
    assert report["totals"]["reservation_count"] == 0
    assert report["totals"]["cancellation_rate_percent"] is None
    assert report["totals"]["same_day_share_percent"] is None
    assert report["lead"]["count"] == 0
    assert report["lead"]["mean_seconds"] is None
    assert report["lead"]["median_seconds"] is None
    assert all(row["count"] == 0 for row in report["buckets"])
    assert report["confirmed"]["missing_audit_count"] == 0
    assert report["cancellation"]["missing_audit_count"] == 0


def test_validation(world: Store) -> None:
    with raises_code(ValidationError, "bad_window"):
        booking_lead_time.booking_lead_time(world, END, START)
    with raises_code(ValidationError, "bad_window"):
        booking_lead_time.booking_lead_time(world, START, START)
    with raises_code(ValidationError, "bad_time"):
        booking_lead_time.booking_lead_time(world, "2026-02-01T00:00:00.500Z", END)
    with raises_code(ValidationError, "bad_time"):
        booking_lead_time.booking_lead_time(world, datetime(2026, 2, 1), END)
    with raises_code(ValidationError, "bad_int"):
        booking_lead_time.booking_lead_time(world, START, END, limit=0)
    with raises_code(ValidationError, "bad_int"):
        booking_lead_time.booking_lead_time(world, START, END, limit=True)
    with raises_code(ValidationError, "bad_code"):
        booking_lead_time.booking_lead_time(world, START, END, customer_code="not a code")
