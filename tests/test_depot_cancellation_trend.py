"""Depot cancellation trend over calendar months, exact."""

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
from kitward.depot_cancellation_trend import (
    depot_cancellation_trend,
    depot_cancellation_trend_report,
    depot_cancellation_trend_rows,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

START = "2026-01-01T00:00:00Z"
END = "2026-07-01T00:00:00Z"
NORTH_LOST = (0, 0, 1, 1, 2, 2)
SOUTH_LOST = (2, 2, 1, 1, 0, 0)


def seed_world(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    insert_depot(store, "EAST", active=0)
    west = insert_depot(store, "WEST")
    power = insert_category(store, "POWER")
    tool = insert_category(store, "TOOL")
    customer = insert_customer(store, "CUST-1")
    gen = insert_asset(store, "GEN-1", north, power)
    insert_asset(store, "IDLE-1", north, power)
    saw = insert_asset(store, "SAW-1", south, tool)
    insert_asset(store, "PARKED-1", west, tool)
    # Two two-day hires a month per depot, booked on the 5th and
    # starting on the 10th; NORTH cancellations carry one day of
    # notice, SOUTH cancellations have no audit row.
    streams = ((gen, NORTH_LOST, "confirmed", True), (saw, SOUTH_LOST, "fulfilled", False))
    for month in range(1, 7):
        for index in range(2):
            for asset, lost_pattern, kept_status, noticed in streams:
                lost = index < lost_pattern[month - 1]
                book_with_notice(
                    store,
                    customer,
                    asset,
                    created=f"2026-{month:02d}-05T00:00:00Z",
                    starts=f"2026-{month:02d}-10T00:00:00Z",
                    ends=f"2026-{month:02d}-12T00:00:00Z",
                    status="cancelled" if lost else kept_status,
                    quoted_cents=20000,
                    daily_rate_cents=10000,
                    notice_days=1 if lost and noticed else None,
                )
    store.connection.commit()


def test_worsening_and_improving_depots_exact(store: Store) -> None:
    seed_world(store)
    before = audit_count(store)
    report = depot_cancellation_trend_report(store, START, END)
    assert audit_count(store) == before
    entries = by_code(report["depots"], "depot_code")
    north, south = entries["NORTH"], entries["SOUTH"]
    east, west = entries["EAST"], entries["WEST"]

    assert month_field(north["months"], "cancellation_rate_percent") == [
        0.0,
        0.0,
        50.0,
        50.0,
        100.0,
        100.0,
    ]
    assert north["bookings"] == 12 and north["lost"] == 6 and north["cancelled"] == 6
    assert north["cancellation_rate_percent"] == 50.0
    assert north["slope_points_per_month"] == 22.86
    assert north["intercept_percent"] == -7.14
    assert north["direction"] == "strong_worsening"
    assert north["first_half_rate_percent"] == 16.67
    assert north["second_half_rate_percent"] == 83.33
    assert north["half_rate_change_points"] == 66.67
    assert north["recent_momentum_points"] == 66.67
    assert north["peak_month"] == "2026-05" and north["peak_rate_percent"] == 100.0
    assert north["trough_month"] == "2026-01" and north["trough_rate_percent"] == 0.0
    assert north["longest_cancellation_streak"] == 4
    assert north["longest_quiet_streak"] == 2
    assert north["released_days"] == 12.0 and north["quoted_lost_cents"] == 120000
    assert north["notice_known"] == 6 and north["short_notice"] == 6
    assert north["unknown_notice"] == 0 and north["average_notice_days"] == 1.0
    assert north["share_of_lost_percent"] == 50.0 and north["rank"] == 1
    assert north["fleet_assets"] == 2 and north["rentable_assets"] == 2
    assert north["customers"] == 1 and north["assets"] == 1 and north["lines"] == 12
    assert north["reasons"] == ["rate_worsening", "high_cancellation", "short_notice"]

    assert south["slope_points_per_month"] == -22.86
    assert south["direction"] == "strong_improvement"
    assert south["half_rate_change_points"] == -66.67
    assert south["unknown_notice"] == 6 and south["average_notice_days"] is None
    assert south["rank"] == 2
    assert south["reasons"] == ["rate_improving", "high_cancellation", "unknown_notice"]

    assert east["active"] is False and east["direction"] == "no_bookings"
    assert east["reasons"] == ["inactive_depot", "no_bookings", "no_rentable_assets"]
    assert east["cancellation_rate_percent"] is None
    assert east["months"][0]["cancellation_rate_percent"] is None
    assert west["direction"] == "no_bookings" and west["reasons"] == ["no_bookings"]
    assert west["rentable_assets"] == 1

    totals = report["totals"]
    assert totals["bookings"] == 24 and totals["lost"] == 12
    assert totals["cancelled"] == 12 and totals["expired"] == 0
    assert totals["cancellation_rate_percent"] == 50.0
    assert totals["released_seconds"] == 12 * 2 * 86400
    assert totals["quoted_lost_cents"] == 240000
    assert totals["depots"] == 4 and totals["active_depots"] == 3
    assert totals["depots_with_cancellations"] == 2
    assert totals["unattributed_bookings"] == 0
    assert totals["fleet_direction"] == "stable"
    assert totals["fleet_slope_points_per_month"] == 0.0
    assert totals["fastest_worsening_depot"] == "NORTH"
    assert totals["highest_rate_depot"] == "NORTH"
    assert totals["direction_counts"]["strong_worsening"] == 1
    assert totals["direction_counts"]["strong_improvement"] == 1
    assert totals["direction_counts"]["no_bookings"] == 2
    assert month_field(report["months"], "cancellation_rate_percent") == [50.0] * 6
    assert month_field(report["months"], "bookings") == [4] * 6
    assert all(month_field(report["months"], "complete"))


def test_category_filter_limit_single_and_rows(store: Store) -> None:
    seed_world(store)
    power = depot_cancellation_trend_report(store, START, END, category_code="POWER")
    entries = by_code(power["depots"], "depot_code")
    assert entries["NORTH"]["bookings"] == 12 and entries["NORTH"]["lost"] == 6
    assert entries["SOUTH"]["bookings"] == 0
    assert entries["SOUTH"]["direction"] == "no_bookings"
    assert power["totals"]["bookings"] == 12 and power["totals"]["lost"] == 6
    assert power["category_code"] == "POWER"
    tool = depot_cancellation_trend_report(store, START, END, category_code="TOOL")
    assert by_code(tool["depots"], "depot_code")["SOUTH"]["bookings"] == 12
    assert by_code(tool["depots"], "depot_code")["NORTH"]["bookings"] == 0
    limited = depot_cancellation_trend_report(store, START, END, limit=1)
    assert [e["depot_code"] for e in limited["depots"]] == ["NORTH"]
    assert limited["totals"]["lost"] == 12

    single = depot_cancellation_trend(store, "SOUTH", START, END)
    assert single["rank"] == 2 and single["fleet_lost"] == 12
    with raises_code(NotFoundError, "depot_not_found"):
        depot_cancellation_trend(store, "NOPE", START, END)

    rows = depot_cancellation_trend_rows(depot_cancellation_trend_report(store, START, END))
    assert len(rows) == 24
    assert sum(int(row["lost"]) for row in rows) == 12
    assert sum(int(row["bookings"]) for row in rows) == 24
    assert rows[0]["depot_code"] == "NORTH" and rows[0]["label"] == "2026-01"
    assert rows[0]["lines"] == 2 and rows[0]["assets"] == 1
    with raises_code(ValidationError, "bad_report"):
        depot_cancellation_trend_rows({"depots": [{"depot_code": "X"}]})
    with raises_code(ValidationError, "bad_report"):
        depot_cancellation_trend_rows({})


def test_cross_depot_and_line_less_bookings(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    category = insert_category(store, "POWER")
    customer = insert_customer(store, "CUST-1")
    first = insert_asset(store, "AAA-1", north, category)
    second = insert_asset(store, "BBB-1", south, category)
    # First line by depot code is NORTH, so the whole booking lands
    # there once, at full quoted value, however the lines were given.
    reservation = insert_reservation(
        store,
        customer,
        [(second, 10000), (first, 10000)],
        starts_at="2026-02-10T00:00:00Z",
        ends_at="2026-02-13T00:00:00Z",
        status="expired",
        quoted_cents=10001,
    )
    line_less = insert_reservation(
        store,
        customer,
        [],
        starts_at="2026-02-10T00:00:00Z",
        ends_at="2026-02-12T00:00:00Z",
        status="cancelled",
        quoted_cents=777,
    )
    for reservation_id in (reservation, line_less):
        store.connection.execute(
            "UPDATE reservations SET created_at = '2026-01-05T00:00:00Z' WHERE id = ?",
            (reservation_id,),
        )
    store.connection.execute(
        "INSERT INTO audit_log(actor, action, entity, entity_id, detail, created_at) "
        "VALUES ('op', 'reservation.cancelled', 'reservation', ?, '', "
        "'2026-02-09T00:00:00Z')",
        (line_less,),
    )
    store.connection.commit()
    report = depot_cancellation_trend_report(store, START, "2026-04-01T00:00:00Z")
    entries = by_code(report["depots"], "depot_code")
    assert entries["NORTH"]["bookings"] == 1 and entries["NORTH"]["lost"] == 1
    assert entries["NORTH"]["expired"] == 1
    assert entries["NORTH"]["quoted_lost_cents"] == 10001
    assert entries["NORTH"]["released_days"] == 3.0
    assert entries["NORTH"]["lines"] == 2 and entries["NORTH"]["assets"] == 2
    assert entries["NORTH"]["direction"] == "insufficient_data"
    assert entries["NORTH"]["unknown_notice"] == 0
    assert entries["SOUTH"]["bookings"] == 0
    assert entries["SOUTH"]["direction"] == "no_bookings"
    unattributed = entries["unattributed"]
    assert unattributed["bookings"] == 1 and unattributed["cancelled"] == 1
    assert unattributed["quoted_lost_cents"] == 777
    assert unattributed["released_days"] == 2.0
    assert unattributed["notice_known"] == 1 and unattributed["short_notice"] == 1
    assert unattributed["average_notice_days"] == 1.0
    totals = report["totals"]
    assert totals["bookings"] == 2 and totals["lost"] == 2
    assert totals["quoted_lost_cents"] == 10778
    assert totals["unattributed_bookings"] == 1
    assert totals["depots_with_cancellations"] == 1
    assert totals["fastest_worsening_depot"] is None
    assert totals["highest_rate_depot"] == "NORTH"
    assert report["months"][1]["bookings"] == 0
    assert report["months"][1]["cancellation_rate_percent"] is None
    rows = depot_cancellation_trend_rows(report)
    assert sum(int(row["lost"]) for row in rows) == 2


def test_partial_months_and_offset_equivalence(store: Store) -> None:
    seed_world(store)
    report = depot_cancellation_trend_report(store, "2026-01-15T00:00:00Z", "2026-03-15T00:00:00Z")
    assert month_field(report["months"], "label") == ["2026-01", "2026-02", "2026-03"]
    assert month_field(report["months"], "complete") == [False, True, False]
    # February and March cohorts: NORTH lost 0+1, SOUTH lost 2+1, of eight.
    assert report["totals"]["bookings"] == 8 and report["totals"]["lost"] == 4
    offset = depot_cancellation_trend_report(
        store, "2026-01-01T02:00:00+02:00", "2026-07-01T02:00:00+02:00"
    )
    plain = depot_cancellation_trend_report(store, START, END)
    assert offset["totals"] == plain["totals"]


def test_empty_store(store: Store) -> None:
    report = depot_cancellation_trend_report(store, START, END)
    assert report["depots"] == []
    assert report["totals"]["bookings"] == 0
    assert report["totals"]["cancellation_rate_percent"] is None
    assert report["totals"]["fastest_worsening_depot"] is None
    assert report["totals"]["highest_rate_depot"] is None


def test_validation(store: Store) -> None:
    assert_trend_validation(depot_cancellation_trend_report, store, START, END)
    seed_world(store)
    with raises_code(NotFoundError, "category_not_found"):
        depot_cancellation_trend_report(store, START, END, category_code="NOPE")
