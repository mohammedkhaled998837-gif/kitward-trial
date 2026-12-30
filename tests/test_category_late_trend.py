"""Category late trend over calendar months, exact."""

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
    month_field,
    raises_code,
    seed_monthly_late_hires,
)
from kitward.category_late_trend import (
    category_late_trend,
    category_late_trend_report,
    category_late_trend_rows,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

START = "2026-01-01T00:00:00Z"
END = "2026-07-01T00:00:00Z"


def seed_world(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    tool = insert_category(store, "TOOL")
    insert_category(store, "EMPTY")
    customer = insert_customer(store, "CUST-1")
    gen = insert_asset(store, "GEN-1", north, power)
    saw = insert_asset(store, "SAW-1", south, tool)
    insert_asset(store, "IDLE-1", north, power)
    seed_monthly_late_hires(
        store,
        customer,
        [gen],
        [saw],
        first_late=(0, 0, 1, 1, 2, 2),
        second_late=(2, 2, 1, 1, 0, 0),
        first_charged_cents=15000,
        second_charged_cents=20000,
    )
    # One generator hire still out past due at the window end.
    insert_still_out_hire(store, customer, [gen])


def test_worsening_and_improving_categories_exact(store: Store) -> None:
    seed_world(store)
    before = audit_count(store)
    report = category_late_trend_report(store, START, END)
    assert audit_count(store) == before
    assert report["grace_seconds"] == 7200
    entries = by_code(report["categories"], "category_code")
    power, tool, empty = entries["POWER"], entries["TOOL"], entries["EMPTY"]

    assert power["assets"] == 2 and power["rentable_assets"] == 2
    assert month_field(power["months"], "late_rate_percent") == [
        0.0,
        0.0,
        50.0,
        50.0,
        100.0,
        100.0,
    ]
    assert power["returns"] == 12 and power["lines"] == 12 and power["late"] == 6
    assert power["on_time"] == 6 and power["within_grace"] == 0 and power["early"] == 0
    assert power["late_rate_percent"] == 50.0
    assert power["slope_points_per_month"] == 22.86
    assert power["intercept_percent"] == -7.14
    assert power["direction"] == "strong_worsening"
    assert power["first_half_rate_percent"] == 16.67
    assert power["second_half_rate_percent"] == 83.33
    assert power["half_rate_change_points"] == 66.67
    assert power["recent_momentum_points"] == 66.67
    assert power["peak_month"] == "2026-05" and power["peak_rate_percent"] == 100.0
    assert power["trough_month"] == "2026-01" and power["trough_rate_percent"] == 0.0
    assert power["longest_late_streak"] == 4 and power["longest_clean_streak"] == 2
    assert power["late_days"] == 12 and power["average_late_days"] == 2.0
    assert power["max_late_days"] == 2 and power["late_seconds"] == 6 * 50 * 3600
    assert power["expected_cents"] == 120000 and power["charged_cents"] == 90000
    assert power["variance_cents"] == -30000
    assert power["share_of_late_percent"] == 50.0 and power["rank"] == 1
    assert power["still_out_overdue"] == 1 and power["still_out_billable"] == 1
    assert power["still_out_max_days"] == 11
    assert power["reasons"] == [
        "rate_worsening",
        "high_late_rate",
        "fees_waived",
        "still_out_overdue",
    ]

    assert tool["assets"] == 1 and tool["slope_points_per_month"] == -22.86
    assert tool["direction"] == "strong_improvement"
    assert tool["half_rate_change_points"] == -66.67
    assert tool["expected_cents"] == 120000 and tool["charged_cents"] == 120000
    assert tool["variance_cents"] == 0 and tool["still_out_overdue"] == 0
    assert tool["reasons"] == ["rate_improving", "high_late_rate"]

    assert empty["assets"] == 0 and empty["rentable_assets"] == 0
    assert empty["direction"] == "no_returns"
    assert empty["reasons"] == ["no_returns", "empty"]
    assert empty["late_rate_percent"] is None and empty["average_late_days"] is None
    assert empty["months"][0]["late_rate_percent"] is None
    assert empty["rank"] == 3

    totals = report["totals"]
    assert totals["returns"] == 24 and totals["attributed_returns"] == 24
    assert totals["unattributed_returns"] == 0 and totals["lines"] == 24
    assert totals["late"] == 12 and totals["attributed_late"] == 12
    assert totals["late_rate_percent"] == 50.0
    assert totals["late_days"] == 24 and totals["expected_cents"] == 240000
    assert totals["charged_cents"] == 210000 and totals["charged_share_cents"] == 210000
    assert totals["variance_cents"] == -30000
    assert totals["still_out_overdue"] == 1 and totals["still_out_billable"] == 1
    assert totals["fleet_direction"] == "stable"
    assert totals["fleet_slope_points_per_month"] == 0.0
    assert totals["fastest_worsening_category"] == "POWER"
    assert totals["highest_rate_category"] == "POWER"
    assert totals["categories"] == 3 and totals["categories_with_late"] == 2
    assert totals["direction_counts"]["strong_worsening"] == 1
    assert totals["direction_counts"]["strong_improvement"] == 1
    assert totals["direction_counts"]["no_returns"] == 1
    assert month_field(report["months"], "late_rate_percent") == [50.0] * 6
    assert all(month_field(report["months"], "complete"))


def test_depot_filter_limit_single_and_rows(store: Store) -> None:
    seed_world(store)
    north = category_late_trend_report(store, START, END, depot_code="NORTH")
    entries = by_code(north["categories"], "category_code")
    assert entries["POWER"]["returns"] == 12 and entries["POWER"]["late"] == 6
    assert entries["TOOL"]["direction"] == "no_returns"
    assert entries["TOOL"]["reasons"] == ["no_returns"]
    assert north["totals"]["returns"] == 12 and north["totals"]["late"] == 6
    assert north["totals"]["still_out_overdue"] == 1

    limited = category_late_trend_report(store, START, END, limit=1)
    assert month_field(limited["categories"], "category_code") == ["POWER"]
    assert limited["totals"]["late"] == 12

    single = category_late_trend(store, "TOOL", START, END)
    assert single["rank"] == 2 and single["fleet_late"] == 12
    with raises_code(NotFoundError, "category_not_found"):
        category_late_trend(store, "NOPE", START, END)

    rows = category_late_trend_rows(category_late_trend_report(store, START, END))
    assert len(rows) == 18
    assert sum(int(row["late"]) for row in rows) == 12
    assert sum(int(row["charged_cents"]) for row in rows) == 210000
    assert rows[0]["category_code"] == "POWER" and rows[0]["label"] == "2026-01"
    with raises_code(ValidationError, "bad_report"):
        category_late_trend_rows({"categories": [{"category_code": "X"}]})
    with raises_code(ValidationError, "bad_report"):
        category_late_trend_rows({})


def test_cross_category_split_unattributed_grace_and_early(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    tool = insert_category(store, "TOOL")
    customer = insert_customer(store, "CUST-1")
    # AAA is POWER at SOUTH, BBB is TOOL at NORTH: the odd cent of
    # the house split lands on the first line by depot, BBB.
    aaa = insert_asset(store, "AAA-1", south, power)
    bbb = insert_asset(store, "BBB-1", north, tool)
    # Shared hire due 10 Feb, back 11 Feb 03:00: 27 hours over, two billable days.
    hire_returned_at(
        store,
        1,
        customer,
        [aaa, bbb],
        checked_out_at="2026-02-08T00:00:00Z",
        due_at="2026-02-10T00:00:00Z",
        returned_at="2026-02-11T03:00:00Z",
        late_charge_cents=10001,
    )
    # AAA back an hour after due in March: within grace, not late.
    hire_returned_at(
        store,
        2,
        customer,
        [aaa],
        checked_out_at="2026-03-08T00:00:00Z",
        due_at="2026-03-10T00:00:00Z",
        returned_at="2026-03-10T01:00:00Z",
    )
    # BBB back a day early in March.
    hire_returned_at(
        store,
        3,
        customer,
        [bbb],
        checked_out_at="2026-03-08T00:00:00Z",
        due_at="2026-03-10T00:00:00Z",
        returned_at="2026-03-09T00:00:00Z",
    )
    # A line-less returned rental, late, with its own late charge.
    store.connection.execute(
        "INSERT INTO reservations(id, customer_id, starts_at, ends_at, status, created_at) "
        "VALUES (4, ?, '2026-02-08T00:00:00Z', '2026-02-10T00:00:00Z', "
        "'fulfilled', '2026-02-01T00:00:00Z')",
        (customer,),
    )
    store.connection.execute(
        "INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, returned_at, "
        "status, deposit_held_cents, created_at) VALUES (4, 4, "
        "'2026-02-08T00:00:00Z', '2026-02-10T00:00:00Z', '2026-02-12T00:00:00Z', "
        "'returned', 0, '2026-02-08T00:00:00Z')"
    )
    insert_charge(store, 4, "late", 777, "2026-02-12T00:00:00Z")
    store.connection.commit()

    report = category_late_trend_report(store, START, "2026-04-01T00:00:00Z")
    entries = by_code(report["categories"], "category_code")
    power_entry, tool_entry = entries["POWER"], entries["TOOL"]
    assert power_entry["returns"] == 2 and power_entry["lines"] == 2
    assert power_entry["late"] == 1 and power_entry["within_grace"] == 1
    assert power_entry["late_days"] == 2
    assert power_entry["late_seconds"] == 27 * 3600 + 3600
    assert power_entry["expected_cents"] == 20000
    assert power_entry["charged_cents"] == 5000
    assert power_entry["variance_cents"] == -15000
    assert power_entry["direction"] == "insufficient_data"
    assert tool_entry["returns"] == 2 and tool_entry["late"] == 1
    assert tool_entry["early"] == 1 and tool_entry["on_time"] == 1
    assert tool_entry["expected_cents"] == 20000
    assert tool_entry["charged_cents"] == 5001
    assert tool_entry["variance_cents"] == -14999

    totals = report["totals"]
    # The shared hire is one fleet return, one per category.
    assert totals["returns"] == 4 and totals["attributed_returns"] == 4
    assert totals["late"] == 2 and totals["attributed_late"] == 2
    assert totals["unattributed_returns"] == 1 and totals["unattributed_late"] == 1
    assert totals["unattributed_charged_cents"] == 777
    assert totals["charged_cents"] == 10778
    assert totals["charged_share_cents"] == 10001
    assert totals["charged_share_cents"] + totals["unattributed_charged_cents"] == 10778
    assert totals["expected_cents"] == 40000 and totals["late_days"] == 4
    assert report["months"][0]["returns"] == 0
    assert report["months"][0]["late_rate_percent"] is None
    assert report["months"][1]["unattributed_returns"] == 1


def test_partial_months_and_offset_equivalence(store: Store) -> None:
    seed_world(store)
    report = category_late_trend_report(store, "2026-01-15T00:00:00Z", "2026-03-15T00:00:00Z")
    assert month_field(report["months"], "label") == ["2026-01", "2026-02", "2026-03"]
    assert month_field(report["months"], "complete") == [False, True, False]
    # February and early-March returns: POWER late 0+1, TOOL late 2+1, of eight.
    assert report["totals"]["returns"] == 8 and report["totals"]["late"] == 4
    offset = category_late_trend_report(
        store, "2026-01-01T02:00:00+02:00", "2026-07-01T02:00:00+02:00"
    )
    plain = category_late_trend_report(store, START, END)
    assert offset["totals"] == plain["totals"]


def test_empty_store(store: Store) -> None:
    report = category_late_trend_report(store, START, END)
    assert report["categories"] == []
    assert report["totals"]["returns"] == 0
    assert report["totals"]["late_rate_percent"] is None
    assert report["totals"]["fastest_worsening_category"] is None
    assert report["totals"]["highest_rate_category"] is None


def test_validation(store: Store) -> None:
    seed_world(store)
    assert_trend_validation(category_late_trend_report, store, START, END)
    with raises_code(NotFoundError, "depot_not_found"):
        category_late_trend_report(store, START, END, depot_code="NOPE")
