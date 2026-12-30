"""Kit demand trend over calendar months, exact."""

from __future__ import annotations

from datetime import timezone
from typing import Any

import pytest

from conftest import TREND_JUL_END_TEXT as END
from conftest import TREND_START_TEXT as START
from conftest import (
    assert_demand_partial_insufficient,
    assert_empty_trend,
    assert_entry_month_sums,
    assert_month_fields,
    assert_rows_sum,
    assert_trend_limit_bounds,
    assert_trend_rows_refuse_foreign,
    assert_trend_validation_and_offset,
    audit_count,
    direction_counts,
    insert_reservation,
    month_field,
    raises_code,
    seed_demand_reservations,
    seed_trend_registry,
    trend_world,
)
from kitward.errors import NotFoundError
from kitward.kit_demand_trend import (
    kit_demand_trend,
    kit_demand_trend_report,
    kit_demand_trend_rows,
)
from kitward.store import Store

UTC = timezone.utc
DAY = 86400
MONTH_DAYS = (31, 28, 31, 30, 31, 30)


def seed_world(store: Store) -> None:
    """Jan-Jun 2026: KIT-A demand 2..12 days, KIT-B 12..2, KIT-EMPTY none.

    KIT-A is GEN-1 + DRILL-1 but only GEN-1 is ever hired, so every
    touching reservation is partial. KIT-B is SAW-1 + DRILL-1 and
    only SAW-1 is hired, so its reservations are partial too.
    which the overlap test exercises separately.
    """
    ids = seed_trend_registry(
        store,
        ("NORTH", "SOUTH"),
        ("POWER",),
        ("CUST-1",),
        (("GEN-1", "NORTH", "POWER"), ("SAW-1", "SOUTH", "POWER"), ("DRILL-1", "SOUTH", "POWER")),
        (("KIT-A", ("GEN-1", "DRILL-1")), ("KIT-B", ("SAW-1", "DRILL-1")), ("KIT-EMPTY", ())),
    )
    customer, gen, saw, _drill = ids["CUST-1"], ids["GEN-1"], ids["SAW-1"], ids["DRILL-1"]
    seed_demand_reservations(store, customer, gen, customer, saw)


world = trend_world(seed_world)


def by_code(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {str(row["kit_code"]): row for row in rows}


def test_trend_exact(world: Store) -> None:
    before = audit_count(world)
    report = kit_demand_trend_report(world, START, END)
    assert audit_count(world) == before  # read-only proof
    assert report["totals"] == {
        "demand_seconds": 84 * DAY,
        "demand_component_days": 84.0,
        "distinct_component_demand_seconds": 84 * DAY,
        "distinct_component_assets": 3,
        "months_touched": 6,
        "complete_months": 6,
        "kits": 3,
        "kits_with_demand": 2,
        "empty_kits": 1,
        "fleet_direction": "stable",
        "fleet_slope_rate_per_month": -0.0016,
        "fleet_slope_percent_of_mean": -0.34,
        "direction_counts": direction_counts(
            strong_growth=1,
            growing=0,
            stable=0,
            declining=0,
            strong_decline=1,
            insufficient_data=0,
            no_demand=1,
        ),
        "fastest_growing_kit": "KIT-A",
        "steepest_declining_kit": "KIT-B",
    }
    months = report["months"]
    assert_month_fields(
        months, label=["2026-01", "2026-02", "2026-03", "2026-04", "2026-05", "2026-06"]
    )
    assert [month["exposure_seconds"] for month in months] == [d * DAY for d in MONTH_DAYS]
    assert all(month["complete"] for month in months)
    assert [month["demand_seconds"] for month in months] == [14 * DAY] * 6
    assert [month["distinct_component_demand_seconds"] for month in months] == [14 * DAY] * 6
    assert [month["reservations"] for month in months] == [2] * 6
    assert [month["active_kits"] for month in months] == [2] * 6
    assert months[0]["name"] == "January"
    assert months[0]["rate"] == 0.4516  # 14/31
    assert months[1]["rate"] == 0.5  # 14/28

    entries = by_code(report["kits"])
    # Equal totals rank by code.
    assert [entry["kit_code"] for entry in report["kits"]] == ["KIT-A", "KIT-B", "KIT-EMPTY"]
    kit_a = entries["KIT-A"]
    assert kit_a["rank"] == 1
    assert kit_a["kit_name"] == "Kit KIT-A"
    assert kit_a["component_count"] == 2
    assert kit_a["empty"] is False
    assert kit_a["has_unrentable_component"] is False
    assert kit_a["demand_seconds"] == 42 * DAY
    assert kit_a["demand_component_days"] == 42.0
    assert kit_a["share_percent"] == 50.0
    assert kit_a["reservations"] == 6
    assert kit_a["whole_kit_reservations"] == 0
    assert kit_a["partial_reservations"] == 6
    assert kit_a["mean_rate"] == 0.232  # 42/181
    assert kit_a["slope_rate_per_month"] == 0.0654
    assert kit_a["intercept_rate"] == 0.0681
    assert kit_a["slope_percent_of_mean"] == 28.19
    assert kit_a["direction"] == "strong_growth"
    assert kit_a["active_months"] == 6
    assert kit_a["longest_active_streak"] == 6
    assert kit_a["longest_silent_streak"] == 0
    assert kit_a["first_half_rate"] == 0.1333  # 12/90
    assert kit_a["second_half_rate"] == 0.3297  # 30/91
    assert kit_a["half_rate_change_percent"] == 147.25
    assert kit_a["first_half_share_percent"] == 28.57  # 12/42
    assert kit_a["second_half_share_percent"] == 71.43  # 30/42
    assert kit_a["share_shift_points"] == 42.86
    assert kit_a["recent_momentum_percent"] == 147.25
    assert kit_a["volatility_rate"] == 0.1119
    assert kit_a["coefficient_of_variation_percent"] == 48.29
    assert kit_a["peak_month"] == "2026-06"
    assert kit_a["peak_rate"] == 0.4  # 12/30
    assert kit_a["trough_month"] == "2026-01"
    assert kit_a["trough_rate"] == 0.0645  # 2/31
    assert kit_a["reasons"] == ["demand_growing", "share_gaining", "recent_surge", "never_whole"]
    assert [month["demand_seconds"] for month in kit_a["months"]] == [
        d * DAY for d in (2, 4, 6, 8, 10, 12)
    ]
    assert kit_a["months"][0]["share_percent"] == 14.29  # 2/14
    assert kit_a["months"][5]["share_percent"] == 85.71  # 12/14
    assert [month["reservations"] for month in kit_a["months"]] == [1] * 6
    assert [month["whole_kit_reservations"] for month in kit_a["months"]] == [0] * 6
    assert [month["partial_reservations"] for month in kit_a["months"]] == [1] * 6
    assert [month["reservation_lines"] for month in kit_a["months"]] == [1] * 6
    assert [month["active_components"] for month in kit_a["months"]] == [1] * 6

    kit_b = entries["KIT-B"]
    assert kit_b["rank"] == 2
    assert kit_b["component_count"] == 2
    assert kit_b["demand_seconds"] == 42 * DAY
    assert kit_b["whole_kit_reservations"] == 0  # DRILL-1 never hired
    assert kit_b["partial_reservations"] == 6
    assert kit_b["slope_rate_per_month"] == -0.067
    assert kit_b["intercept_rate"] == 0.4005
    assert kit_b["slope_percent_of_mean"] == -28.87
    assert kit_b["direction"] == "strong_decline"
    assert kit_b["first_half_rate"] == 0.3333  # 30/90
    assert kit_b["second_half_rate"] == 0.1319  # 12/91
    assert kit_b["half_rate_change_percent"] == -60.44
    assert kit_b["share_shift_points"] == -42.86
    assert kit_b["recent_momentum_percent"] == -60.44
    assert kit_b["volatility_rate"] == 0.115
    assert kit_b["coefficient_of_variation_percent"] == 49.36
    assert kit_b["peak_month"] == "2026-01"
    assert kit_b["peak_rate"] == 0.3871  # 12/31
    assert kit_b["trough_month"] == "2026-06"
    assert kit_b["trough_rate"] == 0.0667  # 2/30
    assert kit_b["reasons"] == ["demand_declining", "share_losing", "recent_drop", "never_whole"]

    empty = entries["KIT-EMPTY"]
    assert empty["rank"] == 3
    assert empty["component_count"] == 0
    assert empty["empty"] is True
    assert empty["demand_seconds"] == 0
    assert empty["share_percent"] == 0.0
    assert empty["direction"] == "no_demand"
    assert empty["slope_rate_per_month"] == 0.0
    assert empty["slope_percent_of_mean"] is None
    assert empty["half_rate_change_percent"] is None
    assert empty["recent_momentum_percent"] is None
    assert empty["coefficient_of_variation_percent"] is None
    assert empty["peak_month"] is None
    assert empty["reservations"] == 0
    assert empty["reasons"] == ["empty"]
    # Kit months reconcile to the fleet month and the total.
    assert_entry_month_sums(entries, "demand_seconds", 14 * DAY)
    assert sum(entry["demand_seconds"] for entry in entries.values()) == 84 * DAY


def test_shared_component_counts_in_both_kits_once_distinct(store: Store) -> None:
    ids = seed_trend_registry(
        store,
        ("NORTH",),
        ("POWER",),
        ("CUST-1",),
        (
            ("GEN-1", "NORTH", "POWER"),
            ("SAW-1", "NORTH", "POWER"),
            ("DRILL-1", "NORTH", "POWER", "retired"),
        ),
        (("KIT-A", ("GEN-1", "DRILL-1")), ("KIT-B", ("SAW-1", "DRILL-1"))),
    )
    _depot, _category, customer, gen, drill = (
        ids["NORTH"],
        ids["POWER"],
        ids["CUST-1"],
        ids["GEN-1"],
        ids["DRILL-1"],
    )
    # One whole-kit hire for KIT-A in January; the shared drill also
    # gives KIT-B partial demand, but distinct demand counts it once.
    insert_reservation(
        store,
        customer,
        [(gen, 10000), (drill, 4000)],
        starts_at="2026-01-01T00:00:00Z",
        ends_at="2026-01-11T00:00:00Z",
        quoted_cents=140000,
    )
    report = kit_demand_trend_report(store, START, "2026-04-01T00:00:00Z")
    assert report["totals"]["demand_seconds"] == 30 * DAY  # 20 attributed to A, 10 to B
    assert report["totals"]["distinct_component_demand_seconds"] == 20 * DAY
    entries = by_code(report["kits"])
    kit_a = entries["KIT-A"]
    assert kit_a["demand_seconds"] == 20 * DAY
    assert kit_a["share_percent"] == 66.67
    assert kit_a["whole_kit_reservations"] == 1
    assert kit_a["partial_reservations"] == 0
    assert kit_a["has_unrentable_component"] is True
    assert kit_a["months"][0]["active_components"] == 2
    assert kit_a["months"][0]["reservation_lines"] == 2
    assert "unrentable_component" in kit_a["reasons"]
    kit_b = entries["KIT-B"]
    assert kit_b["demand_seconds"] == 10 * DAY
    assert kit_b["share_percent"] == 33.33
    assert kit_b["whole_kit_reservations"] == 0
    assert kit_b["partial_reservations"] == 1
    assert report["months"][0]["demand_seconds"] == 30 * DAY
    assert report["months"][0]["distinct_component_demand_seconds"] == 20 * DAY
    assert report["months"][0]["reservations"] == 1
    assert report["months"][0]["active_kits"] == 2


def test_kit_filter_limit_and_single(world: Store) -> None:
    filtered = kit_demand_trend_report(world, START, END, kit_code="KIT-B")
    assert [entry["kit_code"] for entry in filtered["kits"]] == ["KIT-B"]
    assert filtered["kits"][0]["rank"] == 2  # fleet rank kept
    assert filtered["totals"]["demand_seconds"] == 84 * DAY
    assert filtered["totals"]["kits"] == 3
    with raises_code(NotFoundError, "kit_not_found"):
        kit_demand_trend_report(world, START, END, kit_code="NOPE")

    limited = kit_demand_trend_report(world, START, END, limit=1)
    assert [entry["kit_code"] for entry in limited["kits"]] == ["KIT-A"]
    assert limited["totals"]["demand_seconds"] == 84 * DAY
    assert limited["totals"]["kits"] == 3

    single = kit_demand_trend(world, "KIT-A", START, END)
    assert single["rank"] == 1
    assert single["direction"] == "strong_growth"
    assert single["fleet_demand_seconds"] == 84 * DAY
    assert single["distinct_component_demand_seconds"] == 84 * DAY
    quiet = kit_demand_trend(world, "KIT-EMPTY", START, END)
    assert quiet["direction"] == "no_demand"
    assert quiet["reasons"] == ["empty"]
    with raises_code(NotFoundError, "kit_not_found"):
        kit_demand_trend(world, "NOPE", START, END)

    rows = kit_demand_trend_rows(kit_demand_trend_report(world, START, END))
    assert len(rows) == 18  # three kits by six months
    assert rows[0] == {
        "kit_code": "KIT-A",
        "rank": 1,
        "direction": "strong_growth",
        "label": "2026-01",
        "demand_seconds": 2 * DAY,
        "demand_component_days": 2.0,
        "rate": 0.0645,
        "share_percent": 14.29,
        "reservations": 1,
        "whole_kit_reservations": 0,
        "partial_reservations": 1,
        "reservation_lines": 1,
        "active_components": 1,
    }
    assert_rows_sum(rows, "demand_seconds", 84 * DAY)
    assert_trend_rows_refuse_foreign(kit_demand_trend_rows, "kits", "kit_code", "X")


def test_partial_months_and_insufficient_data(store: Store) -> None:
    ids = seed_trend_registry(
        store,
        ("NORTH",),
        ("POWER",),
        ("CUST-1",),
        (("GEN-1", "NORTH", "POWER")),
        (("KIT-A", ("GEN-1",)),),
    )
    customer, gen = ids["CUST-1"], ids["GEN-1"]
    entry = assert_demand_partial_insufficient(
        kit_demand_trend_report, store, customer, gen, "kits"
    )
    assert month_field(entry["months"], "whole_kit_reservations") == [1, 1]
    assert entry["reservations"] == 1  # one hire touching both months


def test_empty_store(store: Store) -> None:
    report = assert_empty_trend(
        kit_demand_trend_report,
        store,
        START,
        "2026-04-01T00:00:00Z",
        "kits",
        demand_seconds=0,
        distinct_component_demand_seconds=0,
        months_touched=3,
        fleet_direction="no_demand",
        fastest_growing_kit=None,
        steepest_declining_kit=None,
    )
    assert kit_demand_trend_rows(report) == []


def test_validation(world: Store) -> None:
    assert_trend_validation_and_offset(kit_demand_trend_report, world, START, END)


@pytest.mark.parametrize("limit", [1, 2, 3])
def test_limit_bounds(world: Store, limit: int) -> None:
    assert_trend_limit_bounds(
        kit_demand_trend_report, world, START, END, "kits", limit, limit, demand_seconds=84 * DAY
    )
