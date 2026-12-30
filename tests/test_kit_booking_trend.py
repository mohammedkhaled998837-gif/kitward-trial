"""Kit booking trend over calendar months, exact."""

from __future__ import annotations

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
from kitward.errors import NotFoundError, ValidationError
from kitward.kit_booking_trend import (
    kit_booking_trend,
    kit_booking_trend_report,
    kit_booking_trend_rows,
)
from kitward.store import Store

START = "2026-01-01T00:00:00Z"
END = "2026-07-01T00:00:00Z"


def insert_kit(store: Store, code: str, asset_ids: list[int]) -> int:
    cursor = store.connection.execute(
        "INSERT INTO kits(code, name, created_at) VALUES (?, ?, ?)",
        (code, f"Kit {code}", START),
    )
    kit_id = int(cursor.lastrowid or 0)
    for asset_id in asset_ids:
        store.connection.execute(
            "INSERT INTO kit_items(kit_id, asset_id) VALUES (?, ?)", (kit_id, asset_id)
        )
    return kit_id


def insert_booking(
    store: Store,
    customer: int,
    asset_ids: list[int],
    *,
    month: int,
    status: str,
    quoted_cents: int,
) -> None:
    """Created on the 1st, starting on the 8th: seven days of lead."""
    book_reservation(
        store,
        customer,
        [(asset_id, 10000) for asset_id in asset_ids],
        created=f"2026-{month:02d}-01T00:00:00Z",
        starts=f"2026-{month:02d}-08T00:00:00Z",
        ends=f"2026-{month:02d}-10T00:00:00Z",
        status=status,
        quoted_cents=quoted_cents,
    )


def seed_world(store: Store) -> None:
    """Jan-Jun 2026: KIT-A whole bookings 1..6, KIT-B saw bookings 6..1.

    KIT-A is GEN-1 + DRILL-1 and every A booking hires both, so it is
    whole and quoted 10001 cents split 5001/5000 by depot order.
    KIT-B is SAW-1 + DRILL-1: saw-only bookings are partial, and the
    A bookings also touch it through the drill, so B sees a flat
    seven bookings a month. One A booking is cancelled in each even
    month; saw bookings are fulfilled.
    """
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    customer = insert_customer(store, "CUST-1")
    gen = insert_asset(store, "GEN-1", north, power)
    saw = insert_asset(store, "SAW-1", south, power)
    drill = insert_asset(store, "DRILL-1", south, power)
    insert_kit(store, "KIT-A", [gen, drill])
    insert_kit(store, "KIT-B", [saw, drill])
    insert_kit(store, "KIT-EMPTY", [])
    for month in range(1, 7):
        for index in range(month):
            insert_booking(
                store,
                customer,
                [gen, drill],
                month=month,
                status="cancelled" if month % 2 == 0 and index == 0 else "confirmed",
                quoted_cents=10001,
            )
        for _ in range(7 - month):
            insert_booking(
                store, customer, [saw], month=month, status="fulfilled", quoted_cents=2500
            )


def test_booking_trend_exact(store: Store) -> None:
    seed_world(store)
    before = audit_count(store)
    report = kit_booking_trend_report(store, START, END)
    assert audit_count(store) == before
    kits = by_code(report["kits"], "kit_code")
    kit_a, kit_b, empty = kits["KIT-A"], kits["KIT-B"], kits["KIT-EMPTY"]

    assert [m["bookings"] for m in kit_a["months"]] == [1, 2, 3, 4, 5, 6]
    assert kit_a["bookings"] == 21
    assert kit_a["whole_kit_bookings"] == 21
    assert kit_a["partial_bookings"] == 0
    assert kit_a["whole_share_percent"] == 100.0
    assert kit_a["confirmed"] == 18
    assert kit_a["cancelled"] == 3
    assert kit_a["conversion_percent"] == 85.71
    assert kit_a["cancellation_percent"] == 14.29
    assert kit_a["quoted_cents"] == 210021
    assert kit_a["confirmed_quoted_cents"] == 180018
    assert kit_a["mean_quoted_cents"] == 10001.0
    assert kit_a["mean_lead_seconds"] == 604800.0
    assert kit_a["direction"] == "strong_growth"
    assert kit_a["peak_month"] == "2026-06"
    assert kit_a["trough_month"] == "2026-01"
    assert kit_a["first_half_share_percent"] == 22.22
    assert kit_a["second_half_share_percent"] == 41.67
    assert kit_a["share_shift_points"] == 19.44
    assert "bookings_growing" in kit_a["reasons"]
    assert "share_gaining" in kit_a["reasons"]
    assert kit_a["rank"] == 2
    january = kit_a["months"][0]
    assert january["rate_per_month"] == 0.9677
    assert january["share_percent"] == 12.5
    assert january["conversion_percent"] == 100.0

    assert [m["bookings"] for m in kit_b["months"]] == [7, 7, 7, 7, 7, 7]
    assert kit_b["bookings"] == 42
    assert kit_b["whole_kit_bookings"] == 0
    assert kit_b["partial_bookings"] == 42
    assert kit_b["fulfilled"] == 21
    assert kit_b["confirmed"] == 18
    assert kit_b["cancelled"] == 3
    assert kit_b["conversion_percent"] == 92.86
    # Saw quotes whole plus the drill half of every A quote.
    assert kit_b["quoted_cents"] == 21 * 2500 + 21 * 5000
    assert kit_b["direction"] == "stable"
    assert "never_whole" in kit_b["reasons"]
    assert kit_b["rank"] == 1

    assert empty["bookings"] == 0
    assert empty["direction"] == "no_bookings"
    assert empty["reasons"] == ["empty"]
    assert empty["conversion_percent"] is None
    assert empty["mean_lead_seconds"] is None
    assert empty["rank"] == 3

    assert [m["bookings"] for m in report["months"]] == [8, 9, 10, 11, 12, 13]
    assert [m["distinct_bookings"] for m in report["months"]] == [7, 7, 7, 7, 7, 7]
    assert all(m["complete"] for m in report["months"])
    totals = report["totals"]
    assert totals["bookings"] == 63
    assert totals["distinct_bookings"] == 42
    assert totals["kits"] == 3
    assert totals["kits_with_bookings"] == 2
    assert totals["empty_kits"] == 1
    assert totals["fastest_growing_kit"] == "KIT-A"
    assert totals["direction_counts"]["strong_growth"] == 1
    assert totals["direction_counts"]["stable"] == 1
    assert totals["direction_counts"]["no_bookings"] == 1


def test_single_limit_rows_and_filter(store: Store) -> None:
    seed_world(store)
    single = kit_booking_trend(store, "KIT-A", START, END)
    assert single["kit_code"] == "KIT-A"
    assert single["rank"] == 2
    assert single["fleet_bookings"] == 63
    assert single["distinct_bookings"] == 42
    with raises_code(NotFoundError, "kit_not_found"):
        kit_booking_trend(store, "KIT-NOPE", START, END)

    limited = kit_booking_trend_report(store, START, END, limit=1)
    assert [e["kit_code"] for e in limited["kits"]] == ["KIT-B"]
    assert limited["totals"]["bookings"] == 63

    filtered = kit_booking_trend_report(store, START, END, kit_code="KIT-A")
    assert [e["kit_code"] for e in filtered["kits"]] == ["KIT-A"]
    assert filtered["kits"][0]["rank"] == 2
    assert filtered["totals"]["bookings"] == 63

    rows = kit_booking_trend_rows(kit_booking_trend_report(store, START, END))
    assert len(rows) == 18
    assert sum(int(row["bookings"]) for row in rows) == 63
    assert rows[0]["kit_code"] == "KIT-B"
    with raises_code(ValidationError, "bad_report"):
        kit_booking_trend_rows({"kits": "nope"})
    with raises_code(ValidationError, "bad_report"):
        kit_booking_trend_rows({"kits": [{"kit_code": "X"}]})


def test_partial_months_and_offset_equivalence(store: Store) -> None:
    seed_world(store)
    report = kit_booking_trend_report(store, "2026-01-15T00:00:00Z", "2026-03-15T00:00:00Z")
    # Cohort is by creation: February bookings only, whole month.
    assert [m["label"] for m in report["months"]] == ["2026-01", "2026-02", "2026-03"]
    assert [m["complete"] for m in report["months"]] == [False, True, False]
    assert [m["distinct_bookings"] for m in report["months"]] == [0, 7, 7]
    kits = by_code(report["kits"], "kit_code")
    assert kits["KIT-A"]["bookings"] == 5
    assert kits["KIT-B"]["bookings"] == 14

    offset = kit_booking_trend_report(
        store, "2026-01-01T02:00:00+02:00", "2026-07-01T02:00:00+02:00"
    )
    plain = kit_booking_trend_report(store, START, END)
    assert offset == plain


def test_empty_store(store: Store) -> None:
    report = kit_booking_trend_report(store, START, END)
    assert report["kits"] == []
    assert report["totals"]["bookings"] == 0
    assert report["totals"]["distinct_bookings"] == 0
    assert report["totals"]["fleet_direction"] == "no_bookings"
    assert report["totals"]["fastest_growing_kit"] is None


def test_validation(store: Store) -> None:
    assert_trend_validation(kit_booking_trend_report, store, START, END)
