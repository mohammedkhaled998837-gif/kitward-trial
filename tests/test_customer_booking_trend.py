"""Customer booking trend over calendar months, exact."""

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
    raises_code,
)
from kitward.customer_booking_trend import (
    customer_booking_trend,
    customer_booking_trend_report,
    customer_booking_trend_rows,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

UTC = timezone.utc
START = "2026-01-01T00:00:00Z"
END = "2026-07-01T00:00:00Z"
MONTH_DAYS = (31, 28, 31, 30, 31, 30)
ALPHA_STATUSES = (
    ("confirmed",),
    ("confirmed", "cancelled"),
    ("confirmed", "confirmed", "draft"),
    ("confirmed",) * 4,
    ("confirmed",) * 4 + ("fulfilled",),
    ("confirmed",) * 5 + ("expired",),
)


def seed_world(store: Store) -> None:
    """Jan-Jun 2026: ALPHA books 1..6 a month, blocked BETA 6..1, EMPTY none."""
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    lift = insert_category(store, "LIFT")
    alpha = insert_customer(store, "ALPHA")
    beta = insert_customer(store, "BETA", blocked=1)
    insert_customer(store, "EMPTY")
    gen = insert_asset(store, "GEN-1", north, power)
    saw = insert_asset(store, "SAW-1", south, lift)
    for month in range(1, 7):
        for status in ALPHA_STATUSES[month - 1]:
            book_reservation(
                store,
                alpha,
                [(gen, 10000)],
                created=f"2026-{month:02d}-01T00:00:00Z",
                starts=f"2026-{month:02d}-08T00:00:00Z",
                ends=f"2026-{month:02d}-10T00:00:00Z",
                status=status,
                deposit_cents=5000,
            )
        for _ in range(7 - month):
            book_reservation(
                store,
                beta,
                [(saw, 20000)],
                created=f"2026-{month:02d}-01T00:00:00Z",
                starts=f"2026-{month:02d}-01T00:00:00Z",
                ends=f"2026-{month:02d}-02T00:00:00Z",
                status="cancelled",
                quoted_cents=20000,
            )
    # Created outside the window: never part of the cohort.
    book_reservation(
        store,
        alpha,
        [(gen, 10000)],
        created="2025-12-31T00:00:00Z",
        starts="2026-01-08T00:00:00Z",
        ends="2026-01-10T00:00:00Z",
        quoted_cents=999999,
    )
    book_reservation(
        store,
        beta,
        [(saw, 20000)],
        created=END,
        starts="2026-07-02T00:00:00Z",
        ends="2026-07-03T00:00:00Z",
        quoted_cents=999999,
    )


def test_trend_exact(store: Store) -> None:
    seed_world(store)
    before = audit_count(store)
    report = customer_booking_trend_report(store, START, END)
    assert audit_count(store) == before  # read-only proof
    assert report["customer_code"] is None
    assert report["depot_code"] is None
    assert report["category_code"] is None
    totals = report["totals"]
    assert totals["bookings"] == 42
    assert totals["draft"] == 1
    assert totals["confirmed"] == 17
    assert totals["fulfilled"] == 1
    assert totals["cancelled"] == 22
    assert totals["expired"] == 1
    assert totals["converted"] == 18
    assert totals["lost"] == 23
    assert totals["conversion_percent"] == 42.86  # 18/42
    assert totals["lost_percent"] == 54.76  # 23/42
    assert totals["quoted_cents"] == 630000
    assert totals["converted_quoted_cents"] == 180000
    assert totals["deposit_cents"] == 105000
    assert totals["lines"] == 42
    assert totals["assets"] == 2
    assert totals["average_quoted_cents"] == 15000.0
    assert totals["average_lead_days"] == 3.5  # (21*7 + 21*0) / 42
    assert totals["short_lead_bookings"] == 21
    assert totals["average_duration_days"] == 1.5
    assert totals["line_days"] == 63.0
    assert totals["months_touched"] == 6
    assert totals["customers"] == 3
    assert totals["customers_with_bookings"] == 2
    assert totals["blocked_customers_with_bookings"] == 1
    assert totals["fleet_direction"] == "stable"
    assert totals["fleet_slope_bookings_per_month"] == -0.0235
    assert totals["direction_counts"] == {
        "strong_growth": 1,
        "growing": 0,
        "stable": 0,
        "declining": 0,
        "strong_decline": 1,
        "insufficient_data": 0,
        "no_bookings": 1,
    }
    assert totals["fastest_growing_customer"] == "ALPHA"
    assert totals["steepest_declining_customer"] == "BETA"
    assert totals["top_customer"] == "BETA"  # bookings tie, quoted breaks it
    assert totals["top_customer_share_percent"] == 50.0
    assert totals["booking_concentration_hhi"] == 5000.0

    months = report["months"]
    assert [month["label"] for month in months] == [
        "2026-01",
        "2026-02",
        "2026-03",
        "2026-04",
        "2026-05",
        "2026-06",
    ]
    assert [month["exposure_seconds"] for month in months] == [d * 86400 for d in MONTH_DAYS]
    assert all(month["complete"] for month in months)
    assert [month["bookings"] for month in months] == [7] * 6
    assert [month["quoted_cents"] for month in months] == [
        130000,
        120000,
        110000,
        100000,
        90000,
        80000,
    ]
    assert [month["active_customers"] for month in months] == [2] * 6
    assert months[0]["name"] == "January"
    assert months[0]["rate_bookings_per_30_days"] == 6.7742  # 7*30/31
    assert months[1]["rate_bookings_per_30_days"] == 7.5  # 7*30/28

    entries = by_code(report["customers"], "customer_code")
    assert [entry["customer_code"] for entry in report["customers"]] == [
        "BETA",
        "ALPHA",
        "EMPTY",
    ]
    alpha = entries["ALPHA"]
    assert alpha["rank"] == 2
    assert alpha["blocked"] is False
    assert alpha["bookings"] == 21
    assert alpha["converted"] == 18
    assert alpha["lost"] == 2
    assert alpha["conversion_percent"] == 85.71  # 18/21
    assert alpha["lost_percent"] == 9.52  # 2/21
    assert alpha["quoted_cents"] == 210000
    assert alpha["converted_quoted_cents"] == 180000
    assert alpha["deposit_cents"] == 105000
    assert alpha["share_percent"] == 50.0
    assert alpha["quoted_share_percent"] == 33.33
    assert alpha["average_quoted_cents"] == 10000.0
    assert alpha["average_lead_days"] == 7.0
    assert alpha["short_lead_bookings"] == 0
    assert alpha["average_duration_days"] == 2.0
    assert alpha["line_days"] == 42.0
    assert alpha["lines"] == 21
    assert alpha["assets"] == 1
    assert alpha["last_booking_at"] == "2026-06-01T00:00:00Z"
    assert alpha["mean_bookings_per_30_days"] == 3.4807  # 21*30/181
    assert alpha["slope_bookings_per_month"] == 0.9813
    assert alpha["slope_percent_of_mean"] == 28.19
    assert alpha["quoted_slope_cents_per_month"] == 9813.03
    assert alpha["direction"] == "strong_growth"
    assert alpha["active_months"] == 6
    assert alpha["longest_active_streak"] == 6
    assert alpha["longest_silent_streak"] == 0
    assert alpha["half_rate_change_percent"] == 147.25
    assert alpha["first_half_share_percent"] == 28.57  # 6/21
    assert alpha["second_half_share_percent"] == 71.43  # 15/21
    assert alpha["share_shift_points"] == 42.86
    assert alpha["first_half_conversion_percent"] == 66.67  # 4/6
    assert alpha["second_half_conversion_percent"] == 93.33  # 14/15
    assert alpha["conversion_shift_points"] == 26.67
    assert alpha["recent_momentum_percent"] == 147.25
    assert alpha["coefficient_of_variation_percent"] == 48.29
    assert alpha["peak_month"] == "2026-06"
    assert alpha["trough_month"] == "2026-01"
    assert alpha["reasons"] == [
        "bookings_growing",
        "share_gaining",
        "recent_surge",
        "majority_of_bookings",
    ]
    assert [month["bookings"] for month in alpha["months"]] == [1, 2, 3, 4, 5, 6]
    assert alpha["months"][0]["share_percent"] == 14.29  # 1/7
    assert alpha["months"][5]["share_percent"] == 85.71  # 6/7
    assert alpha["months"][1]["conversion_percent"] == 50.0
    assert alpha["months"][1]["lost_percent"] == 50.0
    assert alpha["months"][0]["rate_bookings_per_30_days"] == 0.9677  # 30/31

    beta = entries["BETA"]
    assert beta["rank"] == 1
    assert beta["blocked"] is True
    assert beta["bookings"] == 21
    assert beta["converted"] == 0
    assert beta["lost"] == 21
    assert beta["conversion_percent"] == 0.0
    assert beta["lost_percent"] == 100.0
    assert beta["quoted_cents"] == 420000
    assert beta["quoted_share_percent"] == 66.67
    assert beta["average_lead_days"] == 0.0
    assert beta["short_lead_bookings"] == 21
    assert beta["slope_bookings_per_month"] == -1.0048
    assert beta["slope_percent_of_mean"] == -28.87
    assert beta["direction"] == "strong_decline"
    assert beta["half_rate_change_percent"] == -60.44
    assert beta["share_shift_points"] == -42.86
    assert beta["first_half_conversion_percent"] == 0.0
    assert beta["conversion_shift_points"] == 0.0
    assert beta["recent_momentum_percent"] == -60.44
    assert beta["coefficient_of_variation_percent"] == 49.36
    assert beta["peak_month"] == "2026-01"
    assert beta["trough_month"] == "2026-06"
    assert beta["reasons"] == [
        "blocked_customer",
        "bookings_declining",
        "share_losing",
        "recent_drop",
        "majority_of_bookings",
        "high_cancellation",
        "no_conversion",
    ]

    empty = entries["EMPTY"]
    assert empty["rank"] == 3
    assert empty["bookings"] == 0
    assert empty["share_percent"] == 0.0
    assert empty["conversion_percent"] is None
    assert empty["average_quoted_cents"] is None
    assert empty["last_booking_at"] is None
    assert empty["direction"] == "no_bookings"
    assert empty["slope_bookings_per_month"] == 0.0
    assert empty["slope_percent_of_mean"] is None
    assert empty["half_rate_change_percent"] is None
    assert empty["recent_momentum_percent"] is None
    assert empty["peak_month"] is None
    assert empty["reasons"] == ["no_bookings"]
    # Customer months reconcile to the fleet month and the total.
    for position in range(6):
        assert sum(e["months"][position]["bookings"] for e in entries.values()) == 7
        assert (
            sum(e["months"][position]["quoted_cents"] for e in entries.values())
            == (months[position]["quoted_cents"])
        )
    assert sum(e["bookings"] for e in entries.values()) == 42


def test_filters_limit_and_single(store: Store) -> None:
    seed_world(store)
    north = customer_booking_trend_report(store, START, END, depot_code="NORTH")
    assert north["depot_code"] == "NORTH"
    assert north["totals"]["bookings"] == 21
    assert north["totals"]["top_customer"] == "ALPHA"
    assert north["totals"]["top_customer_share_percent"] == 100.0
    assert north["totals"]["booking_concentration_hhi"] == 10000.0
    assert north["totals"]["blocked_customers_with_bookings"] == 0
    entries = by_code(north["customers"], "customer_code")
    assert entries["ALPHA"]["share_percent"] == 100.0
    assert entries["ALPHA"]["share_shift_points"] == 0.0
    assert entries["BETA"]["direction"] == "no_bookings"
    assert entries["BETA"]["reasons"] == ["blocked_customer", "no_bookings"]

    lift = customer_booking_trend_report(store, START, END, category_code="LIFT")
    assert lift["totals"]["bookings"] == 21
    assert lift["totals"]["quoted_cents"] == 420000
    assert by_code(lift["customers"], "customer_code")["ALPHA"]["bookings"] == 0

    limited = customer_booking_trend_report(store, START, END, limit=1)
    assert [entry["customer_code"] for entry in limited["customers"]] == ["BETA"]
    assert limited["totals"]["bookings"] == 42  # limit caps the list only

    only = customer_booking_trend_report(store, START, END, customer_code="ALPHA")
    assert [entry["customer_code"] for entry in only["customers"]] == ["ALPHA"]
    assert only["customers"][0]["rank"] == 2  # fleet rank kept
    assert only["totals"]["bookings"] == 42

    single = customer_booking_trend(store, "ALPHA", START, END)
    assert single["customer_code"] == "ALPHA"
    assert single["rank"] == 2
    assert single["fleet_bookings"] == 42
    assert single["bookings"] == 21
    with raises_code(NotFoundError, "customer_not_found"):
        customer_booking_trend(store, "NOPE", START, END)

    rows = customer_booking_trend_rows(customer_booking_trend_report(store, START, END))
    assert len(rows) == 18
    assert sum(int(row["bookings"]) for row in rows) == 42
    alpha_june = [r for r in rows if r["customer_code"] == "ALPHA" and r["label"] == "2026-06"]
    assert alpha_june[0]["bookings"] == 6
    assert alpha_june[0]["converted"] == 5
    assert alpha_june[0]["direction"] == "strong_growth"
    with raises_code(ValidationError, "bad_report"):
        customer_booking_trend_rows({"customers": [{"customer_code": "X"}]})
    with raises_code(ValidationError, "bad_report"):
        customer_booking_trend_rows({})


def test_scope_and_line_less(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    lift = insert_category(store, "LIFT")
    cust = insert_customer(store, "CUST-1")
    gen = insert_asset(store, "GEN-1", north, power)
    saw = insert_asset(store, "SAW-1", south, lift)
    # One cross-depot booking and one line-less booking, both in January.
    book_reservation(
        store,
        cust,
        [(gen, 10000), (saw, 20000)],
        created="2026-01-05T00:00:00Z",
        starts="2026-01-12T00:00:00Z",
        ends="2026-01-14T00:00:00Z",
        quoted_cents=60000,
        deposit_cents=9000,
    )
    book_reservation(
        store,
        cust,
        [],
        created="2026-01-06T00:00:00Z",
        starts="2026-01-13T00:00:00Z",
        ends="2026-01-14T00:00:00Z",
        status="draft",
        quoted_cents=7000,
    )
    report = customer_booking_trend_report(store, START, "2026-02-01T00:00:00Z")
    entry = report["customers"][0]
    assert entry["bookings"] == 2
    assert entry["lines"] == 2
    assert entry["assets"] == 2
    assert entry["quoted_cents"] == 67000
    assert entry["direction"] == "insufficient_data"
    assert entry["reasons"] == ["majority_of_bookings", "draft_heavy"]

    north_only = customer_booking_trend_report(
        store, START, "2026-02-01T00:00:00Z", depot_code="NORTH"
    )
    scoped = north_only["customers"][0]
    assert scoped["bookings"] == 1  # line-less booking falls out of scope
    assert scoped["lines"] == 1  # only the in-scope line counts
    assert scoped["assets"] == 1
    assert scoped["quoted_cents"] == 60000  # whole booking quoted figure
    assert scoped["deposit_cents"] == 9000
    assert scoped["line_days"] == 2.0


def test_partial_offset_and_empty(store: Store) -> None:
    seed_world(store)
    partial = customer_booking_trend_report(store, "2026-01-15T00:00:00Z", "2026-03-15T00:00:00Z")
    assert [month["label"] for month in partial["months"]] == ["2026-01", "2026-02", "2026-03"]
    assert [month["complete"] for month in partial["months"]] == [False, True, False]
    # Cohort is by creation: January bookings were created on the 1st,
    # before the window, so only February and March cohorts appear.
    assert [month["bookings"] for month in partial["months"]] == [0, 7, 7]
    assert partial["totals"]["bookings"] == 14

    offset = customer_booking_trend_report(
        store, "2026-01-01T02:00:00+02:00", "2026-07-01T02:00:00+02:00"
    )
    plain = customer_booking_trend_report(store, START, END)
    assert offset["totals"] == plain["totals"]
    assert offset["starts_at"] == plain["starts_at"]


def test_empty_store(store: Store) -> None:
    report = customer_booking_trend_report(store, START, END)
    assert report["customers"] == []
    assert report["totals"]["bookings"] == 0
    assert report["totals"]["conversion_percent"] is None
    assert report["totals"]["fleet_direction"] == "no_bookings"
    assert report["totals"]["top_customer"] is None
    assert report["totals"]["booking_concentration_hhi"] is None
    assert [month["bookings"] for month in report["months"]] == [0] * 6


def test_validation(store: Store) -> None:
    seed_world(store)
    assert_trend_validation(customer_booking_trend_report, store, START, END)
    with raises_code(NotFoundError, "customer_not_found"):
        customer_booking_trend_report(store, START, END, customer_code="NOPE")
    with raises_code(NotFoundError, "depot_not_found"):
        customer_booking_trend_report(store, START, END, depot_code="NOPE")
    with raises_code(NotFoundError, "category_not_found"):
        customer_booking_trend_report(store, START, END, category_code="NOPE")
    with raises_code(ValidationError, "bad_code"):
        customer_booking_trend_report(store, START, END, customer_code="bad code!")
    # Aware datetime bounds in another offset normalise to UTC.
    aware = customer_booking_trend_report(
        store,
        datetime(2026, 1, 1, tzinfo=UTC),
        datetime(2026, 7, 1, tzinfo=UTC),
    )
    assert aware["totals"]["bookings"] == 42


@pytest.mark.parametrize("limit", [1, 1000])
def test_limit_bounds(store: Store, limit: int) -> None:
    seed_world(store)
    report = customer_booking_trend_report(store, START, END, limit=limit)
    assert len(report["customers"]) == min(limit, 3)
    assert report["totals"]["bookings"] == 42
