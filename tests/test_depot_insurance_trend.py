"""Depot insurance trend: exact premium cohorts, cover, reconciliation."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from conftest import (
    assert_broken_tz_refused,
    assert_fields,
    assert_insurance_fleet_totals,
    assert_kit_trend_partial_offset,
    assert_kit_trend_rows,
    assert_trend_validation,
    audit_count,
    by_code,
    empty_trend_report,
    month_field,
    raises_code,
    seed_insurance_trend_world,
)
from kitward.depot_insurance_trend import (
    depot_insurance_trend,
    depot_insurance_trend_report,
    depot_insurance_trend_rows,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
END = datetime(2026, 5, 1, tzinfo=timezone.utc)
DAY = 86400


@pytest.fixture()
def world(store: Store) -> Store:
    return seed_insurance_trend_world(store, east=True)


def test_exact_months_trend_and_ranking(world: Store) -> None:
    before = audit_count(world)
    report = depot_insurance_trend_report(world, START, END)
    assert audit_count(world) == before  # read-only
    assert month_field(report["depots"], "depot_code") == ["NORTH", "SOUTH", "EAST"]
    depots = by_code(report["depots"], "depot_code")

    north = depots["NORTH"]
    assert_fields(north, rank=1, registered_asset_count=3, scoped_asset_count=3)
    assert_fields(north, covered_asset_count=3, covered_at_window_end_count=2)  # GEN-1, GEN-2
    assert month_field(north["months"], "premium_cents") == [10000, 27000, 37000, 40000]
    assert month_field(north["months"], "policy_count") == [1, 2, 2, 1]
    assert month_field(north["months"], "covered_seconds") == [
        62 * DAY,
        70 * DAY,
        48 * DAY,
        60 * DAY,
    ]
    # Gap is three assets' time less cover, month by month.
    assert month_field(north["months"], "gap_seconds") == [
        31 * DAY,
        14 * DAY,
        45 * DAY,
        30 * DAY,
    ]
    assert month_field(north["months"], "covered_asset_count") == [2, 3, 2, 2]
    assert month_field(north["months"], "expiring_count") == [1, 3, 1, 1]
    assert month_field(north["months"], "cumulative_premium_cents") == [
        10000,
        37000,
        74000,
        114000,
    ]
    assert_fields(north, premium_cents=114000, excess_cents=30000, covered_days=240.0)
    assert_fields(north, gap_days=120.0, coverage_percent=66.67)
    assert_fields(north, share_of_scope_premium_percent=53.27, direction="growing")
    assert_fields(north, slope_cents_per_month=10000.0, momentum_cents=40000)
    assert north["reasons"] == [
        "premium_growing",
        "coverage_gap_present",
        "expiring_policies_present",
    ]

    south = depots["SOUTH"]
    assert south["rank"] == 2
    assert month_field(south["months"], "premium_cents") == [40000, 30000, 20000, 10000]
    assert_fields(south, premium_cents=100000, covered_days=120.0, gap_days=120.0)  # EMPTY-1 bare
    assert_fields(south, coverage_percent=50.0, direction="declining")
    assert south["slope_cents_per_month"] == -10000.0
    assert south["reasons"] == [
        "premium_declining",
        "coverage_gap_present",
        "expiring_policies_present",
    ]

    east = depots["EAST"]
    assert east["active"] is False
    assert_fields(east, registered_asset_count=0, premium_cents=0, gap_seconds=0)
    assert east["coverage_percent"] is None
    assert east["average_premium_cents"] is None
    assert east["direction"] == "insufficient_data"
    assert east["reasons"] == ["empty_depot"]


def test_fleet_totals_reconciliation_and_unreadable(world: Store) -> None:
    report = assert_insurance_fleet_totals(world, depot_insurance_trend_report, START, END)
    assert month_field(report["fleet_months"], "active_depot_count") == [2, 2, 2, 2]
    assert report["totals"]["direction_counts"] == {
        "growing": 1,
        "stable": 0,
        "declining": 1,
        "insufficient_data": 1,
    }


def test_filters_limit_single_and_rows(world: Store) -> None:
    south = depot_insurance_trend_report(world, START, END, depot_code="SOUTH")
    assert month_field(south["depots"], "depot_code") == ["SOUTH"]
    assert south["depots"][0]["rank"] == 2  # fleet rank kept
    assert south["totals"]["premium_cents"] == 214000  # fleet totals kept

    tool = depot_insurance_trend_report(world, START, END, category_code="TOOL")
    depots = by_code(tool["depots"], "depot_code")
    assert depots["SOUTH"]["premium_cents"] == 100000
    # NORTH still listed, zero-filled.
    assert_fields(depots["NORTH"], premium_cents=0, scoped_asset_count=0, gap_seconds=0)
    assert_fields(tool["totals"], premium_cents=100000, out_of_scope_premium_cents=114000)
    assert_fields(tool["totals"], window_premium_cents=214000, covered_seconds=120 * DAY)
    assert tool["totals"]["out_of_scope_covered_seconds"] == 240 * DAY

    limited = depot_insurance_trend_report(world, START, END, limit=1)
    assert month_field(limited["depots"], "depot_code") == ["NORTH"]
    assert limited["truncated"] is True
    assert limited["totals"]["premium_cents"] == 214000

    single = depot_insurance_trend(world, "SOUTH", START, END)
    assert_fields(single["depot"], rank=2, premium_cents=100000)
    assert single["totals"]["window_premium_cents"] == 214000
    with raises_code(NotFoundError, "depot_not_found"):
        depot_insurance_trend(world, "NOPE", START, END)
    with raises_code(ValidationError, "blank"):
        depot_insurance_trend(world, "  ", START, END)

    report = depot_insurance_trend_report(world, START, END)
    assert_kit_trend_rows(
        depot_insurance_trend_rows,
        report,
        "premium_cents",
        214000,
        "NORTH",
        key="depot_code",
        count=12,
        collection="depots",
    )
    rows = depot_insurance_trend_rows(report)
    assert sum(int(row["covered_seconds"]) for row in rows) == 360 * DAY


def test_current_register_partial_offset_empty_and_validation(world: Store, tmp_path: Path) -> None:
    # Re-homing SAW-1 moves its whole history to NORTH.
    with world.transaction() as conn:
        conn.execute(
            "UPDATE assets SET depot_id = (SELECT id FROM depots WHERE code = 'NORTH') "
            "WHERE code = 'SAW-1'"
        )
    moved = by_code(depot_insurance_trend_report(world, START, END)["depots"], "depot_code")
    assert moved["NORTH"]["premium_cents"] == 214000
    assert moved["SOUTH"]["premium_cents"] == 0
    assert moved["SOUTH"]["reasons"] == ["no_cover", "coverage_gap_present"]

    partial = assert_kit_trend_partial_offset(
        depot_insurance_trend_report, world, END, "premium_cents", 214000
    )
    north = by_code(partial["depots"], "depot_code")["NORTH"]
    assert month_field(north["months"], "premium_cents") == [0, 57000]  # SAW-1 moved in

    empty = empty_trend_report(tmp_path, depot_insurance_trend_report, START, END)
    assert empty["depots"] == []
    assert_fields(empty["totals"], premium_cents=0, unreadable_records=0)

    assert_trend_validation(
        depot_insurance_trend_report, world, "2026-01-01T00:00:00Z", "2026-05-01T00:00:00Z"
    )
    with raises_code(NotFoundError, "depot_not_found"):
        depot_insurance_trend_report(world, START, END, depot_code="NOPE")
    with raises_code(NotFoundError, "category_not_found"):
        depot_insurance_trend_report(world, START, END, category_code="NOPE")
    assert_broken_tz_refused(depot_insurance_trend_report, world, END)
