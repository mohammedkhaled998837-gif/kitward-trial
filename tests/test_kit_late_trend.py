"""Kit late trend over calendar months, exact."""

from __future__ import annotations

from conftest import (
    assert_trend_validation,
    audit_count,
    by_code,
    hire_returned_at,
    insert_asset,
    insert_category,
    insert_charge,
    insert_customer,
    insert_depot,
    insert_still_out_hire,
    raises_code,
    seed_monthly_late_hires,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.kit_late_trend import kit_late_trend, kit_late_trend_report, kit_late_trend_rows
from kitward.store import Store

START = "2026-01-01T00:00:00Z"
END = "2026-07-01T00:00:00Z"
A_LATE = (0, 0, 1, 1, 2, 2)
SAW_LATE = (2, 2, 1, 1, 0, 0)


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


def seed_world(store: Store) -> None:
    """KIT-A is GEN-1 + DRILL-1 hired whole; KIT-B is SAW-1 + DRILL-1.

    Two whole A hires a month, late on the A pattern and charged
    300.00 against 400.00 expected, and two saw-only hires a month,
    late on the mirror pattern and charged in full. B is touched by
    both through the drill, so it sees four returns and two late
    every month and is never whole.
    """
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    customer = insert_customer(store, "CUST-1")
    gen = insert_asset(store, "GEN-1", north, power)
    drill = insert_asset(store, "DRILL-1", north, power)
    saw = insert_asset(store, "SAW-1", south, power)
    insert_kit(store, "KIT-A", [gen, drill])
    insert_kit(store, "KIT-B", [saw, drill])
    insert_kit(store, "KIT-EMPTY", [])
    seed_monthly_late_hires(
        store,
        customer,
        [gen, drill],
        [saw],
        first_late=A_LATE,
        second_late=SAW_LATE,
        first_charged_cents=30000,
        second_charged_cents=20000,
    )
    insert_still_out_hire(store, customer, [gen, drill])


def test_worsening_kit_and_shared_component_exact(store: Store) -> None:
    seed_world(store)
    before = audit_count(store)
    report = kit_late_trend_report(store, START, END)
    assert audit_count(store) == before
    assert report["grace_seconds"] == 7200
    entries = by_code(report["kits"], "kit_code")
    kit_a, kit_b, empty = entries["KIT-A"], entries["KIT-B"], entries["KIT-EMPTY"]

    assert [m["late_rate_percent"] for m in kit_a["months"]] == [
        0.0,
        0.0,
        50.0,
        50.0,
        100.0,
        100.0,
    ]
    assert kit_a["returns"] == 12 and kit_a["late"] == 6 and kit_a["on_time"] == 6
    assert kit_a["whole_returns"] == 12 and kit_a["partial_returns"] == 0
    assert kit_a["whole_late"] == 6 and kit_a["partial_late"] == 0
    assert kit_a["late_rate_percent"] == 50.0
    assert kit_a["slope_points_per_month"] == 22.86
    assert kit_a["intercept_percent"] == -7.14
    assert kit_a["direction"] == "strong_worsening"
    assert kit_a["first_half_rate_percent"] == 16.67
    assert kit_a["second_half_rate_percent"] == 83.33
    assert kit_a["half_rate_change_points"] == 66.67
    assert kit_a["recent_momentum_points"] == 66.67
    assert kit_a["peak_month"] == "2026-05" and kit_a["trough_month"] == "2026-01"
    assert kit_a["longest_late_streak"] == 4 and kit_a["longest_clean_streak"] == 2
    # Six late whole hires: two billable days on each of two components.
    assert kit_a["late_days"] == 24 and kit_a["average_late_days"] == 4.0
    assert kit_a["max_late_days"] == 2 and kit_a["late_seconds"] == 6 * 50 * 3600 * 2
    assert kit_a["expected_cents"] == 240000 and kit_a["charged_cents"] == 180000
    assert kit_a["variance_cents"] == -60000
    assert kit_a["still_out_overdue"] == 1 and kit_a["still_out_whole"] == 1
    assert kit_a["still_out_billable"] == 1 and kit_a["still_out_max_days"] == 11
    assert kit_a["reasons"] == [
        "rate_worsening",
        "high_late_rate",
        "fees_waived",
        "still_out_overdue",
    ]

    # B sees both hire streams through the drill: flat half late.
    assert kit_b["returns"] == 24 and kit_b["late"] == 12
    assert kit_b["whole_returns"] == 0 and kit_b["partial_returns"] == 24
    assert kit_b["whole_late"] == 0 and kit_b["partial_late"] == 12
    assert [m["late_rate_percent"] for m in kit_b["months"]] == [50.0] * 6
    assert kit_b["slope_points_per_month"] == 0.0 and kit_b["direction"] == "stable"
    assert kit_b["late_days"] == 24 and kit_b["late_seconds"] == 12 * 50 * 3600
    assert kit_b["expected_cents"] == 240000 and kit_b["charged_cents"] == 210000
    assert kit_b["variance_cents"] == -30000
    assert kit_b["share_of_late_percent"] == 66.67 and kit_b["rank"] == 1
    assert kit_b["still_out_overdue"] == 1 and kit_b["still_out_whole"] == 0
    assert kit_b["reasons"] == [
        "high_late_rate",
        "fees_waived",
        "never_whole",
        "still_out_overdue",
    ]
    assert kit_a["rank"] == 2 and kit_a["share_of_late_percent"] == 33.33

    assert empty["direction"] == "no_returns"
    assert empty["reasons"] == ["no_returns", "empty"]
    assert empty["late_rate_percent"] is None and empty["average_late_days"] is None
    assert empty["months"][0]["late_rate_percent"] is None

    totals = report["totals"]
    assert totals["returns"] == 36 and totals["distinct_returns"] == 24
    assert totals["late"] == 18 and totals["distinct_late"] == 12
    assert totals["late_rate_percent"] == 50.0
    assert totals["late_days"] == 48 and totals["expected_cents"] == 480000
    assert totals["charged_cents"] == 390000 and totals["variance_cents"] == -90000
    assert totals["still_out_overdue"] == 2 and totals["distinct_still_out_overdue"] == 1
    assert totals["still_out_billable"] == 2 and totals["distinct_still_out_billable"] == 1
    assert totals["fleet_direction"] == "strong_worsening"
    assert totals["fleet_slope_points_per_month"] == 7.62
    assert totals["fastest_worsening_kit"] == "KIT-A"
    assert totals["highest_rate_kit"] == "KIT-B"
    assert totals["direction_counts"]["strong_worsening"] == 1
    assert totals["direction_counts"]["stable"] == 1
    assert totals["direction_counts"]["no_returns"] == 1
    assert [m["returns"] for m in report["months"]] == [6] * 6
    assert [m["distinct_returns"] for m in report["months"]] == [4] * 6
    assert [m["late"] for m in report["months"]] == [2, 2, 3, 3, 4, 4]
    assert all(m["complete"] for m in report["months"])


def test_filter_limit_single_and_rows(store: Store) -> None:
    seed_world(store)
    only = kit_late_trend_report(store, START, END, kit_code="KIT-A")
    assert [e["kit_code"] for e in only["kits"]] == ["KIT-A"]
    assert only["kits"][0]["rank"] == 2
    assert only["totals"]["returns"] == 36 and only["totals"]["late"] == 18
    limited = kit_late_trend_report(store, START, END, limit=1)
    assert [e["kit_code"] for e in limited["kits"]] == ["KIT-B"]
    assert limited["totals"]["late"] == 18

    single = kit_late_trend(store, "KIT-A", START, END)
    assert single["rank"] == 2 and single["fleet_late"] == 18
    with raises_code(NotFoundError, "kit_not_found"):
        kit_late_trend(store, "NOPE", START, END)
    with raises_code(NotFoundError, "kit_not_found"):
        kit_late_trend_report(store, START, END, kit_code="NOPE")

    rows = kit_late_trend_rows(kit_late_trend_report(store, START, END))
    assert len(rows) == 18
    assert sum(int(row["late"]) for row in rows) == 18
    assert sum(int(row["charged_cents"]) for row in rows) == 390000
    assert rows[0]["kit_code"] == "KIT-B" and rows[0]["label"] == "2026-01"
    with raises_code(ValidationError, "bad_report"):
        kit_late_trend_rows({"kits": [{"kit_code": "X"}]})
    with raises_code(ValidationError, "bad_report"):
        kit_late_trend_rows({})


def test_odd_cent_split_grace_early_and_retired_component(store: Store) -> None:
    depot = insert_depot(store, "NORTH")
    category = insert_category(store, "POWER")
    customer = insert_customer(store, "CUST-1")
    first = insert_asset(store, "AAA-1", depot, category)
    second = insert_asset(store, "BBB-1", depot, category, status="retired")
    insert_kit(store, "KIT-X", [first, second])
    # Whole hire due 10 Feb, back 11 Feb 03:00: 27 hours over, two billable days.
    hire_returned_at(
        store,
        1,
        customer,
        [second, first],
        checked_out_at="2026-02-08T00:00:00Z",
        due_at="2026-02-10T00:00:00Z",
        returned_at="2026-02-11T03:00:00Z",
    )
    insert_charge(store, 1, "late", 10001, "2026-02-11T03:00:00Z")
    # AAA back an hour after due in March: within grace, not late.
    hire_returned_at(
        store,
        2,
        customer,
        [first],
        checked_out_at="2026-03-08T00:00:00Z",
        due_at="2026-03-10T00:00:00Z",
        returned_at="2026-03-10T01:00:00Z",
    )
    # BBB back a day early in March.
    hire_returned_at(
        store,
        3,
        customer,
        [second],
        checked_out_at="2026-03-08T00:00:00Z",
        due_at="2026-03-10T00:00:00Z",
        returned_at="2026-03-09T00:00:00Z",
    )
    store.connection.commit()

    report = kit_late_trend_report(store, START, "2026-04-01T00:00:00Z")
    kit = by_code(report["kits"], "kit_code")["KIT-X"]
    assert kit["returns"] == 3 and kit["late"] == 1
    assert kit["whole_returns"] == 1 and kit["partial_returns"] == 2
    assert kit["whole_late"] == 1 and kit["partial_late"] == 0
    assert kit["within_grace"] == 1 and kit["early"] == 1 and kit["on_time"] == 1
    assert kit["late_days"] == 4 and kit["late_seconds"] == 27 * 3600 * 2 + 3600
    assert kit["expected_cents"] == 40000 and kit["charged_cents"] == 10001
    assert kit["variance_cents"] == -29999
    assert kit["direction"] == "insufficient_data"
    assert kit["unrentable_components"] == 1
    assert "unrentable_component" in kit["reasons"]
    assert report["totals"]["distinct_returns"] == 3
    assert report["totals"]["charged_cents"] == 10001
    assert report["months"][0]["returns"] == 0
    assert report["months"][0]["late_rate_percent"] is None


def test_partial_months_and_offset_equivalence(store: Store) -> None:
    seed_world(store)
    report = kit_late_trend_report(store, "2026-01-15T00:00:00Z", "2026-03-15T00:00:00Z")
    assert [m["label"] for m in report["months"]] == ["2026-01", "2026-02", "2026-03"]
    assert [m["complete"] for m in report["months"]] == [False, True, False]
    # February and early-March returns, kit-attributed: A 4 returns
    # 1 late, B 8 returns 4 late; distinct rentals 8, late 4.
    assert report["totals"]["returns"] == 12 and report["totals"]["late"] == 5
    assert report["totals"]["distinct_returns"] == 8
    assert report["totals"]["distinct_late"] == 4
    offset = kit_late_trend_report(store, "2026-01-01T02:00:00+02:00", "2026-07-01T02:00:00+02:00")
    plain = kit_late_trend_report(store, START, END)
    assert offset["totals"] == plain["totals"]


def test_empty_store(store: Store) -> None:
    report = kit_late_trend_report(store, START, END)
    assert report["kits"] == []
    assert report["totals"]["returns"] == 0
    assert report["totals"]["late_rate_percent"] is None
    assert report["totals"]["fastest_worsening_kit"] is None
    assert report["totals"]["highest_rate_kit"] is None


def test_validation(store: Store) -> None:
    assert_trend_validation(kit_late_trend_report, store, START, END)
