"""Category and depot booking trend over calendar months, exact.

One parametrized suite per scope; the seeded world and every expected
number are the ones the two single-scope suites asserted.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import pytest

from conftest import (
    UTC,
    assert_entry_month_sums,
    assert_fields,
    assert_month_fields,
    assert_trend_limit_bounds,
    assert_trend_validation,
    assert_trend_validation_and_offset,
    audit_count,
    book_reservation,
    by_code,
    entry_codes,
    insert_asset,
    insert_categories,
    insert_category,
    insert_customer,
    insert_depot,
    insert_depots,
    month_field,
    raises_code,
)
from kitward.category_booking_trend import (
    category_booking_trend,
    category_booking_trend_report,
    category_booking_trend_rows,
)
from kitward.depot_booking_trend import (
    depot_booking_trend,
    depot_booking_trend_report,
    depot_booking_trend_rows,
)
from kitward.errors import ValidationError
from kitward.store import Store
from scoped_trend_seeders import scoped_direction_counts
from trend_seeders import assert_trend_rows_refuse_foreign, assert_trend_unknown, trend_scopes

DAY = 86400
START = "2026-01-01T00:00:00Z"
END = "2026-07-01T00:00:00Z"
MONTH_DAYS = (31, 28, 31, 30, 31, 30)

SCOPES = trend_scopes(
    (category_booking_trend_report, category_booking_trend, category_booking_trend_rows),
    (depot_booking_trend_report, depot_booking_trend, depot_booking_trend_rows),
)


@pytest.fixture(params=["category", "depot"])
def scope(request: pytest.FixtureRequest) -> dict[str, Any]:
    return SCOPES[request.param]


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


def seed_world(store: Store, scope: dict[str, Any]) -> None:
    if scope["name"] == "category":
        """Jan-Jun 2026: POWER books 1..6 a month, LIFT 6..1, EMPTY none.

        Every booking is created on the power, starts seven days later and
        runs two days. POWER always confirms at 200.00; LIFT quotes 50.00
        with exactly one cancellation a month.
        """
    else:
        """Jan-Jun 2026: NORTH takes 2..12 bookings, SOUTH 12..2, EAST/WEST none."""
    north, south = insert_depots(store, "NORTH", "SOUTH")
    if scope["name"] == "depot":
        insert_depot(store, "EAST", active=0)
        west = insert_depot(store, "WEST")
    power, lift = insert_categories(store, "POWER", "LIFT")
    if scope["name"] == "category":
        insert_category(store, "EMPTY")
    customer = insert_customer(store, "CUST-1")
    gen = insert_asset(store, "GEN-1", north, power)
    saw = insert_asset(store, "SAW-1", south, lift)
    if scope["name"] == "category":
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
    else:
        insert_asset(store, "OLD-1", west, power, status="retired")
        for month, north_count in enumerate((2, 4, 6, 8, 10, 12), start=1):
            for index in range(north_count):
                # First January booking spans both entries; north line wins.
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
                # One cancellation a month; February's had confirmed north.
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


def test_trend_exact(store: Store, scope: dict[str, Any]) -> None:
    seed_world(store, scope)
    before = audit_count(store)
    report = scope["report"](store, START, END)
    assert audit_count(store) == before  # read-only proof
    if scope["name"] == "category":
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
            scope["entries"]: 3,
            "categories_with_bookings": 2,
            "fleet_direction": "stable",
            "fleet_slope_bookings_per_day_per_month": -0.0008,
            "fleet_slope_percent_of_mean": -0.34,
            "direction_counts": scoped_direction_counts("no_bookings"),
            "fastest_growing_category": "POWER",
            "steepest_declining_category": "LIFT",
        }
        months = report["months"]
        assert_month_fields(
            months, label=["2026-01", "2026-02", "2026-03", "2026-04", "2026-05", "2026-06"]
        )
        assert month_field(months, "exposure_seconds") == [d * DAY for d in MONTH_DAYS]
        assert all(month_field(months, "complete"))
        assert month_field(months, "bookings") == [7] * 6
        assert month_field(months, "attributed_bookings") == [7] * 6
        assert month_field(months, "unattributed_bookings") == [0] * 6
        assert month_field(months, "confirmed") == [6] * 6
        assert month_field(months, "cancelled") == [1] * 6
        assert month_field(months, "conversion_percent") == [85.71] * 6
        assert_month_fields(months, quoted_cents=[50000, 65000, 80000, 95000, 110000, 125000])
        assert months[0]["name"] == "January"
        assert months[0]["rate"] == 0.2258  # 7/31
        assert months[1]["rate"] == 0.25  # 7/28
        assert months[0]["share_percent"] is None
        assert months[0]["average_lead_days"] == 7.0
        assert months[0]["average_duration_days"] == 2.0
    else:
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
            scope["entries"]: 4,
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
            "direction_counts": scoped_direction_counts("no_bookings", 2),
            "fastest_growing_depot": "NORTH",
            "steepest_declining_depot": "SOUTH",
        }
        # Fleet takes a flat 14 bookings a month; outcomes reconcile.
        assert [month["bookings"] for month in report["months"]] == [14] * 6
        assert [month["cancelled"] for month in report["months"]] == [1] * 6
        assert report["months"][0]["rate_bookings_per_day"] == 0.4516
        assert report["months"][1]["confirmation_rate_percent"] == 100.0

    entries = by_code(report[scope["entries"]], scope["code"])
    if scope["name"] == "category":
        # Equal bookings rank by quoted cents, so POWER precedes LIFT.
        assert entry_codes(report, scope["entries"], scope["code"]) == ["POWER", "LIFT", "EMPTY"]
        first = entries["POWER"]
        assert first["rank"] == 1
        assert first["bookings"] == 21
        assert first["lines"] == 21
        assert first["customers"] == 1
    else:
        first = entries["NORTH"]
        assert first["rank"] == 1  # bookings tie broken by quoted cents
        assert first["bookings"] == 42
        assert first["quoted_cents"] == 420000
        assert first["confirmed"] == 42
        assert first["checked_out"] == 1
        assert first["returned"] == 1
        assert first["confirmed_pending"] == 41
    assert first["share_percent"] == 50.0
    if scope["name"] == "category":
        assert first["confirmed"] == 21
        assert first["converted"] == 21
        assert first["conversion_percent"] == 100.0
        assert first["cancellation_percent"] == 0.0
        assert first["quoted_cents"] == 420000
        assert first["converted_quoted_cents"] == 420000
        assert first["draft_quoted_cents"] == 0
        assert first["lost_quoted_cents"] == 0
        assert first["average_quoted_cents"] == 20000.0
        assert first["average_lead_days"] == 7.0
        assert first["average_duration_days"] == 2.0
        assert first["mean_bookings_per_day"] == 0.116  # 21/181
        assert first["slope_bookings_per_day_per_month"] == 0.0327
        assert first["intercept_bookings_per_day"] == 0.0341
    else:
        assert first["confirmation_rate_percent"] == 100.0
        assert first["checkout_rate_percent"] == 2.38
        assert first["return_rate_percent"] == 100.0
        assert first["cancellation_rate_percent"] == 0.0
        assert first["average_quoted_cents"] == 10000.0
        assert first["bookings_per_rentable_asset"] == 42.0
        assert first["mean_bookings_per_day"] == 0.232
        assert first["slope_bookings_per_day_per_month"] == 0.0654
    assert first["slope_percent_of_mean"] == 28.19
    assert first["direction"] == "strong_growth"
    if scope["name"] == "depot":
        assert first["first_half_rate"] == 0.1333
        assert first["second_half_rate"] == 0.3297
        assert first["half_rate_change_percent"] == 147.25
        assert first["first_half_share_percent"] == 28.57
        assert first["second_half_share_percent"] == 71.43
        assert first["share_shift_points"] == 42.86
        assert first["recent_momentum_percent"] == 147.25
        assert first["coefficient_of_variation_percent"] == 48.29
        assert first["peak_month"] == "2026-06"
        assert first["peak_rate"] == 0.4
        assert first["trough_month"] == "2026-01"
        assert first["trough_rate"] == 0.0645
    assert first["active_months"] == 6
    assert first["longest_active_streak"] == 6
    if scope["name"] == "category":
        assert first["longest_silent_streak"] == 0
        assert first["first_half_rate"] == 0.0667  # 6/90
        assert first["second_half_rate"] == 0.1648  # 15/91
        assert first["half_rate_change_percent"] == 147.25
        assert first["first_half_share_percent"] == 28.57  # 6/21
        assert first["second_half_share_percent"] == 71.43  # 15/21
        assert first["share_shift_points"] == 42.86
        assert first["recent_momentum_percent"] == 147.25
        assert first["volatility_rate"] == 0.0559
        assert first["coefficient_of_variation_percent"] == 48.29
        assert first["peak_month"] == "2026-06"
        assert first["peak_rate"] == 0.2  # 6/30
        assert first["trough_month"] == "2026-01"
        assert first["trough_rate"] == 0.0323  # 1/31
    assert first["reasons"] == ["bookings_growing", "share_gaining", "recent_surge"]
    if scope["name"] == "category":
        assert month_field(first["months"], "bookings") == [1, 2, 3, 4, 5, 6]
        assert first["months"][0]["share_percent"] == 14.29  # 1/7
        assert first["months"][5]["share_percent"] == 85.71  # 6/7
        assert_month_fields(
            first["months"], quoted_cents=[20000, 40000, 60000, 80000, 100000, 120000]
        )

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
        assert_fields(
            lift, reasons=["bookings_declining", "share_losing", "recent_drop", "high_cancellation"]
        )
        assert_month_fields(
            lift["months"], conversion_percent=[83.33, 80.0, 75.0, 66.67, 50.0, 0.0]
        )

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
        assert_entry_month_sums(entries, "bookings", 7)
        assert sum(entry["bookings"] for entry in entries.values()) == 42
        assert sum(entry["quoted_cents"] for entry in entries.values()) == 525000
    else:
        assert [month["bookings"] for month in first["months"]] == [2, 4, 6, 8, 10, 12]
        assert first["months"][0]["share_percent"] == 14.29
        assert first["months"][5]["cumulative_bookings"] == 42
        assert first["months"][5]["cumulative_quoted_cents"] == 420000

        second = entries["SOUTH"]
        assert second["rank"] == 2
        assert second["bookings"] == 42
        assert second["quoted_cents"] == 210000
        # 36 confirmed by status plus February's confirmed-then-cancelled.
        assert second["confirmed"] == 37
        assert second["confirmed_quoted_cents"] == 185000
        assert second["cancelled"] == 6
        assert second["out"] == 1
        assert second["confirmation_rate_percent"] == 88.1
        assert second["cancellation_rate_percent"] == 14.29
        assert second["slope_bookings_per_day_per_month"] == -0.067
        assert second["slope_percent_of_mean"] == -28.87
        assert second["direction"] == "strong_decline"
        assert second["half_rate_change_percent"] == -60.44
        assert second["share_shift_points"] == -42.86
        assert second["recent_momentum_percent"] == -60.44
        assert second["reasons"] == ["bookings_declining", "share_losing", "recent_drop"]

        east = entries["EAST"]
        assert east["direction"] == "no_bookings"
        assert east["active"] is False
        assert east["reasons"] == ["inactive_depot", "no_bookings", "no_rentable_assets"]
        assert east["confirmation_rate_percent"] is None
        assert east["peak_month"] is None
        west = entries["WEST"]
        assert west["direction"] == "no_bookings"
        assert west["fleet_assets"] == 1
        assert west["rentable_assets"] == 0
        assert west["reasons"] == ["no_bookings", "no_rentable_assets"]


def test_scoped_filter_limit_and_single(store: Store, scope: dict[str, Any]) -> None:
    seed_world(store, scope)
    if scope["name"] == "category":
        north = scope["report"](store, START, END, depot_code="NORTH")
        assert north[scope["cross_code"]] == "NORTH"
        assert north["totals"]["bookings"] == 21
        assert north["totals"]["quoted_cents"] == 420000
        assert north["totals"]["fastest_growing_category"] == "POWER"
        entries = by_code(north[scope["entries"]], scope["code"])
        assert entries["POWER"]["share_percent"] == 100.0
        assert entries["POWER"]["share_shift_points"] == 0.0
        assert entries["LIFT"]["direction"] == "no_bookings"
        assert entries["LIFT"]["bookings"] == 0

        limited = scope["report"](store, START, END, limit=1)
        assert month_field(limited[scope["entries"]], scope["code"]) == ["POWER"]
        assert limited["totals"]["bookings"] == 42
        assert limited["totals"][scope["entries"]] == 3

        single = scope["trend"](store, "LIFT", START, END)
    else:
        power = scope["report"](store, START, END, category_code="POWER")
        assert power["totals"]["bookings"] == 42  # only NORTH's first lines
        assert power["totals"]["quoted_cents"] == 420000
        assert by_code(power[scope["entries"]], scope["code"])["SOUTH"]["bookings"] == 0
        limited = scope["report"](store, START, END, limit=1)
        assert [entry[scope["code"]] for entry in limited[scope["entries"]]] == ["NORTH"]
        assert limited["totals"]["bookings"] == 84  # totals cover everyone
        single = scope["trend"](store, "SOUTH", START, END)
    assert single["rank"] == 2
    if scope["name"] == "depot":
        assert single["fleet_bookings"] == 84
    assert single["direction"] == "strong_decline"
    if scope["name"] == "category":
        assert single["fleet_bookings"] == 42
        assert single["attributed_bookings"] == 42
        quiet = scope["trend"](store, "EMPTY", START, END)
        assert quiet["direction"] == "no_bookings"
        assert_trend_unknown(
            store,
            START,
            END,
            "NOPE",
            single=scope["trend"],
            entity=scope["singular"],
            report=scope["report"],
            filters=("depot",),
        )

        rows = scope["rows"](scope["report"](store, START, END))
        assert len(rows) == 18  # three entries by six months
        assert rows[0] == {
            scope["code"]: "POWER",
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
        assert_trend_rows_refuse_foreign(scope["rows"], scope["entries"], scope["code"])
    else:
        rows = scope["rows"](scope["report"](store, START, END))
        assert len(rows) == 24
        assert sum(int(row["bookings"]) for row in rows) == 84
        assert rows[0][scope["code"]] == "NORTH"
        assert rows[0]["label"] == "2026-01"
        assert rows[0]["rate_bookings_per_day"] == 0.0645
        assert_trend_unknown(
            store,
            START,
            END,
            "NOPE",
            single=scope["trend"],
            entity=scope["singular"],
            report=scope["report"],
            filters=("category",),
        )
        with raises_code(ValidationError, "bad_report"):
            scope["rows"]({scope["entries"]: "nope"})
        with raises_code(ValidationError, "bad_report"):
            scope["rows"]({scope["entries"]: [{scope["code"]: "NORTH"}]})


@pytest.mark.parametrize("scope", [SCOPES["category"]], ids=["category"])
def test_cross_scoped_and_unattributed(store: Store, scope: dict[str, Any]) -> None:
    north, south = insert_depots(store, "NORTH", "SOUTH")
    first, lift = insert_categories(store, "POWER", "LIFT")
    customer = insert_customer(store, "CUST-1")
    gen = insert_asset(store, "GEN-1", north, first)
    saw = insert_asset(store, "SAW-1", south, lift)
    # One hire touching both entries; the odd cent lands on the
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
    report = scope["report"](store, START, "2026-02-01T00:00:00Z")
    entries = by_code(report[scope["entries"]], scope["code"])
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

    south_only = scope["report"](store, START, "2026-02-01T00:00:00Z", depot_code="SOUTH")
    south_entries = by_code(south_only[scope["entries"]], scope["code"])
    assert south_only["totals"]["bookings"] == 1
    assert south_only["totals"]["quoted_cents"] == 10001
    assert south_only["totals"]["quoted_share_cents"] == 5000
    assert south_entries["LIFT"]["quoted_cents"] == 5000
    assert south_entries["POWER"]["direction"] == "no_bookings"


@pytest.mark.parametrize("scope", [SCOPES["depot"]], ids=["depot"])
def test_unattributed_and_partial_months(store: Store, scope: dict[str, Any]) -> None:
    first = insert_depot(store, "NORTH")
    power = insert_category(store, "POWER")
    customer = insert_customer(store, "CUST-1")
    gen = insert_asset(store, "GEN-1", first, power)
    book(store, customer, [(gen, 10000)], 1, quoted_cents=10000)
    book(store, customer, [], 1, status="draft", quoted_cents=7000)
    book(store, customer, [], 2, status="expired", quoted_cents=3000)
    report = scope["report"](store, "2026-01-01T12:00:00Z", "2026-02-15T00:00:00Z")
    assert report["totals"]["bookings"] == 3
    assert report["totals"]["unattributed_bookings"] == 2
    assert [month["complete"] for month in report["months"]] == [False, False]
    assert [month["bookings"] for month in report["months"]] == [2, 1]
    entries = by_code(report[scope["entries"]], scope["code"])
    unattributed = entries["unattributed"]
    assert unattributed["rank"] == 1
    assert unattributed["draft_pending"] == 1
    assert unattributed["expired"] == 1
    assert unattributed["expiry_rate_percent"] == 50.0
    assert unattributed["direction"] == "insufficient_data"
    assert unattributed["recent_momentum_percent"] is None
    assert "low_confirmation" in unattributed["reasons"]
    single = scope["trend"](store, "unattributed", "2026-01-01T12:00:00Z", "2026-02-15T00:00:00Z")
    assert single["bookings"] == 2
    # Category filter excludes line-less bookings entirely.
    filtered = scope["report"](
        store, "2026-01-01T12:00:00Z", "2026-02-15T00:00:00Z", category_code="POWER"
    )
    assert filtered["totals"]["bookings"] == 1
    assert "unattributed" not in by_code(filtered[scope["entries"]], scope["code"])


@pytest.mark.parametrize("scope", [SCOPES["category"]], ids=["category"])
def test_partial_months_and_insufficient_data(store: Store, scope: dict[str, Any]) -> None:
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
    report = scope["report"](store, "2026-01-15T00:00:00Z", "2026-02-15T00:00:00Z")
    assert month_field(report["months"], "exposure_seconds") == [17 * DAY, 14 * DAY]
    assert month_field(report["months"], "complete") == [False, False]
    assert report["totals"]["complete_months"] == 0
    assert report["totals"]["bookings"] == 2
    first = report[scope["entries"]][0]
    assert month_field(first["months"], "bookings") == [1, 1]
    assert first["months"][0]["rate"] == 0.0588  # 1/17
    assert first["months"][1]["rate"] == 0.0714  # 1/14
    assert first["direction"] == "insufficient_data"  # under three months
    assert first["recent_momentum_percent"] is None
    assert first["first_half_share_percent"] == 100.0
    assert first["second_half_share_percent"] == 100.0
    assert first["share_shift_points"] == 0.0
    assert first["peak_month"] == "2026-02"
    assert first["trough_month"] == "2026-01"


@pytest.mark.parametrize("scope", [SCOPES["depot"]], ids=["depot"])
def test_empty_offset_and_validation(store: Store, scope: dict[str, Any]) -> None:
    insert_depot(store, "EMPTY")
    report = scope["report"](store, START, END)
    assert report["totals"]["bookings"] == 0
    assert report["totals"]["fleet_direction"] == "no_bookings"
    assert report["totals"]["average_quoted_cents"] is None
    assert report[scope["entries"]][0]["direction"] == "no_bookings"
    seed_world(store, scope)
    offset = scope["report"](store, "2026-01-01T02:00:00+02:00", "2026-07-01T02:00:00+02:00")
    assert offset["totals"]["bookings"] == 84
    aware = scope["report"](
        store, datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 7, 1, tzinfo=UTC)
    )
    assert aware["totals"]["bookings"] == 84

    assert_trend_validation(scope["report"], store, START, END)


@pytest.mark.parametrize("scope", [SCOPES["category"]], ids=["category"])
def test_empty_store(store: Store, scope: dict[str, Any]) -> None:
    report = scope["report"](store, START, "2026-04-01T00:00:00Z")
    assert report[scope["entries"]] == []
    assert report["totals"]["bookings"] == 0
    assert report["totals"]["months_touched"] == 3
    assert report["totals"]["fleet_direction"] == "no_bookings"
    assert report["totals"]["fastest_growing_category"] is None
    assert report["totals"]["steepest_declining_category"] is None
    assert scope["rows"](report) == []


@pytest.mark.parametrize("scope", [SCOPES["category"]], ids=["category"])
def test_validation(store: Store, scope: dict[str, Any]) -> None:
    seed_world(store, scope)
    assert_trend_validation_and_offset(scope["report"], store, START, END)


@pytest.mark.parametrize(
    "scope,limit",
    [
        (SCOPES["category"], 1),
        (SCOPES["category"], 2),
        (SCOPES["category"], 3),
        (SCOPES["depot"], 1),
        (SCOPES["depot"], 1000),
    ],
)
def test_limit_bounds(store: Store, scope: dict[str, Any], limit: int) -> None:
    seed_world(store, scope)
    if scope["name"] == "category":
        assert_trend_limit_bounds(
            scope["report"], store, START, END, scope["entries"], limit, limit, bookings=42
        )
    else:
        assert_trend_limit_bounds(
            scope["report"], store, START, END, scope["entries"], limit, min(limit, 4)
        )
