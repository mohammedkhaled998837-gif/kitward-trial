"""Kit cancellation trend over calendar months, exact."""

from __future__ import annotations

from conftest import TREND_JUL_END_TEXT as END
from conftest import TREND_START_TEXT as START
from conftest import (
    assert_count_values,
    assert_empty_trend,
    assert_fields,
    assert_month_fields,
    assert_partial_offset_totals,
    assert_rows_sum,
    assert_trend_rows_refuse_foreign,
    assert_trend_validation,
    book_with_notice,
    by_code,
    entry_codes,
    insert_reservation,
    month_field,
    raises_code,
    read_only,
    seed_trend_registry,
    trend_world,
)
from kitward.errors import NotFoundError
from kitward.kit_cancellation_trend import (
    kit_cancellation_trend,
    kit_cancellation_trend_report,
    kit_cancellation_trend_rows,
)
from kitward.store import Store

A_LOST = (0, 0, 1, 1, 2, 2)
SAW_LOST = (2, 2, 1, 1, 0, 0)


def seed_world(store: Store) -> None:
    """KIT-A is GEN-1 + DRILL-1 hired whole; KIT-B is SAW-1 + DRILL-1.

    Two whole A bookings a month, lost on the A pattern with one day
    of notice, and two saw-only bookings a month, lost on the mirror
    pattern with no audit row. B is touched by both through the
    drill, so it sees four bookings and two lost every month and is
    never whole.
    """
    ids = seed_trend_registry(
        store,
        ("NORTH", "SOUTH"),
        ("POWER",),
        ("CUST-1",),
        (("GEN-1", "NORTH", "POWER"), ("DRILL-1", "NORTH", "POWER"), ("SAW-1", "SOUTH", "POWER")),
        (("KIT-A", ("GEN-1", "DRILL-1")), ("KIT-B", ("SAW-1", "DRILL-1")), ("KIT-EMPTY", ())),
    )
    customer, gen, drill, saw = ids["CUST-1"], ids["GEN-1"], ids["DRILL-1"], ids["SAW-1"]
    streams = (
        ([gen, drill], A_LOST, "confirmed", 20000, True),
        ([saw], SAW_LOST, "fulfilled", 10000, False),
    )
    for month in range(1, 7):
        for index in range(2):
            for asset_ids, lost_pattern, kept_status, quoted, noticed in streams:
                lost = index < lost_pattern[month - 1]
                book_with_notice(
                    store,
                    customer,
                    asset_ids,
                    created=f"2026-{month:02d}-05T00:00:00Z",
                    starts=f"2026-{month:02d}-10T00:00:00Z",
                    ends=f"2026-{month:02d}-12T00:00:00Z",
                    status="cancelled" if lost else kept_status,
                    quoted_cents=quoted,
                    daily_rate_cents=10000,
                    notice_days=1 if lost and noticed else None,
                )
    store.connection.commit()


world = trend_world(seed_world)


def test_worsening_kit_and_never_whole_kit_exact(world: Store) -> None:
    with read_only(world):
        report = kit_cancellation_trend_report(world, START, END)
    entries = by_code(report["kits"], "kit_code")
    kit_a, kit_b, empty = entries["KIT-A"], entries["KIT-B"], entries["KIT-EMPTY"]

    assert_month_fields(
        kit_a["months"], cancellation_rate_percent=[0.0, 0.0, 50.0, 50.0, 100.0, 100.0]
    )
    assert kit_a["bookings"] == 12 and kit_a["lost"] == 6 and kit_a["cancelled"] == 6
    assert kit_a["whole_bookings"] == 12 and kit_a["partial_bookings"] == 0
    assert kit_a["whole_lost"] == 6 and kit_a["partial_lost"] == 0
    assert kit_a["cancellation_rate_percent"] == 50.0
    assert kit_a["slope_points_per_month"] == 22.86
    assert kit_a["intercept_percent"] == -7.14
    assert kit_a["direction"] == "strong_worsening"
    assert kit_a["first_half_rate_percent"] == 16.67
    assert kit_a["second_half_rate_percent"] == 83.33
    assert kit_a["half_rate_change_points"] == 66.67
    assert kit_a["recent_momentum_points"] == 66.67
    assert kit_a["peak_month"] == "2026-05" and kit_a["peak_rate_percent"] == 100.0
    assert kit_a["trough_month"] == "2026-01" and kit_a["trough_rate_percent"] == 0.0
    assert kit_a["longest_cancellation_streak"] == 4
    assert kit_a["longest_quiet_streak"] == 2
    # Six lost whole bookings: two components, two days, 200.00 each.
    assert kit_a["released_days"] == 24.0 and kit_a["quoted_lost_cents"] == 120000
    assert kit_a["notice_known"] == 6 and kit_a["short_notice"] == 6
    assert kit_a["unknown_notice"] == 0 and kit_a["average_notice_days"] == 1.0
    assert kit_a["share_of_lost_percent"] == 33.33 and kit_a["rank"] == 2
    assert kit_a["component_codes"] == ["DRILL-1", "GEN-1"]
    assert kit_a["reasons"] == ["rate_worsening", "high_cancellation", "short_notice"]

    assert month_field(kit_b["months"], "bookings") == [4] * 6
    assert month_field(kit_b["months"], "lost") == [2] * 6
    assert kit_b["bookings"] == 24 and kit_b["lost"] == 12
    assert kit_b["whole_bookings"] == 0 and kit_b["partial_bookings"] == 24
    assert kit_b["whole_lost"] == 0 and kit_b["partial_lost"] == 12
    assert kit_b["slope_points_per_month"] == 0.0 and kit_b["direction"] == "stable"
    # Drill share of each lost A booking plus each lost saw booking.
    assert kit_b["released_days"] == 24.0 and kit_b["quoted_lost_cents"] == 120000
    assert kit_b["notice_known"] == 6 and kit_b["short_notice"] == 6
    assert kit_b["unknown_notice"] == 6 and kit_b["average_notice_days"] == 1.0
    assert kit_b["share_of_lost_percent"] == 66.67 and kit_b["rank"] == 1
    assert_fields(
        kit_b, reasons=["high_cancellation", "short_notice", "unknown_notice", "never_whole"]
    )

    assert empty["direction"] == "no_bookings" and empty["empty"] is True
    assert empty["reasons"] == ["no_bookings", "empty"]
    assert empty["cancellation_rate_percent"] is None
    assert empty["months"][0]["cancellation_rate_percent"] is None

    totals = report["totals"]
    assert totals["bookings"] == 36 and totals["distinct_bookings"] == 24
    assert totals["lost"] == 18 and totals["distinct_lost"] == 12
    assert totals["cancellation_rate_percent"] == 50.0
    # Kit-attributed fleet rate climbs 33.33 to 66.67 as A worsens.
    assert totals["fleet_direction"] == "strong_worsening"
    assert totals["fleet_slope_points_per_month"] == 7.62
    assert totals["fastest_worsening_kit"] == "KIT-A"
    assert totals["highest_rate_kit"] == "KIT-B"
    assert totals["kits"] == 3 and totals["empty_kits"] == 1
    assert totals["kits_with_cancellations"] == 2
    assert_count_values(totals, "direction_counts", strong_worsening=1, stable=1, no_bookings=1)
    assert month_field(report["months"], "distinct_bookings") == [4] * 6
    assert month_field(report["months"], "distinct_lost") == [2] * 6
    assert month_field(report["months"], "active_kits") == [2] * 6
    assert all(month_field(report["months"], "complete"))


def test_filter_limit_single_and_rows(world: Store) -> None:
    only_a = kit_cancellation_trend_report(world, START, END, kit_code="KIT-A")
    assert entry_codes(only_a, "kits", "kit_code") == ["KIT-A"]
    assert only_a["kits"][0]["rank"] == 2
    assert only_a["totals"]["bookings"] == 36 and only_a["totals"]["lost"] == 18
    limited = kit_cancellation_trend_report(world, START, END, limit=1)
    assert entry_codes(limited, "kits", "kit_code") == ["KIT-B"]
    assert limited["totals"]["lost"] == 18

    single = kit_cancellation_trend(world, "KIT-A", START, END)
    assert single["rank"] == 2 and single["fleet_lost"] == 18
    with raises_code(NotFoundError, "kit_not_found"):
        kit_cancellation_trend(world, "NOPE", START, END)

    rows = kit_cancellation_trend_rows(kit_cancellation_trend_report(world, START, END))
    assert len(rows) == 18
    assert_rows_sum(rows, "lost", 18)
    assert rows[0]["kit_code"] == "KIT-B" and rows[0]["label"] == "2026-01"
    assert rows[0]["whole"] == 0 and rows[0]["partial"] == 4
    assert_trend_rows_refuse_foreign(kit_cancellation_trend_rows, "kits", "kit_code", "X")


def test_expired_whole_booking_and_unrentable_component(store: Store) -> None:
    ids = seed_trend_registry(
        store,
        ("NORTH",),
        ("POWER",),
        ("CUST-1",),
        (("AAA-1", "NORTH", "POWER"), ("BBB-1", "NORTH", "POWER")),
        (("KIT-A", ("AAA-1", "BBB-1")),),
    )
    customer, first, second = ids["CUST-1"], ids["AAA-1"], ids["BBB-1"]
    store.connection.execute("UPDATE assets SET status = 'retired' WHERE id = ?", (second,))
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
        "UPDATE reservations SET created_at = '2026-01-05T00:00:00Z' WHERE id = ?", (reservation,)
    )
    store.connection.commit()
    report = kit_cancellation_trend_report(store, START, "2026-04-01T00:00:00Z")
    entry = by_code(report["kits"], "kit_code")["KIT-A"]
    # Both component shares come back to the one kit, odd cent included.
    assert entry["quoted_lost_cents"] == 10001
    assert entry["expired"] == 1 and entry["lost"] == 1
    assert entry["whole_bookings"] == 1 and entry["whole_lost"] == 1
    assert entry["released_days"] == 6.0
    assert entry["direction"] == "insufficient_data"
    assert entry["unknown_notice"] == 0
    assert entry["unrentable_components"] == 1
    assert entry["reasons"] == ["unrentable_component"]
    assert report["totals"]["quoted_lost_cents"] == 10001
    assert report["months"][1]["bookings"] == 0
    assert report["months"][1]["cancellation_rate_percent"] is None


def test_partial_months_and_offset_equivalence(world: Store) -> None:
    # February and March cohorts: eight distinct bookings, four lost.
    assert_partial_offset_totals(
        kit_cancellation_trend_report,
        world,
        START,
        END,
        distinct_bookings=8,
        distinct_lost=4,
        bookings=12,
        lost=5,
    )


def test_empty_store(store: Store) -> None:
    assert_empty_trend(
        kit_cancellation_trend_report,
        store,
        START,
        END,
        "kits",
        bookings=0,
        distinct_bookings=0,
        cancellation_rate_percent=None,
        fastest_worsening_kit=None,
        highest_rate_kit=None,
    )


def test_validation(store: Store) -> None:
    assert_trend_validation(kit_cancellation_trend_report, store, START, END)
    seed_world(store)
    with raises_code(NotFoundError, "kit_not_found"):
        kit_cancellation_trend_report(store, START, END, kit_code="NOPE")
