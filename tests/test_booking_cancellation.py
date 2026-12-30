"""Booking cancellation analytics: exact cohort, notice and value."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from conftest import (
    audit_count,
    insert_asset,
    insert_category,
    insert_customer,
    insert_depot,
    raises_code,
)
from kitward.booking_cancellation import (
    cancellation_report,
    cancellation_rows,
    customer_cancellations,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

START = datetime(2026, 2, 1, tzinfo=timezone.utc)
END = datetime(2026, 3, 1, tzinfo=timezone.utc)


def _reservation(
    store: Store,
    customer_id: int,
    lines: list[int],
    *,
    created_at: str,
    starts_at: str,
    ends_at: str,
    status: str,
    quoted_cents: int,
    deposit_cents: int = 0,
) -> int:
    cursor = store.connection.execute(
        "INSERT INTO reservations(customer_id, starts_at, ends_at, status, "
        "quoted_cents, deposit_cents, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (customer_id, starts_at, ends_at, status, quoted_cents, deposit_cents, created_at),
    )
    reservation_id = int(cursor.lastrowid or 0)
    for asset_id in lines:
        store.connection.execute(
            "INSERT INTO reservation_lines(reservation_id, asset_id, "
            "daily_rate_cents, deposit_cents) VALUES (?, ?, 10000, 50000)",
            (reservation_id, asset_id),
        )
    return reservation_id


def _audit(store: Store, action: str, reservation_id: int, detail: str, at: str) -> None:
    store.connection.execute(
        "INSERT INTO audit_log(actor, action, entity, entity_id, detail, created_at) "
        "VALUES ('tester', ?, 'reservation', ?, ?, ?)",
        (action, reservation_id, detail, at),
    )


def _seed(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    lift = insert_category(store, "LIFT")
    gen = insert_asset(store, "GEN-1", north, power)
    saw = insert_asset(store, "SAW-1", south, lift)
    drill = insert_asset(store, "DRILL-1", north, lift)
    cust1 = insert_customer(store, "CUST-1")
    cust2 = insert_customer(store, "CUST-2")
    cust3 = insert_customer(store, "CUST-3", blocked=1)
    insert_customer(store, "CUST-4")

    _reservation(
        store,
        cust1,
        [gen],
        created_at="2026-02-01T09:00:00Z",
        starts_at="2026-02-03T09:00:00Z",
        ends_at="2026-02-05T09:00:00Z",
        status="confirmed",
        quoted_cents=20000,
        deposit_cents=50000,
    )
    # Two assets for two days, cancelled twelve hours before the start.
    two_asset = _reservation(
        store,
        cust1,
        [gen, drill],
        created_at="2026-02-01T09:00:00Z",
        starts_at="2026-02-10T09:00:00Z",
        ends_at="2026-02-12T09:00:00Z",
        status="cancelled",
        quoted_cents=30000,
        deposit_cents=80000,
    )
    _audit(store, "reservation.confirmed", two_asset, "customer CUST-1", "2026-02-01T10:00:00Z")
    _audit(store, "reservation.cancelled", two_asset, "was confirmed", "2026-02-09T21:00:00Z")
    # Draft cancelled six hours after its nominal start.
    late_cancel = _reservation(
        store,
        cust1,
        [saw],
        created_at="2026-02-02T09:00:00Z",
        starts_at="2026-02-02T15:00:00Z",
        ends_at="2026-02-03T15:00:00Z",
        status="cancelled",
        quoted_cents=5000,
        deposit_cents=10000,
    )
    _audit(store, "reservation.cancelled", late_cancel, "was draft", "2026-02-02T21:00:00Z")
    # Thirty days' lead, fifteen days' notice, three released asset-days.
    far_ahead = _reservation(
        store,
        cust2,
        [saw],
        created_at="2026-02-05T09:00:00Z",
        starts_at="2026-03-07T09:00:00Z",
        ends_at="2026-03-10T09:00:00Z",
        status="cancelled",
        quoted_cents=15000,
        deposit_cents=20000,
    )
    _audit(store, "reservation.confirmed", far_ahead, "customer CUST-2", "2026-02-05T09:00:00Z")
    _audit(store, "reservation.cancelled", far_ahead, "was confirmed", "2026-02-20T09:00:00Z")
    _reservation(
        store,
        cust2,
        [gen],
        created_at="2026-02-06T09:00:00Z",
        starts_at="2026-02-13T09:00:00Z",
        ends_at="2026-02-14T09:00:00Z",
        status="fulfilled",
        quoted_cents=10000,
    )
    # Cancelled with no lines and no audit row: unknown, never invented.
    _reservation(
        store,
        cust2,
        [],
        created_at="2026-02-07T09:00:00Z",
        starts_at="2026-02-14T09:00:00Z",
        ends_at="2026-02-15T09:00:00Z",
        status="cancelled",
        quoted_cents=7000,
    )
    # A cancellation audit row on a still-draft booking is inconsistent.
    inconsistent = _reservation(
        store,
        cust3,
        [drill],
        created_at="2026-02-08T09:00:00Z",
        starts_at="2026-02-09T09:00:00Z",
        ends_at="2026-02-10T09:00:00Z",
        status="draft",
        quoted_cents=3000,
    )
    _audit(store, "reservation.cancelled", inconsistent, "was draft", "2026-02-08T10:00:00Z")
    _reservation(
        store,
        cust3,
        [saw],
        created_at="2026-02-09T09:00:00Z",
        starts_at="2026-02-08T09:00:00Z",
        ends_at="2026-02-10T09:00:00Z",
        status="expired",
        quoted_cents=4000,
    )
    # Created before the window and exactly at its end: both excluded.
    _reservation(
        store,
        cust1,
        [gen],
        created_at="2026-01-31T09:00:00Z",
        starts_at="2026-02-05T09:00:00Z",
        ends_at="2026-02-06T09:00:00Z",
        status="cancelled",
        quoted_cents=999999,
    )
    _reservation(
        store,
        cust1,
        [gen],
        created_at="2026-03-01T00:00:00Z",
        starts_at="2026-03-02T09:00:00Z",
        ends_at="2026-03-03T09:00:00Z",
        status="confirmed",
        quoted_cents=888888,
    )


def test_totals_notice_and_value_are_exact(store: Store) -> None:
    _seed(store)
    report = cancellation_report(store, START, END)
    assert report["starts_at"] == "2026-02-01T00:00:00Z"
    assert report["ends_at"] == "2026-03-01T00:00:00Z"
    assert report["filters"] == {
        "customer_code": None,
        "depot_code": None,
        "category_code": None,
    }
    totals = report["totals"]
    assert totals["reservation_count"] == 8
    assert totals["cancelled_count"] == 4
    assert totals["cancellation_rate_percent"] == 50.0
    assert totals["quoted_cents"] == 94000
    assert totals["cancelled_quoted_cents"] == 57000
    assert totals["cancelled_quoted_share_percent"] == 60.64
    assert totals["cancelled_deposit_cents"] == 110000
    assert totals["asset_line_count"] == 8
    assert totals["cancelled_asset_line_count"] == 4
    assert totals["released_asset_seconds"] == 691200
    assert totals["released_asset_days"] == 8.0
    assert totals["cancelled_quoted_per_released_asset_day_cents"] == 7125.0
    assert totals["unattributed_count"] == 1
    assert totals["cancelled_from_draft_count"] == 1
    assert totals["cancelled_from_confirmed_count"] == 2
    assert totals["cancelled_from_unknown_count"] == 1
    assert totals["missing_cancellation_audit_count"] == 1
    assert totals["inconsistent_cancellation_audit_count"] == 1
    assert totals["after_start_count"] == 1
    assert totals["within_24h_notice_count"] == 1

    notice = totals["notice"]
    assert notice["count"] == 3
    assert notice["total_seconds"] == 1317600
    assert notice["min_seconds"] == -21600
    assert notice["max_seconds"] == 1296000
    assert notice["mean_seconds"] == 439200.0
    assert notice["mean_days"] == 5.08
    assert notice["median_seconds"] == 43200.0
    assert notice["p90_seconds"] == 1296000

    lead = totals["lead"]
    assert lead["count"] == 4
    assert lead["total_seconds"] == 3996000
    assert lead["mean_seconds"] == 999000.0
    assert lead["mean_days"] == 11.56
    assert lead["median_seconds"] == 691200.0
    assert lead["p90_seconds"] == 2592000

    age = totals["age_at_cancellation"]
    assert age["total_seconds"] == 2073600
    assert age["mean_seconds"] == 691200.0
    assert age["mean_days"] == 8.0
    assert age["median_seconds"] == 734400.0
    confirmed_age = totals["confirmed_age_at_cancellation"]
    assert confirmed_age["count"] == 2
    assert confirmed_age["total_seconds"] == 2026800
    assert confirmed_age["mean_seconds"] == 1013400.0
    assert confirmed_age["mean_days"] == 11.73
    assert confirmed_age["median_seconds"] == 1013400.0


def test_buckets_and_groupings_reconcile(store: Store) -> None:
    _seed(store)
    report = cancellation_report(store, START, END)

    notice = {row["bucket"]: row for row in report["notice_buckets"]}
    assert notice["after_start"]["cancelled_count"] == 1
    assert notice["after_start"]["share_percent"] == 25.0
    assert notice["after_start"]["cancelled_quoted_cents"] == 5000
    assert notice["after_start"]["released_asset_seconds"] == 86400
    assert notice["under_24h"]["cancelled_count"] == 1
    assert notice["under_24h"]["cancelled_quoted_cents"] == 30000
    assert notice["under_24h"]["released_asset_seconds"] == 345600
    assert notice["days_1_to_6"]["cancelled_count"] == 0
    assert notice["days_14_to_29"]["cancelled_count"] == 1
    assert notice["days_14_to_29"]["cancelled_quoted_cents"] == 15000
    assert notice["unknown_notice"]["cancelled_count"] == 1
    assert notice["unknown_notice"]["cancelled_quoted_cents"] == 7000
    assert sum(row["cancelled_count"] for row in notice.values()) == 4

    lead = {row["bucket"]: row for row in report["lead_buckets"]}
    assert lead["negative"]["reservation_count"] == 1
    assert lead["negative"]["cancellation_rate_percent"] == 0.0
    assert lead["under_24h"]["cancellation_rate_percent"] == 100.0
    assert lead["days_1_to_6"]["reservation_count"] == 2
    assert lead["days_1_to_6"]["cancelled_count"] == 0
    assert lead["days_7_to_13"]["reservation_count"] == 3
    assert lead["days_7_to_13"]["cancelled_count"] == 2
    assert lead["days_7_to_13"]["cancellation_rate_percent"] == 66.67
    assert lead["days_30_plus"]["cancellation_rate_percent"] == 100.0

    assert report["by_status"]["cancelled"]["reservation_count"] == 4
    assert report["by_status"]["confirmed"]["quoted_cents"] == 20000
    assert report["by_status"]["fulfilled"]["cancelled_count"] == 0

    depots = {row["depot_code"]: row for row in report["by_depot"]}
    assert depots["NORTH"]["reservation_count"] == 4
    assert depots["NORTH"]["cancelled_count"] == 1
    assert depots["NORTH"]["cancellation_rate_percent"] == 25.0
    assert depots["NORTH"]["quoted_cents"] == 63000
    assert depots["SOUTH"]["reservation_count"] == 3
    assert depots["SOUTH"]["cancelled_count"] == 2
    assert depots["SOUTH"]["cancellation_rate_percent"] == 66.67
    assert depots["unattributed"]["cancelled_quoted_cents"] == 7000
    assert sum(row["reservation_count"] for row in depots.values()) == 8

    categories = {row["category_code"]: row for row in report["by_category"]}
    assert categories["POWER"]["reservation_count"] == 2
    assert categories["POWER"]["cancelled_count"] == 0
    # The two-asset booking attributes to DRILL-1, first by depot then asset.
    assert categories["LIFT"]["reservation_count"] == 5
    assert categories["LIFT"]["cancelled_count"] == 3
    assert categories["LIFT"]["cancellation_rate_percent"] == 60.0
    assert categories["LIFT"]["cancelled_quoted_cents"] == 50000

    months = {row["month"]: row for row in report["by_cancellation_month"]}
    assert months["2026-02"]["cancelled_count"] == 3
    assert months["2026-02"]["share_percent"] == 75.0
    assert months["2026-02"]["cancelled_quoted_cents"] == 50000
    assert months["unknown"]["cancelled_count"] == 1
    weekdays = {row["weekday"]: row for row in report["by_cancellation_weekday"]}
    assert weekdays["monday"]["cancelled_count"] == 2
    assert weekdays["monday"]["cancelled_quoted_cents"] == 35000
    assert weekdays["friday"]["cancelled_count"] == 1
    assert weekdays["sunday"]["cancelled_count"] == 0
    assert weekdays["sunday"]["share_percent"] == 0.0


def test_customers_entries_limit_and_rows(store: Store) -> None:
    _seed(store)
    report = cancellation_report(store, START, END)
    customers = report["by_customer"]
    assert [row["customer_code"] for row in customers] == ["CUST-1", "CUST-2", "CUST-3"]
    first, second, third = customers
    assert first["reservation_count"] == 3
    assert first["cancelled_count"] == 2
    assert first["cancellation_rate_percent"] == 66.67
    assert first["quoted_cents"] == 55000
    assert first["cancelled_quoted_cents"] == 35000
    assert first["cancelled_quoted_share_percent"] == 63.64
    assert first["cancelled_deposit_cents"] == 90000
    assert first["released_asset_days"] == 5.0
    assert first["cancelled_quoted_per_released_asset_day_cents"] == 7000.0
    assert first["notice"]["mean_seconds"] == 10800.0
    assert first["notice"]["median_seconds"] == 10800.0
    assert second["cancelled_quoted_share_percent"] == 68.75
    assert second["released_asset_days"] == 3.0
    assert second["cancelled_quoted_per_released_asset_day_cents"] == 7333.33
    assert third["blocked"] is True
    assert third["cancelled_count"] == 0
    assert report["repeat_canceller_count"] == 2
    assert [row["customer_code"] for row in report["repeat_cancellers"]] == [
        "CUST-1",
        "CUST-2",
    ]

    cancellations = report["cancellations"]
    assert [row["notice_seconds"] for row in cancellations] == [
        -21600,
        43200,
        1296000,
        None,
    ]
    assert cancellations[1]["asset_codes"] == ["DRILL-1", "GEN-1"]
    assert cancellations[1]["depot_code"] == "NORTH"
    assert cancellations[1]["category_code"] == "LIFT"
    assert cancellations[1]["cancelled_from"] == "confirmed"
    assert cancellations[1]["age_at_cancellation_seconds"] == 734400
    assert cancellations[1]["confirmed_age_at_cancellation_seconds"] == 730800
    assert cancellations[3]["notice_bucket"] == "unknown_notice"
    assert [row["notice_seconds"] for row in report["shortest_notice"]] == [
        -21600,
        43200,
        1296000,
    ]

    limited = cancellation_report(store, START, END, limit=1)
    assert limited["cancellation_count"] == 1
    assert limited["truncated"] is True
    assert limited["totals"]["cancelled_count"] == 4
    assert limited["cancellations"][0]["notice_seconds"] == -21600

    rows = cancellation_rows(report)
    assert rows[0]["customer_code"] == "CUST-1"
    assert rows[0]["cancellation_rate_percent"] == 66.67
    assert rows[0]["released_asset_days"] == 5.0
    assert rows[0]["mean_notice_seconds"] == 10800.0
    assert rows[1]["median_notice_seconds"] == 1296000.0
    with raises_code(ValidationError, "bad_report"):
        cancellation_rows({"by_customer": [{"nope": 1}]})
    with raises_code(ValidationError, "bad_report"):
        cancellation_rows({})


def test_filters_single_customer_and_offset(store: Store) -> None:
    _seed(store)
    north = cancellation_report(store, START, END, depot_code="NORTH")
    assert north["totals"]["reservation_count"] == 4
    assert north["totals"]["cancelled_count"] == 1
    lift = cancellation_report(store, START, END, category_code="LIFT")
    assert lift["totals"]["reservation_count"] == 5
    assert lift["totals"]["cancelled_count"] == 3

    single = customer_cancellations(store, "CUST-2", START, END)
    assert single["customer_code"] == "CUST-2"
    assert single["cancelled_count"] == 2
    assert single["cancelled_quoted_cents"] == 22000
    quiet = customer_cancellations(store, "CUST-4", START, END)
    assert quiet["reservation_count"] == 0
    assert quiet["cancellation_rate_percent"] is None
    assert quiet["notice"]["count"] == 0
    assert quiet["notice"]["mean_seconds"] is None

    offset = cancellation_report(store, "2026-02-01T01:00:00+01:00", "2026-03-01T01:00:00+01:00")
    assert offset["totals"] == cancellation_report(store, START, END)["totals"]


def test_empty_read_only_and_validation(store: Store) -> None:
    _seed(store)
    before = audit_count(store)
    cancellation_report(store, START, END)
    assert audit_count(store) == before

    empty = cancellation_report(store, "2027-01-01T00:00:00Z", "2027-02-01T00:00:00Z")
    assert empty["totals"]["reservation_count"] == 0
    assert empty["totals"]["cancellation_rate_percent"] is None
    assert empty["totals"]["released_asset_days"] == 0.0
    assert empty["totals"]["cancelled_quoted_per_released_asset_day_cents"] is None
    assert empty["by_customer"] == []
    assert empty["cancellations"] == []
    assert empty["truncated"] is False

    with raises_code(ValidationError, "bad_window"):
        cancellation_report(store, END, START)
    with raises_code(ValidationError, "bad_window"):
        cancellation_report(store, START, START)
    with raises_code(ValidationError, "bad_time"):
        cancellation_report(store, "2026-02-01T00:00:00.500Z", END)
    with raises_code(ValidationError, "bad_time"):
        cancellation_report(store, "2026-02-01T00:00:00", END)
    with raises_code(ValidationError, "bad_int"):
        cancellation_report(store, START, END, limit=0)
    with raises_code(ValidationError, "bad_int"):
        cancellation_report(store, START, END, limit=True)  # type: ignore[arg-type]
    with raises_code(ValidationError, "bad_int"):
        cancellation_report(store, START, END, limit=10**5000)
    with raises_code(NotFoundError, "customer_not_found"):
        cancellation_report(store, START, END, customer_code="NOPE")
    with raises_code(NotFoundError, "depot_not_found"):
        cancellation_report(store, START, END, depot_code="NOPE")
    with raises_code(NotFoundError, "category_not_found"):
        cancellation_report(store, START, END, category_code="NOPE")
    with raises_code(NotFoundError, "customer_not_found"):
        customer_cancellations(store, "NOPE", START, END)


@pytest.mark.parametrize("limit", [1, 4, 1000])
def test_limit_boundaries(store: Store, limit: int) -> None:
    _seed(store)
    report = cancellation_report(store, START, END, limit=limit)
    assert report["cancellation_count"] == min(limit, 4)
    assert report["truncated"] is (limit < 4)
