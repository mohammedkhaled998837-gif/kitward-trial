"""Depot booking trend over calendar months, exact."""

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
from kitward.depot_booking_trend import (
    depot_booking_trend,
    depot_booking_trend_report,
    depot_booking_trend_rows,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

UTC = timezone.utc
START = "2026-01-01T00:00:00Z"
END = "2026-07-01T00:00:00Z"


def book(
    store: Store,
    customer: int,
    lines: list[tuple[int, int]],
    month: int,
    *,
    status: str = "confirmed",
    quoted_cents: int,
    rental: str | None = None,
    confirmed_audit: bool = False,
) -> int:
    """One booking created on the 2nd of ``month``; rental out/returned."""
    created = f"2026-{month:02d}-02T09:00:00Z"
    reservation_id = book_reservation(
        store,
        customer,
        lines,
        created=created,
        starts=f"2026-{month:02d}-10T09:00:00Z",
        ends=f"2026-{month:02d}-12T09:00:00Z",
        status=status,
        quoted_cents=quoted_cents,
    )
    if rental is not None:
        store.connection.execute(
            "INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, "
            "status, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (
                reservation_id,
                f"2026-{month:02d}-10T09:00:00Z",
                f"2026-{month:02d}-12T09:00:00Z",
                f"2026-{month:02d}-12T09:00:00Z" if rental == "returned" else None,
                rental,
                created,
            ),
        )
    if confirmed_audit:
        store.connection.execute(
            "INSERT INTO audit_log(actor, action, entity, entity_id, detail, created_at) "
            "VALUES ('tester', 'reservation.confirmed', 'reservation', ?, '', ?)",
            (reservation_id, created),
        )
    return reservation_id


def seed_world(store: Store) -> None:
    """Jan-Jun 2026: NORTH takes 2..12 bookings, SOUTH 12..2, EAST/WEST none."""
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    insert_depot(store, "EAST", active=0)
    west = insert_depot(store, "WEST")
    power = insert_category(store, "POWER")
    lift = insert_category(store, "LIFT")
    customer = insert_customer(store, "CUST-1")
    gen = insert_asset(store, "GEN-1", north, power)
    saw = insert_asset(store, "SAW-1", south, lift)
    insert_asset(store, "OLD-1", west, power, status="retired")
    for month, north_count in enumerate((2, 4, 6, 8, 10, 12), start=1):
        for index in range(north_count):
            # First January booking spans both depots; first line wins.
            lines = [(gen, 10000), (saw, 2500)] if (month, index) == (1, 0) else [(gen, 10000)]
            book(
                store,
                customer,
                lines,
                month,
                status="fulfilled" if (month, index) == (2, 0) else "confirmed",
                quoted_cents=10000,
                rental="returned" if (month, index) == (2, 0) else None,
            )
        for index in range(14 - north_count):
            # One cancellation a month; February's had confirmed first.
            book(
                store,
                customer,
                [(saw, 2500)],
                month,
                status="cancelled" if index == 0 else "confirmed",
                quoted_cents=5000,
                rental="out" if (month, index) == (1, 1) else None,
                confirmed_audit=(month, index) == (2, 0),
            )


def test_trend_exact(store: Store) -> None:
    seed_world(store)
    before = audit_count(store)
    report = depot_booking_trend_report(store, START, END)
    assert audit_count(store) == before  # read-only proof
    assert report["totals"] == {
        "bookings": 84,
        "confirmed": 79,
        "checked_out": 2,
        "quoted_cents": 630000,
        "confirmed_quoted_cents": 605000,
        "returned": 1,
        "out": 1,
        "cancelled": 6,
        "expired": 0,
        "confirmed_pending": 76,
        "draft_pending": 0,
        "months_touched": 6,
        "complete_months": 6,
        "depots": 4,
        "active_depots": 3,
        "depots_with_bookings": 2,
        "unattributed_bookings": 0,
        "confirmation_rate_percent": 94.05,
        "checkout_rate_percent": 2.53,
        "return_rate_percent": 50.0,
        "cancellation_rate_percent": 7.14,
        "average_quoted_cents": 7500.0,
        "fleet_direction": "stable",
        "fleet_slope_bookings_per_day_per_month": -0.0016,
        "fleet_slope_percent_of_mean": -0.34,
        "direction_counts": {
            "strong_growth": 1,
            "growing": 0,
            "stable": 0,
            "declining": 0,
            "strong_decline": 1,
            "insufficient_data": 0,
            "no_bookings": 2,
        },
        "fastest_growing_depot": "NORTH",
        "steepest_declining_depot": "SOUTH",
    }
    # Fleet takes a flat 14 bookings a month; outcomes reconcile.
    assert [month["bookings"] for month in report["months"]] == [14] * 6
    assert [month["cancelled"] for month in report["months"]] == [1] * 6
    assert report["months"][0]["rate_bookings_per_day"] == 0.4516
    assert report["months"][1]["confirmation_rate_percent"] == 100.0

    depots = by_code(report["depots"], "depot_code")
    north = depots["NORTH"]
    assert north["rank"] == 1  # bookings tie broken by quoted cents
    assert north["bookings"] == 42
    assert north["quoted_cents"] == 420000
    assert north["confirmed"] == 42
    assert north["checked_out"] == 1
    assert north["returned"] == 1
    assert north["confirmed_pending"] == 41
    assert north["share_percent"] == 50.0
    assert north["confirmation_rate_percent"] == 100.0
    assert north["checkout_rate_percent"] == 2.38
    assert north["return_rate_percent"] == 100.0
    assert north["cancellation_rate_percent"] == 0.0
    assert north["average_quoted_cents"] == 10000.0
    assert north["bookings_per_rentable_asset"] == 42.0
    assert north["mean_bookings_per_day"] == 0.232
    assert north["slope_bookings_per_day_per_month"] == 0.0654
    assert north["slope_percent_of_mean"] == 28.19
    assert north["direction"] == "strong_growth"
    assert north["first_half_rate"] == 0.1333
    assert north["second_half_rate"] == 0.3297
    assert north["half_rate_change_percent"] == 147.25
    assert north["first_half_share_percent"] == 28.57
    assert north["second_half_share_percent"] == 71.43
    assert north["share_shift_points"] == 42.86
    assert north["recent_momentum_percent"] == 147.25
    assert north["coefficient_of_variation_percent"] == 48.29
    assert north["peak_month"] == "2026-06"
    assert north["peak_rate"] == 0.4
    assert north["trough_month"] == "2026-01"
    assert north["trough_rate"] == 0.0645
    assert north["active_months"] == 6
    assert north["longest_active_streak"] == 6
    assert north["reasons"] == ["bookings_growing", "share_gaining", "recent_surge"]
    assert [month["bookings"] for month in north["months"]] == [2, 4, 6, 8, 10, 12]
    assert north["months"][0]["share_percent"] == 14.29
    assert north["months"][5]["cumulative_bookings"] == 42
    assert north["months"][5]["cumulative_quoted_cents"] == 420000

    south = depots["SOUTH"]
    assert south["rank"] == 2
    assert south["bookings"] == 42
    assert south["quoted_cents"] == 210000
    # 36 confirmed by status plus February's confirmed-then-cancelled.
    assert south["confirmed"] == 37
    assert south["confirmed_quoted_cents"] == 185000
    assert south["cancelled"] == 6
    assert south["out"] == 1
    assert south["confirmation_rate_percent"] == 88.1
    assert south["cancellation_rate_percent"] == 14.29
    assert south["slope_bookings_per_day_per_month"] == -0.067
    assert south["slope_percent_of_mean"] == -28.87
    assert south["direction"] == "strong_decline"
    assert south["half_rate_change_percent"] == -60.44
    assert south["share_shift_points"] == -42.86
    assert south["recent_momentum_percent"] == -60.44
    assert south["reasons"] == ["bookings_declining", "share_losing", "recent_drop"]

    east = depots["EAST"]
    assert east["direction"] == "no_bookings"
    assert east["active"] is False
    assert east["reasons"] == ["inactive_depot", "no_bookings", "no_rentable_assets"]
    assert east["confirmation_rate_percent"] is None
    assert east["peak_month"] is None
    west = depots["WEST"]
    assert west["direction"] == "no_bookings"
    assert west["fleet_assets"] == 1
    assert west["rentable_assets"] == 0
    assert west["reasons"] == ["no_bookings", "no_rentable_assets"]


def test_category_limit_single_rows(store: Store) -> None:
    seed_world(store)
    power = depot_booking_trend_report(store, START, END, category_code="POWER")
    assert power["totals"]["bookings"] == 42  # only NORTH's first lines
    assert power["totals"]["quoted_cents"] == 420000
    assert by_code(power["depots"], "depot_code")["SOUTH"]["bookings"] == 0
    limited = depot_booking_trend_report(store, START, END, limit=1)
    assert [entry["depot_code"] for entry in limited["depots"]] == ["NORTH"]
    assert limited["totals"]["bookings"] == 84  # totals cover everyone
    single = depot_booking_trend(store, "SOUTH", START, END)
    assert single["rank"] == 2
    assert single["fleet_bookings"] == 84
    assert single["direction"] == "strong_decline"
    rows = depot_booking_trend_rows(depot_booking_trend_report(store, START, END))
    assert len(rows) == 24
    assert sum(int(row["bookings"]) for row in rows) == 84
    assert rows[0]["depot_code"] == "NORTH"
    assert rows[0]["label"] == "2026-01"
    assert rows[0]["rate_bookings_per_day"] == 0.0645
    with raises_code(NotFoundError, "depot_not_found"):
        depot_booking_trend(store, "NOPE", START, END)
    with raises_code(NotFoundError, "category_not_found"):
        depot_booking_trend_report(store, START, END, category_code="NOPE")
    with raises_code(ValidationError, "bad_report"):
        depot_booking_trend_rows({"depots": "nope"})
    with raises_code(ValidationError, "bad_report"):
        depot_booking_trend_rows({"depots": [{"depot_code": "NORTH"}]})


def test_unattributed_and_partial_months(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    power = insert_category(store, "POWER")
    customer = insert_customer(store, "CUST-1")
    gen = insert_asset(store, "GEN-1", north, power)
    book(store, customer, [(gen, 10000)], 1, quoted_cents=10000)
    book(store, customer, [], 1, status="draft", quoted_cents=7000)
    book(store, customer, [], 2, status="expired", quoted_cents=3000)
    report = depot_booking_trend_report(store, "2026-01-01T12:00:00Z", "2026-02-15T00:00:00Z")
    assert report["totals"]["bookings"] == 3
    assert report["totals"]["unattributed_bookings"] == 2
    assert [month["complete"] for month in report["months"]] == [False, False]
    assert [month["bookings"] for month in report["months"]] == [2, 1]
    depots = by_code(report["depots"], "depot_code")
    unattributed = depots["unattributed"]
    assert unattributed["rank"] == 1
    assert unattributed["draft_pending"] == 1
    assert unattributed["expired"] == 1
    assert unattributed["expiry_rate_percent"] == 50.0
    assert unattributed["direction"] == "insufficient_data"
    assert unattributed["recent_momentum_percent"] is None
    assert "low_confirmation" in unattributed["reasons"]
    single = depot_booking_trend(
        store, "unattributed", "2026-01-01T12:00:00Z", "2026-02-15T00:00:00Z"
    )
    assert single["bookings"] == 2
    # Category filter excludes line-less bookings entirely.
    filtered = depot_booking_trend_report(
        store, "2026-01-01T12:00:00Z", "2026-02-15T00:00:00Z", category_code="POWER"
    )
    assert filtered["totals"]["bookings"] == 1
    assert "unattributed" not in by_code(filtered["depots"], "depot_code")


def test_empty_offset_and_validation(store: Store) -> None:
    insert_depot(store, "EMPTY")
    report = depot_booking_trend_report(store, START, END)
    assert report["totals"]["bookings"] == 0
    assert report["totals"]["fleet_direction"] == "no_bookings"
    assert report["totals"]["average_quoted_cents"] is None
    assert report["depots"][0]["direction"] == "no_bookings"
    seed_world(store)
    offset = depot_booking_trend_report(
        store, "2026-01-01T02:00:00+02:00", "2026-07-01T02:00:00+02:00"
    )
    assert offset["totals"]["bookings"] == 84
    aware = depot_booking_trend_report(
        store, datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 7, 1, tzinfo=UTC)
    )
    assert aware["totals"]["bookings"] == 84

    assert_trend_validation(depot_booking_trend_report, store, START, END)


@pytest.mark.parametrize("limit", [1, 1000])
def test_limit_bounds(store: Store, limit: int) -> None:
    seed_world(store)
    report = depot_booking_trend_report(store, START, END, limit=limit)
    assert len(report["depots"]) == min(limit, 4)
