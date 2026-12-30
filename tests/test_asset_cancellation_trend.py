"""Asset cancellation trend over calendar months, exact."""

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
from kitward.asset_cancellation_trend import (
    asset_cancellation_trend,
    asset_cancellation_trend_report,
    asset_cancellation_trend_rows,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

START = "2026-01-01T00:00:00Z"
END = "2026-07-01T00:00:00Z"
GEN_LOST = (0, 0, 1, 1, 2, 2)
SAW_LOST = (2, 2, 1, 1, 0, 0)


def book(
    store: Store,
    customer: int,
    asset: int,
    *,
    month: int,
    status: str,
    notice_days: int | None = None,
) -> int:
    """One two-day hire booked on the 5th, starting on the 10th."""
    return book_with_notice(
        store,
        customer,
        asset,
        created=f"2026-{month:02d}-05T00:00:00Z",
        starts=f"2026-{month:02d}-10T00:00:00Z",
        ends=f"2026-{month:02d}-12T00:00:00Z",
        status=status,
        quoted_cents=20000,
        daily_rate_cents=10000,
        notice_days=notice_days,
    )


def seed_world(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    tool = insert_category(store, "TOOL")
    customer = insert_customer(store, "CUST-1")
    gen = insert_asset(store, "GEN-1", north, power)
    saw = insert_asset(store, "SAW-1", south, tool)
    insert_asset(store, "IDLE-1", north, power)
    for month in range(1, 7):
        for index in range(2):
            lost = index < GEN_LOST[month - 1]
            book(
                store,
                customer,
                gen,
                month=month,
                status="cancelled" if lost else "confirmed",
                notice_days=1 if lost else None,
            )
            lost = index < SAW_LOST[month - 1]
            book(
                store,
                customer,
                saw,
                month=month,
                status="cancelled" if lost else "fulfilled",
            )
    store.connection.commit()


def test_worsening_and_improving_assets_exact(store: Store) -> None:
    seed_world(store)
    before = audit_count(store)
    report = asset_cancellation_trend_report(store, START, END)
    assert audit_count(store) == before
    entries = by_code(report["assets"], "asset_code")
    gen, saw, idle = entries["GEN-1"], entries["SAW-1"], entries["IDLE-1"]

    assert month_field(gen["months"], "cancellation_rate_percent") == [
        0.0,
        0.0,
        50.0,
        50.0,
        100.0,
        100.0,
    ]
    assert gen["bookings"] == 12 and gen["lost"] == 6 and gen["cancelled"] == 6
    assert gen["cancellation_rate_percent"] == 50.0
    assert gen["slope_points_per_month"] == 22.86
    assert gen["intercept_percent"] == -7.14
    assert gen["direction"] == "strong_worsening"
    assert gen["first_half_rate_percent"] == 16.67
    assert gen["second_half_rate_percent"] == 83.33
    assert gen["half_rate_change_points"] == 66.67
    assert gen["recent_momentum_points"] == 66.67
    assert gen["peak_month"] == "2026-05" and gen["peak_rate_percent"] == 100.0
    assert gen["trough_month"] == "2026-01" and gen["trough_rate_percent"] == 0.0
    assert gen["longest_cancellation_streak"] == 4
    assert gen["longest_quiet_streak"] == 2
    assert gen["released_days"] == 12.0 and gen["quoted_lost_cents"] == 120000
    assert gen["notice_known"] == 6 and gen["short_notice"] == 6
    assert gen["unknown_notice"] == 0 and gen["average_notice_days"] == 1.0
    assert gen["share_of_lost_percent"] == 50.0 and gen["rank"] == 1
    assert gen["reasons"] == ["rate_worsening", "high_cancellation", "short_notice"]

    assert saw["slope_points_per_month"] == -22.86
    assert saw["direction"] == "strong_improvement"
    assert saw["half_rate_change_points"] == -66.67
    assert saw["unknown_notice"] == 6 and saw["average_notice_days"] is None
    assert saw["reasons"] == ["rate_improving", "high_cancellation", "unknown_notice"]

    assert idle["direction"] == "no_bookings" and idle["reasons"] == ["no_bookings"]
    assert idle["cancellation_rate_percent"] is None
    assert idle["months"][0]["cancellation_rate_percent"] is None

    totals = report["totals"]
    assert totals["bookings"] == 24 and totals["lost"] == 12
    assert totals["cancellation_rate_percent"] == 50.0
    assert totals["fleet_direction"] == "stable"
    assert totals["fleet_slope_points_per_month"] == 0.0
    assert totals["fastest_worsening_asset"] == "GEN-1"
    assert totals["highest_rate_asset"] == "GEN-1"
    assert totals["direction_counts"]["strong_worsening"] == 1
    assert totals["direction_counts"]["strong_improvement"] == 1
    assert totals["direction_counts"]["no_bookings"] == 1
    assert month_field(report["months"], "cancellation_rate_percent") == [50.0] * 6
    assert all(month_field(report["months"], "complete"))


def test_filters_limit_single_and_rows(store: Store) -> None:
    seed_world(store)
    north = asset_cancellation_trend_report(store, START, END, depot_code="NORTH")
    assert [e["asset_code"] for e in north["assets"]] == ["GEN-1", "IDLE-1"]
    assert north["totals"]["bookings"] == 12 and north["totals"]["lost"] == 6
    tool = asset_cancellation_trend_report(store, START, END, category_code="TOOL")
    assert [e["asset_code"] for e in tool["assets"]] == ["SAW-1"]
    limited = asset_cancellation_trend_report(store, START, END, limit=1)
    assert [e["asset_code"] for e in limited["assets"]] == ["GEN-1"]
    assert limited["totals"]["lost"] == 12

    single = asset_cancellation_trend(store, "SAW-1", START, END)
    assert single["rank"] == 2 and single["fleet_lost"] == 12
    with raises_code(NotFoundError, "asset_not_found"):
        asset_cancellation_trend(store, "NOPE-1", START, END)

    rows = asset_cancellation_trend_rows(asset_cancellation_trend_report(store, START, END))
    assert len(rows) == 18
    assert sum(int(row["lost"]) for row in rows) == 12
    assert rows[0]["asset_code"] == "GEN-1" and rows[0]["label"] == "2026-01"
    with raises_code(ValidationError, "bad_report"):
        asset_cancellation_trend_rows({"assets": [{"asset_code": "X"}]})
    with raises_code(ValidationError, "bad_report"):
        asset_cancellation_trend_rows({})


def test_shared_lost_booking_splits_quoted_and_expired_counts(store: Store) -> None:
    depot = insert_depot(store, "NORTH")
    category = insert_category(store, "POWER")
    customer = insert_customer(store, "CUST-1")
    first = insert_asset(store, "AAA-1", depot, category)
    second = insert_asset(store, "BBB-1", depot, category)
    reservation = insert_reservation(
        store,
        customer,
        [(second, 10000), (first, 10000)],
        starts_at="2026-02-10T00:00:00Z",
        ends_at="2026-02-13T00:00:00Z",
        status="expired",
        quoted_cents=10001,
    )
    store.connection.execute(
        "UPDATE reservations SET created_at = '2026-01-05T00:00:00Z' WHERE id = ?",
        (reservation,),
    )
    store.connection.commit()
    report = asset_cancellation_trend_report(store, START, "2026-04-01T00:00:00Z")
    entries = by_code(report["assets"], "asset_code")
    assert entries["AAA-1"]["quoted_lost_cents"] == 5001
    assert entries["BBB-1"]["quoted_lost_cents"] == 5000
    assert entries["AAA-1"]["expired"] == 1 and entries["AAA-1"]["lost"] == 1
    assert entries["AAA-1"]["released_days"] == 3.0
    assert entries["AAA-1"]["direction"] == "insufficient_data"
    assert entries["AAA-1"]["unknown_notice"] == 0
    assert report["totals"]["quoted_lost_cents"] == 10001
    assert report["months"][1]["bookings"] == 0
    assert report["months"][1]["cancellation_rate_percent"] is None


def test_partial_months_and_offset_equivalence(store: Store) -> None:
    seed_world(store)
    report = asset_cancellation_trend_report(store, "2026-01-15T00:00:00Z", "2026-03-15T00:00:00Z")
    assert month_field(report["months"], "label") == ["2026-01", "2026-02", "2026-03"]
    assert month_field(report["months"], "complete") == [False, True, False]
    # February and March cohorts: GEN lost 0+1, SAW lost 2+1, of eight.
    assert report["totals"]["bookings"] == 8 and report["totals"]["lost"] == 4
    offset = asset_cancellation_trend_report(
        store, "2026-01-01T02:00:00+02:00", "2026-07-01T02:00:00+02:00"
    )
    plain = asset_cancellation_trend_report(store, START, END)
    assert offset["totals"] == plain["totals"]


def test_empty_store(store: Store) -> None:
    report = asset_cancellation_trend_report(store, START, END)
    assert report["assets"] == []
    assert report["totals"]["bookings"] == 0
    assert report["totals"]["cancellation_rate_percent"] is None
    assert report["totals"]["fastest_worsening_asset"] is None
    assert report["totals"]["highest_rate_asset"] is None


def test_validation(store: Store) -> None:
    assert_trend_validation(asset_cancellation_trend_report, store, START, END)
    seed_world(store)
    with raises_code(NotFoundError, "depot_not_found"):
        asset_cancellation_trend_report(store, START, END, depot_code="NOPE")
    with raises_code(NotFoundError, "category_not_found"):
        asset_cancellation_trend_report(store, START, END, category_code="NOPE")
