"""Asset late trend over calendar months, exact."""

from __future__ import annotations

from conftest import TREND_JUL_END_TEXT as END
from conftest import TREND_START_TEXT as START
from conftest import (
    assert_count_values,
    assert_empty_trend,
    assert_fields,
    assert_partial_offset_totals,
    assert_rows_sum,
    assert_trend_rows_refuse_foreign,
    assert_trend_validation,
    assert_unknown_trend_filters,
    by_code,
    entry_codes,
    hire_returned_at,
    insert_still_out_hire,
    month_field,
    raises_code,
    read_only,
    seed_monthly_late_hires,
    seed_trend_registry,
    trend_world,
)
from kitward.asset_late_trend import (
    asset_late_trend,
    asset_late_trend_report,
    asset_late_trend_rows,
)
from kitward.errors import NotFoundError
from kitward.store import Store


def seed_world(store: Store) -> None:
    ids = seed_trend_registry(
        store,
        ("NORTH", "SOUTH"),
        ("POWER", "TOOL"),
        ("CUST-1",),
        (("GEN-1", "NORTH", "POWER"), ("SAW-1", "SOUTH", "TOOL"), ("IDLE-1", "NORTH", "POWER")),
    )
    _north, _tool, customer, gen, saw = (
        ids["NORTH"],
        ids["TOOL"],
        ids["CUST-1"],
        ids["GEN-1"],
        ids["SAW-1"],
    )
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


world = trend_world(seed_world)


def test_worsening_and_improving_assets_exact(world: Store) -> None:
    with read_only(world):
        report = asset_late_trend_report(world, START, END)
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
    assert_fields(
        gen, reasons=["rate_worsening", "high_late_rate", "fees_waived", "still_out_overdue"]
    )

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
    assert_count_values(
        totals, "direction_counts", strong_worsening=1, strong_improvement=1, no_returns=1
    )
    assert month_field(report["months"], "late_rate_percent") == [50.0] * 6
    assert all(month_field(report["months"], "complete"))


def test_filters_limit_single_and_rows(world: Store) -> None:
    north = asset_late_trend_report(world, START, END, depot_code="NORTH")
    assert entry_codes(north, "assets", "asset_code") == ["GEN-1", "IDLE-1"]
    assert north["totals"]["returns"] == 12 and north["totals"]["late"] == 6
    tool = asset_late_trend_report(world, START, END, category_code="TOOL")
    assert entry_codes(tool, "assets", "asset_code") == ["SAW-1"]
    limited = asset_late_trend_report(world, START, END, limit=1)
    assert entry_codes(limited, "assets", "asset_code") == ["GEN-1"]
    assert limited["totals"]["late"] == 12

    single = asset_late_trend(world, "SAW-1", START, END)
    assert single["rank"] == 2 and single["fleet_late"] == 12
    with raises_code(NotFoundError, "asset_not_found"):
        asset_late_trend(world, "NOPE-1", START, END)

    rows = asset_late_trend_rows(asset_late_trend_report(world, START, END))
    assert len(rows) == 18
    assert_rows_sum(rows, "late", 12)
    assert_rows_sum(rows, "charged_cents", 210000)
    assert rows[0]["asset_code"] == "GEN-1" and rows[0]["label"] == "2026-01"
    assert_trend_rows_refuse_foreign(asset_late_trend_rows, "assets", "asset_code", "X")


def test_shared_late_hire_splits_charged_and_grace_early_counted(store: Store) -> None:
    ids = seed_trend_registry(
        store,
        ("NORTH",),
        ("POWER",),
        ("CUST-1",),
        (("AAA-1", "NORTH", "POWER"), ("BBB-1", "NORTH", "POWER")),
    )
    _depot, _category, customer, first, second = (
        ids["NORTH"],
        ids["POWER"],
        ids["CUST-1"],
        ids["AAA-1"],
        ids["BBB-1"],
    )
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


def test_partial_months_and_offset_equivalence(world: Store) -> None:
    # February and early-March returns: GEN late 0+1, SAW late 2+1, of eight.
    assert_partial_offset_totals(asset_late_trend_report, world, START, END, returns=8, late=4)


def test_empty_store(store: Store) -> None:
    assert_empty_trend(
        asset_late_trend_report,
        store,
        START,
        END,
        "assets",
        returns=0,
        late_rate_percent=None,
        fastest_worsening_asset=None,
        highest_rate_asset=None,
    )


def test_validation(store: Store) -> None:
    assert_trend_validation(asset_late_trend_report, store, START, END)


def test_validation_filters(world: Store) -> None:
    assert_unknown_trend_filters(asset_late_trend_report, world, START, END, "depot", "category")
