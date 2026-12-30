"""Asset late trend over calendar months, exact."""

from __future__ import annotations

from conftest import (
    assert_trend_validation,
    audit_count,
    by_code,
    hire_returned_at,
    insert_asset,
    insert_category,
    insert_customer,
    insert_depot,
    insert_still_out_hire,
    month_field,
    raises_code,
    seed_monthly_late_hires,
)
from kitward.asset_late_trend import (
    asset_late_trend,
    asset_late_trend_report,
    asset_late_trend_rows,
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
    insert_still_out_hire(store, customer, [gen])


def test_worsening_and_improving_assets_exact(store: Store) -> None:
    seed_world(store)
    before = audit_count(store)
    report = asset_late_trend_report(store, START, END)
    assert audit_count(store) == before
    assert report["grace_seconds"] == 7200
    entries = by_code(report["assets"], "asset_code")
    gen, saw, idle = entries["GEN-1"], entries["SAW-1"], entries["IDLE-1"]

    assert month_field(gen["months"], "late_rate_percent") == [0.0, 0.0, 50.0, 50.0, 100.0, 100.0]
    assert gen["returns"] == 12 and gen["late"] == 6 and gen["on_time"] == 6
    assert gen["within_grace"] == 0 and gen["early"] == 0
    assert gen["late_rate_percent"] == 50.0
    assert gen["slope_points_per_month"] == 22.86
    assert gen["intercept_percent"] == -7.14
    assert gen["direction"] == "strong_worsening"
    assert gen["first_half_rate_percent"] == 16.67
    assert gen["second_half_rate_percent"] == 83.33
    assert gen["half_rate_change_points"] == 66.67
    assert gen["recent_momentum_points"] == 66.67
    assert gen["peak_month"] == "2026-05" and gen["peak_rate_percent"] == 100.0
    assert gen["trough_month"] == "2026-01" and gen["trough_rate_percent"] == 0.0
    assert gen["longest_late_streak"] == 4 and gen["longest_clean_streak"] == 2
    assert gen["late_days"] == 12 and gen["average_late_days"] == 2.0
    assert gen["max_late_days"] == 2 and gen["late_seconds"] == 6 * 50 * 3600
    assert gen["expected_cents"] == 120000 and gen["charged_cents"] == 90000
    assert gen["variance_cents"] == -30000
    assert gen["share_of_late_percent"] == 50.0 and gen["rank"] == 1
    assert gen["still_out_overdue"] == 1 and gen["still_out_billable"] == 1
    assert gen["still_out_max_days"] == 11
    assert gen["reasons"] == [
        "rate_worsening",
        "high_late_rate",
        "fees_waived",
        "still_out_overdue",
    ]

    assert saw["slope_points_per_month"] == -22.86
    assert saw["direction"] == "strong_improvement"
    assert saw["half_rate_change_points"] == -66.67
    assert saw["expected_cents"] == 120000 and saw["charged_cents"] == 120000
    assert saw["variance_cents"] == 0 and saw["still_out_overdue"] == 0
    assert saw["reasons"] == ["rate_improving", "high_late_rate"]

    assert idle["direction"] == "no_returns" and idle["reasons"] == ["no_returns"]
    assert idle["late_rate_percent"] is None and idle["average_late_days"] is None
    assert idle["months"][0]["late_rate_percent"] is None

    totals = report["totals"]
    assert totals["returns"] == 24 and totals["late"] == 12
    assert totals["late_rate_percent"] == 50.0
    assert totals["late_days"] == 24 and totals["expected_cents"] == 240000
    assert totals["charged_cents"] == 210000 and totals["variance_cents"] == -30000
    assert totals["still_out_overdue"] == 1 and totals["still_out_billable"] == 1
    assert totals["fleet_direction"] == "stable"
    assert totals["fleet_slope_points_per_month"] == 0.0
    assert totals["fastest_worsening_asset"] == "GEN-1"
    assert totals["highest_rate_asset"] == "GEN-1"
    assert totals["direction_counts"]["strong_worsening"] == 1
    assert totals["direction_counts"]["strong_improvement"] == 1
    assert totals["direction_counts"]["no_returns"] == 1
    assert month_field(report["months"], "late_rate_percent") == [50.0] * 6
    assert all(month_field(report["months"], "complete"))


def test_filters_limit_single_and_rows(store: Store) -> None:
    seed_world(store)
    north = asset_late_trend_report(store, START, END, depot_code="NORTH")
    assert [e["asset_code"] for e in north["assets"]] == ["GEN-1", "IDLE-1"]
    assert north["totals"]["returns"] == 12 and north["totals"]["late"] == 6
    tool = asset_late_trend_report(store, START, END, category_code="TOOL")
    assert [e["asset_code"] for e in tool["assets"]] == ["SAW-1"]
    limited = asset_late_trend_report(store, START, END, limit=1)
    assert [e["asset_code"] for e in limited["assets"]] == ["GEN-1"]
    assert limited["totals"]["late"] == 12

    single = asset_late_trend(store, "SAW-1", START, END)
    assert single["rank"] == 2 and single["fleet_late"] == 12
    with raises_code(NotFoundError, "asset_not_found"):
        asset_late_trend(store, "NOPE-1", START, END)

    rows = asset_late_trend_rows(asset_late_trend_report(store, START, END))
    assert len(rows) == 18
    assert sum(int(row["late"]) for row in rows) == 12
    assert sum(int(row["charged_cents"]) for row in rows) == 210000
    assert rows[0]["asset_code"] == "GEN-1" and rows[0]["label"] == "2026-01"
    with raises_code(ValidationError, "bad_report"):
        asset_late_trend_rows({"assets": [{"asset_code": "X"}]})
    with raises_code(ValidationError, "bad_report"):
        asset_late_trend_rows({})


def test_shared_late_hire_splits_charged_and_grace_early_counted(store: Store) -> None:
    depot = insert_depot(store, "NORTH")
    category = insert_category(store, "POWER")
    customer = insert_customer(store, "CUST-1")
    first = insert_asset(store, "AAA-1", depot, category)
    second = insert_asset(store, "BBB-1", depot, category)
    # Shared hire due 10 Feb, back 11 Feb 03:00: 27 hours over, two billable days.
    hire_returned_at(
        store,
        1,
        customer,
        [second, first],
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

    report = asset_late_trend_report(store, START, "2026-04-01T00:00:00Z")
    entries = by_code(report["assets"], "asset_code")
    aaa, bbb = entries["AAA-1"], entries["BBB-1"]
    assert aaa["returns"] == 2 and aaa["late"] == 1 and aaa["within_grace"] == 1
    assert aaa["late_days"] == 2 and aaa["late_seconds"] == 27 * 3600 + 3600
    assert aaa["expected_cents"] == 20000 and aaa["charged_cents"] == 5001
    assert aaa["variance_cents"] == -14999
    assert aaa["direction"] == "insufficient_data"
    assert bbb["returns"] == 2 and bbb["late"] == 1
    assert bbb["early"] == 1 and bbb["on_time"] == 1
    assert bbb["charged_cents"] == 5000 and bbb["variance_cents"] == -15000
    assert report["totals"]["returns"] == 4 and report["totals"]["late"] == 2
    assert report["totals"]["charged_cents"] == 10001
    assert report["months"][0]["returns"] == 0
    assert report["months"][0]["late_rate_percent"] is None


def test_partial_months_and_offset_equivalence(store: Store) -> None:
    seed_world(store)
    report = asset_late_trend_report(store, "2026-01-15T00:00:00Z", "2026-03-15T00:00:00Z")
    assert month_field(report["months"], "label") == ["2026-01", "2026-02", "2026-03"]
    assert month_field(report["months"], "complete") == [False, True, False]
    # February and early-March returns: GEN late 0+1, SAW late 2+1, of eight.
    assert report["totals"]["returns"] == 8 and report["totals"]["late"] == 4
    offset = asset_late_trend_report(
        store, "2026-01-01T02:00:00+02:00", "2026-07-01T02:00:00+02:00"
    )
    plain = asset_late_trend_report(store, START, END)
    assert offset["totals"] == plain["totals"]


def test_empty_store(store: Store) -> None:
    report = asset_late_trend_report(store, START, END)
    assert report["assets"] == []
    assert report["totals"]["returns"] == 0
    assert report["totals"]["late_rate_percent"] is None
    assert report["totals"]["fastest_worsening_asset"] is None
    assert report["totals"]["highest_rate_asset"] is None


def test_validation(store: Store) -> None:
    assert_trend_validation(asset_late_trend_report, store, START, END)


def test_validation_filters(store: Store) -> None:
    seed_world(store)
    with raises_code(NotFoundError, "depot_not_found"):
        asset_late_trend_report(store, START, END, depot_code="NOPE")
    with raises_code(NotFoundError, "category_not_found"):
        asset_late_trend_report(store, START, END, category_code="NOPE")
