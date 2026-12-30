"""Category cancellation trend over calendar months, exact."""

from __future__ import annotations

from conftest import (
    assert_trend_validation,
    audit_count,
    book_with_notice,
    by_code,
    insert_asset,
    insert_category,
    insert_customer,
    insert_depot,
    insert_reservation,
    month_field,
    raises_code,
)
from kitward.category_cancellation_trend import (
    category_cancellation_trend,
    category_cancellation_trend_report,
    category_cancellation_trend_rows,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

START = "2026-01-01T00:00:00Z"
END = "2026-07-01T00:00:00Z"
POWER_LOST = (0, 0, 1, 1, 2, 2)
TOOL_LOST = (2, 2, 1, 1, 0, 0)


def seed_world(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    tool = insert_category(store, "TOOL")
    insert_category(store, "EMPTY")
    customer = insert_customer(store, "CUST-1")
    gen = insert_asset(store, "GEN-1", north, power)
    saw = insert_asset(store, "SAW-1", south, tool)
    insert_asset(store, "GEN-2", north, power)
    for month in range(1, 7):
        for index in range(2):
            for asset, pattern, kept, notice in (
                (gen, POWER_LOST, "confirmed", 1),
                (saw, TOOL_LOST, "fulfilled", None),
            ):
                lost = index < pattern[month - 1]
                book_with_notice(
                    store,
                    customer,
                    asset,
                    created=f"2026-{month:02d}-05T00:00:00Z",
                    starts=f"2026-{month:02d}-10T00:00:00Z",
                    ends=f"2026-{month:02d}-12T00:00:00Z",
                    status="cancelled" if lost else kept,
                    quoted_cents=20000,
                    daily_rate_cents=10000,
                    notice_days=notice if lost else None,
                )
    store.connection.commit()


def test_worsening_and_improving_categories_exact(store: Store) -> None:
    seed_world(store)
    before = audit_count(store)
    report = category_cancellation_trend_report(store, START, END)
    assert audit_count(store) == before
    entries = by_code(report["categories"], "category_code")
    power, tool, empty = entries["POWER"], entries["TOOL"], entries["EMPTY"]

    assert month_field(power["months"], "cancellation_rate_percent") == [
        0.0,
        0.0,
        50.0,
        50.0,
        100.0,
        100.0,
    ]
    assert power["assets"] == 2 and power["lines"] == 12
    assert power["bookings"] == 12 and power["lost"] == 6 and power["cancelled"] == 6
    assert power["cancellation_rate_percent"] == 50.0
    assert power["slope_points_per_month"] == 22.86
    assert power["intercept_percent"] == -7.14
    assert power["direction"] == "strong_worsening"
    assert power["first_half_rate_percent"] == 16.67
    assert power["second_half_rate_percent"] == 83.33
    assert power["half_rate_change_points"] == 66.67
    assert power["recent_momentum_points"] == 66.67
    assert power["peak_month"] == "2026-05" and power["peak_rate_percent"] == 100.0
    assert power["trough_month"] == "2026-01" and power["trough_rate_percent"] == 0.0
    assert power["longest_cancellation_streak"] == 4
    assert power["longest_quiet_streak"] == 2
    assert power["released_days"] == 12.0 and power["quoted_lost_cents"] == 120000
    assert power["notice_known"] == 6 and power["short_notice"] == 6
    assert power["unknown_notice"] == 0 and power["average_notice_days"] == 1.0
    assert power["share_of_lost_percent"] == 50.0 and power["rank"] == 1
    assert power["reasons"] == ["rate_worsening", "high_cancellation", "short_notice"]

    assert tool["slope_points_per_month"] == -22.86
    assert tool["direction"] == "strong_improvement"
    assert tool["half_rate_change_points"] == -66.67
    assert tool["unknown_notice"] == 6 and tool["average_notice_days"] is None
    assert tool["reasons"] == ["rate_improving", "high_cancellation", "unknown_notice"]

    assert empty["direction"] == "no_bookings" and empty["reasons"] == ["no_bookings"]
    assert empty["assets"] == 0 and empty["cancellation_rate_percent"] is None
    assert empty["months"][0]["cancellation_rate_percent"] is None

    totals = report["totals"]
    assert totals["bookings"] == 24 and totals["attributed_bookings"] == 24
    assert totals["unattributed_bookings"] == 0 and totals["lost"] == 12
    assert totals["cancellation_rate_percent"] == 50.0
    assert totals["quoted_lost_cents"] == 240000
    assert totals["quoted_lost_share_cents"] == 240000
    assert totals["fleet_direction"] == "stable"
    assert totals["fleet_slope_points_per_month"] == 0.0
    assert totals["fastest_worsening_category"] == "POWER"
    assert totals["highest_rate_category"] == "POWER"
    assert totals["categories"] == 3 and totals["categories_with_cancellations"] == 2
    assert totals["direction_counts"]["strong_worsening"] == 1
    assert totals["direction_counts"]["strong_improvement"] == 1
    assert totals["direction_counts"]["no_bookings"] == 1
    assert month_field(report["months"], "cancellation_rate_percent") == [50.0] * 6
    assert all(month_field(report["months"], "complete"))


def test_depot_filter_limit_single_and_rows(store: Store) -> None:
    seed_world(store)
    north = category_cancellation_trend_report(store, START, END, depot_code="NORTH")
    entries = by_code(north["categories"], "category_code")
    assert entries["POWER"]["bookings"] == 12 and entries["POWER"]["lost"] == 6
    assert entries["TOOL"]["direction"] == "no_bookings"
    assert north["totals"]["bookings"] == 12 and north["totals"]["lost"] == 6
    limited = category_cancellation_trend_report(store, START, END, limit=1)
    assert [e["category_code"] for e in limited["categories"]] == ["POWER"]
    assert limited["totals"]["lost"] == 12

    single = category_cancellation_trend(store, "TOOL", START, END)
    assert single["rank"] == 2 and single["fleet_lost"] == 12
    with raises_code(NotFoundError, "category_not_found"):
        category_cancellation_trend(store, "NOPE", START, END)

    rows = category_cancellation_trend_rows(category_cancellation_trend_report(store, START, END))
    assert len(rows) == 18
    assert sum(int(row["lost"]) for row in rows) == 12
    assert rows[0]["category_code"] == "POWER" and rows[0]["label"] == "2026-01"
    with raises_code(ValidationError, "bad_report"):
        category_cancellation_trend_rows({"categories": [{"category_code": "X"}]})
    with raises_code(ValidationError, "bad_report"):
        category_cancellation_trend_rows({})


def test_cross_category_split_and_unattributed(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    tool = insert_category(store, "TOOL")
    customer = insert_customer(store, "CUST-1")
    gen = insert_asset(store, "GEN-1", north, power)
    saw = insert_asset(store, "SAW-1", south, tool)
    shared = insert_reservation(
        store,
        customer,
        [(saw, 10000), (gen, 10000)],
        starts_at="2026-02-10T00:00:00Z",
        ends_at="2026-02-13T00:00:00Z",
        status="expired",
        quoted_cents=10001,
    )
    lineless = insert_reservation(
        store,
        customer,
        [],
        starts_at="2026-02-10T00:00:00Z",
        ends_at="2026-02-12T00:00:00Z",
        status="cancelled",
        quoted_cents=777,
    )
    for reservation in (shared, lineless):
        store.connection.execute(
            "UPDATE reservations SET created_at = '2026-01-05T00:00:00Z' WHERE id = ?",
            (reservation,),
        )
    store.connection.commit()
    report = category_cancellation_trend_report(store, START, "2026-04-01T00:00:00Z")
    entries = by_code(report["categories"], "category_code")
    # Remainder on the first line by depot then asset code: NORTH first.
    assert entries["POWER"]["quoted_lost_cents"] == 5001
    assert entries["TOOL"]["quoted_lost_cents"] == 5000
    assert entries["POWER"]["expired"] == 1 and entries["POWER"]["lost"] == 1
    assert entries["POWER"]["released_days"] == 3.0
    assert entries["POWER"]["direction"] == "insufficient_data"
    assert entries["POWER"]["unknown_notice"] == 0
    totals = report["totals"]
    assert totals["bookings"] == 2 and totals["attributed_bookings"] == 2
    assert totals["unattributed_bookings"] == 1 and totals["unattributed_lost"] == 1
    assert totals["unattributed_quoted_lost_cents"] == 777
    assert totals["quoted_lost_cents"] == 10778
    assert totals["quoted_lost_share_cents"] == 10001
    assert totals["unknown_notice"] == 1
    assert report["months"][1]["bookings"] == 0
    assert report["months"][1]["cancellation_rate_percent"] is None


def test_partial_months_and_offset_equivalence(store: Store) -> None:
    seed_world(store)
    report = category_cancellation_trend_report(
        store, "2026-01-15T00:00:00Z", "2026-03-15T00:00:00Z"
    )
    assert month_field(report["months"], "label") == ["2026-01", "2026-02", "2026-03"]
    assert month_field(report["months"], "complete") == [False, True, False]
    # February and March cohorts: POWER lost 0+1, TOOL lost 2+1, of eight.
    assert report["totals"]["bookings"] == 8 and report["totals"]["lost"] == 4
    offset = category_cancellation_trend_report(
        store, "2026-01-01T02:00:00+02:00", "2026-07-01T02:00:00+02:00"
    )
    plain = category_cancellation_trend_report(store, START, END)
    assert offset["totals"] == plain["totals"]


def test_empty_store(store: Store) -> None:
    report = category_cancellation_trend_report(store, START, END)
    assert report["categories"] == []
    assert report["totals"]["bookings"] == 0
    assert report["totals"]["cancellation_rate_percent"] is None
    assert report["totals"]["fastest_worsening_category"] is None
    assert report["totals"]["highest_rate_category"] is None


def test_validation(store: Store) -> None:
    assert_trend_validation(category_cancellation_trend_report, store, START, END)
    seed_world(store)
    with raises_code(NotFoundError, "depot_not_found"):
        category_cancellation_trend_report(store, START, END, depot_code="NOPE")
