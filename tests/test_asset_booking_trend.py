"""Asset booking trend over calendar months, exact."""

from __future__ import annotations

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
    insert_reservation,
    raises_code,
)
from kitward.asset_booking_trend import (
    asset_booking_trend,
    asset_booking_trend_report,
    asset_booking_trend_rows,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

DAY = 86400
START = "2026-01-01T00:00:00Z"
END = "2026-07-01T00:00:00Z"


def seed_world(store: Store) -> None:
    """Jan-Jun 2026: GEN-1 booked 1..6 times a month, SAW-1 6..1, IDLE-1 none.

    Every booking is created on the 1st, hires the 11th to the 13th
    (two days, ten days of lead) and quotes 20000 cents.
    """
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    lift = insert_category(store, "LIFT")
    customer = insert_customer(store, "CUST-1")
    gen = insert_asset(store, "GEN-1", north, power)
    saw = insert_asset(store, "SAW-1", south, lift)
    insert_asset(store, "IDLE-1", north, power)
    for month in range(1, 7):
        for asset, count in ((gen, month), (saw, 7 - month)):
            for _ in range(count):
                book_reservation(
                    store,
                    customer,
                    [(asset, 10000)],
                    created=f"2026-{month:02d}-01T00:00:00Z",
                    starts=f"2026-{month:02d}-11T00:00:00Z",
                    ends=f"2026-{month:02d}-13T00:00:00Z",
                    quoted_cents=20000,
                )


def test_trend_exact(store: Store) -> None:
    seed_world(store)
    before = audit_count(store)
    report = asset_booking_trend_report(store, START, END)
    assert audit_count(store) == before  # read-only proof
    assert report["depot_code"] is None
    assert report["category_code"] is None
    assert report["totals"] == {
        "bookings": 42,
        "firm_bookings": 42,
        "booked_seconds": 84 * DAY,
        "quoted_cents": 42 * 20000,
        "months_touched": 6,
        "complete_months": 6,
        "assets": 3,
        "assets_with_bookings": 2,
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
        "fastest_growing_asset": "GEN-1",
        "steepest_declining_asset": "SAW-1",
    }
    months = report["months"]
    assert [month["label"] for month in months] == [
        "2026-01",
        "2026-02",
        "2026-03",
        "2026-04",
        "2026-05",
        "2026-06",
    ]
    assert [month["bookings"] for month in months] == [7] * 6
    assert [month["rate"] for month in months] == [0.2258, 0.25, 0.2258, 0.2333, 0.2258, 0.2333]
    assert [month["quoted_cents"] for month in months] == [140000] * 6
    assert all(month["complete"] for month in months)

    assets = by_code(report["assets"], "asset_code")
    gen = assets["GEN-1"]
    assert gen["rank"] == 1  # bookings tie with SAW-1, code breaks it
    assert gen["bookings"] == 21
    assert gen["confirmed"] == 21
    assert gen["firm_bookings"] == 21
    assert gen["firm_percent"] == 100.0
    assert gen["cancellation_percent"] == 0.0
    assert gen["share_percent"] == 50.0
    assert gen["booked_days"] == 42.0
    assert gen["quoted_cents"] == 420000
    assert gen["average_quoted_cents"] == 20000.0
    assert gen["average_hire_days"] == 2.0
    assert gen["average_lead_days"] == 10.0
    assert gen["customers"] == 1
    assert gen["direction"] == "strong_growth"
    assert gen["mean_bookings_per_day"] == 0.116
    assert gen["slope_bookings_per_day_per_month"] == 0.0327
    assert gen["intercept_bookings_per_day"] == 0.0341
    assert gen["slope_percent_of_mean"] == 28.19
    assert gen["first_half_rate"] == 0.0667
    assert gen["second_half_rate"] == 0.1648
    assert gen["half_rate_change_percent"] == 147.25
    assert gen["first_half_share_percent"] == 28.57
    assert gen["second_half_share_percent"] == 71.43
    assert gen["share_shift_points"] == 42.86
    assert gen["recent_momentum_percent"] == 147.25
    assert gen["volatility_rate"] == 0.0559
    assert gen["coefficient_of_variation_percent"] == 48.29
    assert gen["peak_month"] == "2026-06"
    assert gen["peak_rate"] == 0.2
    assert gen["trough_month"] == "2026-01"
    assert gen["trough_rate"] == 0.0323
    assert gen["active_months"] == 6
    assert gen["longest_active_streak"] == 6
    assert gen["longest_silent_streak"] == 0
    assert gen["reasons"] == ["bookings_growing", "share_gaining", "recent_surge"]
    assert [month["bookings"] for month in gen["months"]] == [1, 2, 3, 4, 5, 6]
    assert [month["rate"] for month in gen["months"]] == [
        0.0323,
        0.0714,
        0.0968,
        0.1333,
        0.1613,
        0.2,
    ]
    assert [month["share_percent"] for month in gen["months"]] == [
        14.29,
        28.57,
        42.86,
        57.14,
        71.43,
        85.71,
    ]

    saw = assets["SAW-1"]
    assert saw["rank"] == 2
    assert saw["direction"] == "strong_decline"
    assert saw["slope_bookings_per_day_per_month"] == -0.0335
    assert saw["slope_percent_of_mean"] == -28.87
    assert saw["half_rate_change_percent"] == -60.44
    assert saw["share_shift_points"] == -42.86
    assert saw["recent_momentum_percent"] == -60.44
    assert saw["peak_month"] == "2026-01"
    assert saw["trough_month"] == "2026-06"
    assert saw["reasons"] == ["bookings_declining", "share_losing", "recent_drop"]

    idle = assets["IDLE-1"]
    assert idle["rank"] == 3
    assert idle["bookings"] == 0
    assert idle["direction"] == "no_bookings"
    assert idle["share_percent"] == 0.0
    assert idle["firm_percent"] is None
    assert idle["average_quoted_cents"] is None
    assert idle["average_lead_days"] is None
    assert idle["peak_month"] is None
    assert idle["longest_silent_streak"] == 6
    assert idle["reasons"] == ["no_bookings"]


def test_status_split_and_quoted_split(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    power = insert_category(store, "POWER")
    customer = insert_customer(store, "CUST-1")
    other = insert_customer(store, "CUST-2")
    gen = insert_asset(store, "GEN-1", north, power)
    drill = insert_asset(store, "DRILL-1", north, power)
    # A two-line firm booking: quoted 30001 splits 15001/15000, the
    # remainder cent to the first line by asset code (DRILL-1).
    shared = insert_reservation(
        store,
        customer,
        [(gen, 10000), (drill, 5000)],
        starts_at="2026-02-11T00:00:00Z",
        ends_at="2026-02-13T00:00:00Z",
        quoted_cents=30001,
    )
    store.connection.execute(
        "UPDATE reservations SET created_at = ? WHERE id = ?",
        ("2026-01-20T00:00:00Z", shared),
    )
    for status in ("draft", "cancelled", "expired", "fulfilled"):
        book_reservation(
            store,
            other,
            [(gen, 10000)],
            created="2026-01-05T00:00:00Z",
            starts="2026-01-11T00:00:00Z",
            ends="2026-01-13T00:00:00Z",
            status=status,
        )
    # Created outside the window: invisible even though the hire is inside.
    book_reservation(
        store,
        customer,
        [(gen, 10000)],
        created="2025-12-31T00:00:00Z",
        starts="2026-01-11T00:00:00Z",
        ends="2026-01-13T00:00:00Z",
        quoted_cents=20000,
    )
    report = asset_booking_trend_report(store, START, "2026-04-01T00:00:00Z")
    assets = by_code(report["assets"], "asset_code")
    gen_entry = assets["GEN-1"]
    assert gen_entry["bookings"] == 5
    assert gen_entry["draft"] == 1
    assert gen_entry["confirmed"] == 1
    assert gen_entry["fulfilled"] == 1
    assert gen_entry["cancelled"] == 1
    assert gen_entry["expired"] == 1
    assert gen_entry["firm_bookings"] == 2
    assert gen_entry["firm_percent"] == 40.0
    assert gen_entry["cancellation_percent"] == 40.0
    # Only firm bookings carry booked time and quoted cents.
    assert gen_entry["booked_days"] == 4.0
    assert gen_entry["quoted_cents"] == 15000 + 10000
    assert gen_entry["customers"] == 2
    assert "high_cancellation" in gen_entry["reasons"]
    drill_entry = assets["DRILL-1"]
    assert drill_entry["bookings"] == 1
    assert drill_entry["quoted_cents"] == 15001
    assert report["totals"]["bookings"] == 6
    assert report["totals"]["quoted_cents"] == 40001
    january = report["months"][0]
    assert january["bookings"] == 6
    assert january["quoted_cents"] == 40001


def test_filters_limit_single_rows(store: Store) -> None:
    seed_world(store)
    north = asset_booking_trend_report(store, START, END, depot_code="NORTH")
    assert [entry["asset_code"] for entry in north["assets"]] == ["GEN-1", "IDLE-1"]
    assert north["totals"]["bookings"] == 21
    assert north["assets"][0]["share_percent"] == 100.0
    lift = asset_booking_trend_report(store, START, END, category_code="LIFT")
    assert [entry["asset_code"] for entry in lift["assets"]] == ["SAW-1"]
    assert lift["totals"]["fleet_direction"] == "strong_decline"
    limited = asset_booking_trend_report(store, START, END, limit=1)
    assert [entry["asset_code"] for entry in limited["assets"]] == ["GEN-1"]
    assert limited["totals"]["bookings"] == 42  # limit caps the list only
    single = asset_booking_trend(store, "SAW-1", START, END)
    assert single["rank"] == 2
    assert single["fleet_bookings"] == 42
    assert single["direction"] == "strong_decline"
    rows = asset_booking_trend_rows(asset_booking_trend_report(store, START, END))
    assert len(rows) == 18
    assert sum(int(row["bookings"]) for row in rows) == 42
    assert rows[0]["asset_code"] == "GEN-1"
    assert rows[0]["label"] == "2026-01"
    assert rows[0]["bookings"] == 1
    with raises_code(ValidationError, "bad_report"):
        asset_booking_trend_rows({"assets": "nope"})
    with raises_code(ValidationError, "bad_report"):
        asset_booking_trend_rows({"assets": [{"asset_code": "GEN-1"}]})
    with raises_code(NotFoundError, "asset_not_found"):
        asset_booking_trend(store, "NOPE-1", START, END)
    with raises_code(NotFoundError, "depot_not_found"):
        asset_booking_trend_report(store, START, END, depot_code="NOPE")
    with raises_code(NotFoundError, "category_not_found"):
        asset_booking_trend_report(store, START, END, category_code="NOPE")


def test_partial_months_and_empty_store(store: Store) -> None:
    empty = asset_booking_trend_report(store, START, END)
    assert empty["assets"] == []
    assert empty["totals"]["bookings"] == 0
    assert empty["totals"]["fleet_direction"] == "no_bookings"
    assert empty["totals"]["fastest_growing_asset"] is None
    seed_world(store)
    partial = asset_booking_trend_report(store, "2026-01-15T00:00:00Z", "2026-03-15T00:00:00Z")
    assert [month["label"] for month in partial["months"]] == ["2026-01", "2026-02", "2026-03"]
    assert [month["complete"] for month in partial["months"]] == [False, True, False]
    assert partial["totals"]["complete_months"] == 1
    # January bookings were created on the 1st, before the window opens.
    assert [month["bookings"] for month in partial["months"]] == [0, 7, 7]
    gen = by_code(partial["assets"], "asset_code")["GEN-1"]
    assert [month["bookings"] for month in gen["months"]] == [0, 2, 3]
    assert gen["direction"] in ("strong_growth", "growing", "stable", "declining")


def test_validation(store: Store) -> None:
    seed_world(store)
    assert_trend_validation(asset_booking_trend_report, store, START, END)
    # An offset instant naming the same window gives the same report.
    offset = asset_booking_trend_report(
        store, "2026-01-01T02:00:00+02:00", "2026-07-01T02:00:00+02:00"
    )
    assert offset["totals"] == asset_booking_trend_report(store, START, END)["totals"]


@pytest.mark.parametrize("limit", [1, 1000])
def test_limit_bounds(store: Store, limit: int) -> None:
    seed_world(store)
    report = asset_booking_trend_report(store, START, END, limit=limit)
    assert len(report["assets"]) == min(limit, 3)
