"""Category booking trend over calendar months, exact."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from conftest import (
    assert_trend_validation,
    audit_count,
    book_reservation,
    by_code,
    insert_asset,
    insert_category,
    insert_customer,
    insert_depot,
    month_field,
    raises_code,
)
from kitward.category_booking_trend import (
    category_booking_trend,
    category_booking_trend_report,
    category_booking_trend_rows,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

DAY = 86400
START = "2026-01-01T00:00:00Z"
END = "2026-07-01T00:00:00Z"
MONTH_DAYS = (31, 28, 31, 30, 31, 30)


def seed_world(store: Store) -> None:
    """Jan-Jun 2026: POWER books 1..6 a month, LIFT 6..1, EMPTY none.

    Every booking is created on the first, starts seven days later and
    runs two days. POWER always confirms at 200.00; LIFT quotes 50.00
    with exactly one cancellation a month.
    """
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    lift = insert_category(store, "LIFT")
    insert_category(store, "EMPTY")
    customer = insert_customer(store, "CUST-1")
    gen = insert_asset(store, "GEN-1", north, power)
    saw = insert_asset(store, "SAW-1", south, lift)
    for month in range(1, 7):
        for _ in range(month):
            book_reservation(
                store,
                customer,
                [(gen, 10000)],
                created=f"2026-{month:02d}-01T00:00:00Z",
                starts=f"2026-{month:02d}-08T00:00:00Z",
                ends=f"2026-{month:02d}-10T00:00:00Z",
                quoted_cents=20000,
            )
        for index in range(7 - month):
            book_reservation(
                store,
                customer,
                [(saw, 2500)],
                created=f"2026-{month:02d}-01T00:00:00Z",
                starts=f"2026-{month:02d}-08T00:00:00Z",
                ends=f"2026-{month:02d}-10T00:00:00Z",
                status="cancelled" if index == 0 else "confirmed",
                quoted_cents=5000,
            )
    # Created outside the window: never pulled into the cohort.
    book_reservation(
        store,
        customer,
        [(gen, 10000)],
        created="2025-12-01T00:00:00Z",
        starts="2026-01-08T00:00:00Z",
        ends="2026-01-10T00:00:00Z",
        quoted_cents=20000,
    )
    book_reservation(
        store,
        customer,
        [(saw, 2500)],
        created="2026-07-01T00:00:00Z",
        starts="2026-07-08T00:00:00Z",
        ends="2026-07-10T00:00:00Z",
        quoted_cents=5000,
    )


def test_trend_exact(store: Store) -> None:
    seed_world(store)
    before = audit_count(store)
    report = category_booking_trend_report(store, START, END)
    assert audit_count(store) == before  # read-only proof
    assert report["totals"] == {
        "bookings": 42,
        "attributed_bookings": 42,
        "unattributed_bookings": 0,
        "unattributed_quoted_cents": 0,
        "lines": 42,
        "customers": 1,
        "draft": 0,
        "confirmed": 36,
        "fulfilled": 0,
        "cancelled": 6,
        "expired": 0,
        "converted": 36,
        "conversion_percent": 85.71,
        "cancellation_percent": 14.29,
        "quoted_cents": 525000,
        "quoted_share_cents": 525000,
        "months_touched": 6,
        "complete_months": 6,
        "categories": 3,
        "categories_with_bookings": 2,
        "fleet_direction": "stable",
        "fleet_slope_bookings_per_day_per_month": -0.0008,
        "fleet_slope_percent_of_mean": -0.34,
        "direction_counts": {
            "strong_growth": 1,
            "growing": 0,
            "stable": 0,
            "declining": 0,
            "strong_decline": 1,
            "insufficient_data": 0,
            "no_bookings": 1,
        },
        "fastest_growing_category": "POWER",
        "steepest_declining_category": "LIFT",
    }
    months = report["months"]
    assert month_field(months, "label") == [
        "2026-01",
        "2026-02",
        "2026-03",
        "2026-04",
        "2026-05",
        "2026-06",
    ]
    assert month_field(months, "exposure_seconds") == [d * DAY for d in MONTH_DAYS]
    assert all(month_field(months, "complete"))
    assert month_field(months, "bookings") == [7] * 6
    assert month_field(months, "attributed_bookings") == [7] * 6
    assert month_field(months, "unattributed_bookings") == [0] * 6
    assert month_field(months, "confirmed") == [6] * 6
    assert month_field(months, "cancelled") == [1] * 6
    assert month_field(months, "conversion_percent") == [85.71] * 6
    assert month_field(months, "quoted_cents") == [
        50000,
        65000,
        80000,
        95000,
        110000,
        125000,
    ]
    assert months[0]["name"] == "January"
    assert months[0]["rate"] == 0.2258  # 7/31
    assert months[1]["rate"] == 0.25  # 7/28
    assert months[0]["share_percent"] is None
    assert months[0]["average_lead_days"] == 7.0
    assert months[0]["average_duration_days"] == 2.0

    entries = by_code(report["categories"], "category_code")
    # Equal bookings rank by quoted cents, so POWER precedes LIFT.
    assert month_field(report["categories"], "category_code") == [
        "POWER",
        "LIFT",
        "EMPTY",
    ]
    power = entries["POWER"]
    assert power["rank"] == 1
    assert power["bookings"] == 21
    assert power["lines"] == 21
    assert power["customers"] == 1
    assert power["share_percent"] == 50.0
    assert power["confirmed"] == 21
    assert power["converted"] == 21
    assert power["conversion_percent"] == 100.0
    assert power["cancellation_percent"] == 0.0
    assert power["quoted_cents"] == 420000
    assert power["converted_quoted_cents"] == 420000
    assert power["draft_quoted_cents"] == 0
    assert power["lost_quoted_cents"] == 0
    assert power["average_quoted_cents"] == 20000.0
    assert power["average_lead_days"] == 7.0
    assert power["average_duration_days"] == 2.0
    assert power["mean_bookings_per_day"] == 0.116  # 21/181
    assert power["slope_bookings_per_day_per_month"] == 0.0327
    assert power["intercept_bookings_per_day"] == 0.0341
    assert power["slope_percent_of_mean"] == 28.19
    assert power["direction"] == "strong_growth"
    assert power["active_months"] == 6
    assert power["longest_active_streak"] == 6
    assert power["longest_silent_streak"] == 0
    assert power["first_half_rate"] == 0.0667  # 6/90
    assert power["second_half_rate"] == 0.1648  # 15/91
    assert power["half_rate_change_percent"] == 147.25
    assert power["first_half_share_percent"] == 28.57  # 6/21
    assert power["second_half_share_percent"] == 71.43  # 15/21
    assert power["share_shift_points"] == 42.86
    assert power["recent_momentum_percent"] == 147.25
    assert power["volatility_rate"] == 0.0559
    assert power["coefficient_of_variation_percent"] == 48.29
    assert power["peak_month"] == "2026-06"
    assert power["peak_rate"] == 0.2  # 6/30
    assert power["trough_month"] == "2026-01"
    assert power["trough_rate"] == 0.0323  # 1/31
    assert power["reasons"] == ["bookings_growing", "share_gaining", "recent_surge"]
    assert month_field(power["months"], "bookings") == [1, 2, 3, 4, 5, 6]
    assert power["months"][0]["share_percent"] == 14.29  # 1/7
    assert power["months"][5]["share_percent"] == 85.71  # 6/7
    assert month_field(power["months"], "quoted_cents") == [
        20000,
        40000,
        60000,
        80000,
        100000,
        120000,
    ]

    lift = entries["LIFT"]
    assert lift["rank"] == 2
    assert lift["bookings"] == 21
    assert lift["confirmed"] == 15
    assert lift["cancelled"] == 6
    assert lift["converted"] == 15
    assert lift["conversion_percent"] == 71.43
    assert lift["cancellation_percent"] == 28.57
    assert lift["quoted_cents"] == 105000
    assert lift["converted_quoted_cents"] == 75000
    assert lift["lost_quoted_cents"] == 30000
    assert lift["average_quoted_cents"] == 5000.0
    assert lift["slope_bookings_per_day_per_month"] == -0.0335
    assert lift["intercept_bookings_per_day"] == 0.2002
    assert lift["slope_percent_of_mean"] == -28.87
    assert lift["direction"] == "strong_decline"
    assert lift["first_half_rate"] == 0.1667  # 15/90
    assert lift["second_half_rate"] == 0.0659  # 6/91
    assert lift["half_rate_change_percent"] == -60.44
    assert lift["share_shift_points"] == -42.86
    assert lift["recent_momentum_percent"] == -60.44
    assert lift["volatility_rate"] == 0.0575
    assert lift["coefficient_of_variation_percent"] == 49.36
    assert lift["peak_month"] == "2026-01"
    assert lift["peak_rate"] == 0.1935  # 6/31
    assert lift["trough_month"] == "2026-06"
    assert lift["trough_rate"] == 0.0333  # 1/30
    assert lift["reasons"] == [
        "bookings_declining",
        "share_losing",
        "recent_drop",
        "high_cancellation",
    ]
    assert month_field(lift["months"], "conversion_percent") == [
        83.33,
        80.0,
        75.0,
        66.67,
        50.0,
        0.0,
    ]

    empty = entries["EMPTY"]
    assert empty["rank"] == 3
    assert empty["bookings"] == 0
    assert empty["share_percent"] == 0.0
    assert empty["direction"] == "no_bookings"
    assert empty["slope_bookings_per_day_per_month"] == 0.0
    assert empty["slope_percent_of_mean"] is None
    assert empty["conversion_percent"] is None
    assert empty["average_quoted_cents"] is None
    assert empty["half_rate_change_percent"] is None
    assert empty["recent_momentum_percent"] is None
    assert empty["peak_month"] is None
    assert empty["reasons"] == ["no_bookings"]
    # Category months reconcile to the fleet month and the total.
    for position in range(6):
        assert sum(entry["months"][position]["bookings"] for entry in entries.values()) == 7
    assert sum(entry["bookings"] for entry in entries.values()) == 42
    assert sum(entry["quoted_cents"] for entry in entries.values()) == 525000


def test_depot_filter_limit_and_single(store: Store) -> None:
    seed_world(store)
    north = category_booking_trend_report(store, START, END, depot_code="NORTH")
    assert north["depot_code"] == "NORTH"
    assert north["totals"]["bookings"] == 21
    assert north["totals"]["quoted_cents"] == 420000
    assert north["totals"]["fastest_growing_category"] == "POWER"
    entries = by_code(north["categories"], "category_code")
    assert entries["POWER"]["share_percent"] == 100.0
    assert entries["POWER"]["share_shift_points"] == 0.0
    assert entries["LIFT"]["direction"] == "no_bookings"
    assert entries["LIFT"]["bookings"] == 0

    limited = category_booking_trend_report(store, START, END, limit=1)
    assert month_field(limited["categories"], "category_code") == ["POWER"]
    assert limited["totals"]["bookings"] == 42
    assert limited["totals"]["categories"] == 3

    single = category_booking_trend(store, "LIFT", START, END)
    assert single["rank"] == 2
    assert single["direction"] == "strong_decline"
    assert single["fleet_bookings"] == 42
    assert single["attributed_bookings"] == 42
    quiet = category_booking_trend(store, "EMPTY", START, END)
    assert quiet["direction"] == "no_bookings"
    with raises_code(NotFoundError, "category_not_found"):
        category_booking_trend(store, "NOPE", START, END)
    with raises_code(NotFoundError, "depot_not_found"):
        category_booking_trend_report(store, START, END, depot_code="NOPE")

    rows = category_booking_trend_rows(category_booking_trend_report(store, START, END))
    assert len(rows) == 18  # three categories by six months
    assert rows[0] == {
        "category_code": "POWER",
        "rank": 1,
        "direction": "strong_growth",
        "label": "2026-01",
        "bookings": 1,
        "lines": 1,
        "customers": 1,
        "converted": 1,
        "conversion_percent": 100.0,
        "cancelled": 0,
        "rate": 0.0323,
        "share_percent": 14.29,
        "quoted_cents": 20000,
    }
    assert sum(row["bookings"] for row in rows) == 42
    assert sum(row["quoted_cents"] for row in rows) == 525000
    with raises_code(ValidationError, "bad_report"):
        category_booking_trend_rows({})
    with raises_code(ValidationError, "bad_report"):
        category_booking_trend_rows({"categories": [{"category_code": "X"}]})


def test_cross_category_and_unattributed(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    lift = insert_category(store, "LIFT")
    customer = insert_customer(store, "CUST-1")
    gen = insert_asset(store, "GEN-1", north, power)
    saw = insert_asset(store, "SAW-1", south, lift)
    # One hire touching both categories; the odd cent lands on the
    # first line by depot code (NORTH before SOUTH).
    book_reservation(
        store,
        customer,
        [(saw, 2500), (gen, 10000)],
        created="2026-01-01T00:00:00Z",
        starts="2026-01-08T00:00:00Z",
        ends="2026-01-10T00:00:00Z",
        quoted_cents=10001,
    )
    # A line-less booking is unattributed, never invented a category.
    book_reservation(
        store,
        customer,
        [],
        created="2026-01-02T00:00:00Z",
        starts="2026-01-09T00:00:00Z",
        ends="2026-01-10T00:00:00Z",
        status="draft",
        quoted_cents=777,
    )
    report = category_booking_trend_report(store, START, "2026-02-01T00:00:00Z")
    entries = by_code(report["categories"], "category_code")
    assert entries["POWER"]["bookings"] == 1
    assert entries["POWER"]["quoted_cents"] == 5001
    assert entries["POWER"]["share_percent"] == 50.0
    assert entries["POWER"]["direction"] == "insufficient_data"
    assert entries["LIFT"]["bookings"] == 1
    assert entries["LIFT"]["quoted_cents"] == 5000
    assert report["months"][0]["bookings"] == 2
    assert report["months"][0]["attributed_bookings"] == 2
    assert report["months"][0]["unattributed_bookings"] == 1
    assert report["totals"]["bookings"] == 2
    assert report["totals"]["attributed_bookings"] == 2
    assert report["totals"]["unattributed_bookings"] == 1
    assert report["totals"]["unattributed_quoted_cents"] == 777
    assert report["totals"]["quoted_cents"] == 10778
    assert report["totals"]["quoted_share_cents"] == 10001
    assert report["totals"]["draft"] == 1
    assert report["totals"]["conversion_percent"] == 50.0

    south_only = category_booking_trend_report(
        store, START, "2026-02-01T00:00:00Z", depot_code="SOUTH"
    )
    south_entries = by_code(south_only["categories"], "category_code")
    assert south_only["totals"]["bookings"] == 1
    assert south_only["totals"]["quoted_cents"] == 10001
    assert south_only["totals"]["quoted_share_cents"] == 5000
    assert south_entries["LIFT"]["quoted_cents"] == 5000
    assert south_entries["POWER"]["direction"] == "no_bookings"


def test_partial_months_and_insufficient_data(store: Store) -> None:
    depot = insert_depot(store, "NORTH")
    category = insert_category(store, "POWER")
    customer = insert_customer(store, "CUST-1")
    gen = insert_asset(store, "GEN-1", depot, category)
    book_reservation(
        store,
        customer,
        [(gen, 10000)],
        created="2026-01-20T00:00:00Z",
        starts="2026-01-27T00:00:00Z",
        ends="2026-01-29T00:00:00Z",
        quoted_cents=20000,
    )
    book_reservation(
        store,
        customer,
        [(gen, 10000)],
        created="2026-02-10T00:00:00Z",
        starts="2026-02-17T00:00:00Z",
        ends="2026-02-19T00:00:00Z",
        quoted_cents=20000,
    )
    report = category_booking_trend_report(store, "2026-01-15T00:00:00Z", "2026-02-15T00:00:00Z")
    assert month_field(report["months"], "exposure_seconds") == [17 * DAY, 14 * DAY]
    assert month_field(report["months"], "complete") == [False, False]
    assert report["totals"]["complete_months"] == 0
    assert report["totals"]["bookings"] == 2
    power = report["categories"][0]
    assert month_field(power["months"], "bookings") == [1, 1]
    assert power["months"][0]["rate"] == 0.0588  # 1/17
    assert power["months"][1]["rate"] == 0.0714  # 1/14
    assert power["direction"] == "insufficient_data"  # under three months
    assert power["recent_momentum_percent"] is None
    assert power["first_half_share_percent"] == 100.0
    assert power["second_half_share_percent"] == 100.0
    assert power["share_shift_points"] == 0.0
    assert power["peak_month"] == "2026-02"
    assert power["trough_month"] == "2026-01"


def test_empty_store(store: Store) -> None:
    report = category_booking_trend_report(store, START, "2026-04-01T00:00:00Z")
    assert report["categories"] == []
    assert report["totals"]["bookings"] == 0
    assert report["totals"]["months_touched"] == 3
    assert report["totals"]["fleet_direction"] == "no_bookings"
    assert report["totals"]["fastest_growing_category"] is None
    assert report["totals"]["steepest_declining_category"] is None
    assert category_booking_trend_rows(report) == []


def test_validation(store: Store) -> None:
    seed_world(store)
    assert_trend_validation(category_booking_trend_report, store, START, END)
    with raises_code(ValidationError, "bad_time"):
        category_booking_trend_report(
            store, datetime(2026, 1, 1, microsecond=1, tzinfo=timezone.utc), END
        )
    # An offset instant naming the same window answers identically.
    shifted = category_booking_trend_report(
        store, "2026-01-01T02:00:00+02:00", "2026-07-01T02:00:00+02:00"
    )
    plain = category_booking_trend_report(store, START, END)
    assert shifted == plain


@pytest.mark.parametrize("limit", [1, 2, 3])
def test_limit_bounds(store: Store, limit: int) -> None:
    seed_world(store)
    report = category_booking_trend_report(store, START, END, limit=limit)
    assert len(report["categories"]) == limit
    assert report["totals"]["bookings"] == 42
