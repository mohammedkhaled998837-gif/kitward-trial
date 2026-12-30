"""Asset insurance trend: exact premium cohorts, cover, reconciliation."""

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
from kitward.asset_insurance_trend import (
    asset_insurance_trend,
    asset_insurance_trend_report,
    asset_insurance_trend_rows,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
END = datetime(2026, 5, 1, tzinfo=timezone.utc)
DAY = 86400


@pytest.fixture()
def world(store: Store) -> Store:
    return seed_insurance_trend_world(store)


def test_exact_months_trend_and_ranking(world: Store) -> None:
    before = audit_count(world)
    report = asset_insurance_trend_report(world, START, END)
    assert audit_count(world) == before  # read-only
    assert month_field(report["assets"], "asset_code") == [
        "GEN-1",
        "SAW-1",
        "GEN-2",
        "OLD-1",
        "EMPTY-1",
    ]
    assets = by_code(report["assets"], "asset_code")

    gen = assets["GEN-1"]
    assert gen["rank"] == 1  # tied premium and count with SAW-1; code wins
    assert month_field(gen["months"], "premium_cents") == [10000, 20000, 30000, 40000]
    assert month_field(gen["months"], "covered_seconds") == [
        31 * DAY,
        28 * DAY,
        31 * DAY,
        30 * DAY,
    ]
    assert month_field(gen["months"], "gap_seconds") == [0, 0, 0, 0]
    assert month_field(gen["months"], "expiring_count") == [1, 1, 1, 1]
    assert month_field(gen["months"], "cumulative_premium_cents") == [
        10000,
        30000,
        60000,
        100000,
    ]
    assert gen["months"][3]["trailing_3m_average_premium_cents"] == 30000.0
    assert_fields(gen, policy_count=4, premium_cents=100000, excess_cents=20000)
    assert_fields(gen, insurer_count=4, covered_days=120.0, gap_days=0.0)  # 1 insurer, 4 months
    assert_fields(gen, coverage_percent=100.0, average_premium_cents=25000.0)
    assert gen["covered_at_window_end"] is True  # cover reaches 1 May
    assert_fields(gen, share_of_scope_premium_percent=46.73, direction="growing")
    assert_fields(gen, slope_cents_per_month=10000.0, momentum_cents=40000, peak_month="2026-04")
    assert gen["reasons"] == ["premium_growing", "expiring_policies_present"]

    saw = assets["SAW-1"]
    assert saw["rank"] == 2
    assert month_field(saw["months"], "premium_cents") == [40000, 30000, 20000, 10000]
    assert_fields(saw, direction="declining", slope_cents_per_month=-10000.0)
    assert saw["coverage_percent"] == 100.0
    assert saw["reasons"] == ["premium_declining", "expiring_policies_present"]

    gen2 = assets["GEN-2"]
    # The December premium is outside; its cover is not.
    assert month_field(gen2["months"], "premium_cents") == [0, 0, 7000, 0]
    assert month_field(gen2["months"], "covered_seconds") == [
        31 * DAY,
        14 * DAY,
        17 * DAY,
        30 * DAY,
    ]
    assert month_field(gen2["months"], "expiring_count") == [0, 1, 0, 0]
    assert_fields(gen2, policy_count=1, covered_days=92.0, gap_days=28.0, coverage_percent=76.67)
    assert gen2["covered_at_window_end"] is True
    assert gen2["reasons"] == [
        "single_active_month",
        "coverage_gap_present",
        "expiring_policies_present",
    ]

    old = assets["OLD-1"]
    assert_fields(old, premium_cents=7000, covered_days=28.0)
    assert old["covered_at_window_end"] is False
    assert old["reasons"] == [
        "single_active_month",
        "expiring_policies_present",
        "cover_after_retirement",
    ]
    empty = assets["EMPTY-1"]
    assert_fields(empty, policy_count=0, coverage_percent=0.0, direction="insufficient_data")
    assert empty["average_premium_cents"] is None
    assert empty["reasons"] == ["no_cover", "coverage_gap_present"]


def test_fleet_totals_reconciliation_and_unreadable(world: Store) -> None:
    report = assert_insurance_fleet_totals(world, asset_insurance_trend_report, START, END)
    assert month_field(report["fleet_months"], "active_asset_count") == [2, 3, 3, 2]
    totals = report["totals"]
    assert totals["window_covered_seconds"] == 360 * DAY
    assert totals["direction_counts"] == {
        "growing": 1,
        "stable": 0,
        "declining": 1,
        "insufficient_data": 3,
    }


def test_filters_limit_single_and_rows(world: Store) -> None:
    north = asset_insurance_trend_report(world, START, END, depot_code="NORTH")
    assert month_field(north["assets"], "asset_code") == ["GEN-1", "GEN-2", "OLD-1"]
    assert_fields(north["totals"], premium_cents=114000, out_of_scope_premium_cents=100000)
    assert_fields(north["totals"], window_premium_cents=214000, covered_seconds=240 * DAY)
    assert north["totals"]["out_of_scope_covered_seconds"] == 120 * DAY

    tool = asset_insurance_trend_report(world, START, END, category_code="TOOL")
    assert month_field(tool["assets"], "asset_code") == ["SAW-1", "EMPTY-1"]
    assert tool["totals"]["premium_cents"] == 100000

    limited = asset_insurance_trend_report(world, START, END, limit=2)
    assert month_field(limited["assets"], "asset_code") == ["GEN-1", "SAW-1"]
    assert limited["truncated"] is True
    assert limited["totals"]["premium_cents"] == 214000

    single = asset_insurance_trend(world, "SAW-1", START, END)
    assert_fields(single["asset"], rank=2, premium_cents=100000)
    assert single["totals"]["window_premium_cents"] == 214000
    with raises_code(NotFoundError, "asset_not_found"):
        asset_insurance_trend(world, "NOPE-1", START, END)
    with raises_code(ValidationError, "blank"):
        asset_insurance_trend(world, "  ", START, END)

    report = asset_insurance_trend_report(world, START, END)
    assert_kit_trend_rows(
        asset_insurance_trend_rows,
        report,
        "premium_cents",
        214000,
        "GEN-1",
        key="asset_code",
        count=20,
        collection="assets",
    )
    rows = asset_insurance_trend_rows(report)
    assert sum(int(row["covered_seconds"]) for row in rows) == 360 * DAY


def test_partial_offset_empty_and_validation(world: Store, tmp_path: Path) -> None:
    partial = assert_kit_trend_partial_offset(
        asset_insurance_trend_report, world, END, "premium_cents", 214000
    )
    gen = by_code(partial["assets"], "asset_code")["GEN-1"]
    assert month_field(gen["months"], "premium_cents") == [0, 20000]
    assert month_field(gen["months"], "covered_seconds") == [17 * DAY, 14 * DAY]
    assert month_field(gen["months"], "gap_seconds") == [0, 0]

    empty = empty_trend_report(tmp_path, asset_insurance_trend_report, START, END)
    assert empty["assets"] == []
    assert_fields(empty["totals"], premium_cents=0, window_policy_count=0, unreadable_records=0)

    assert_trend_validation(
        asset_insurance_trend_report, world, "2026-01-01T00:00:00Z", "2026-05-01T00:00:00Z"
    )
    with raises_code(NotFoundError, "depot_not_found"):
        asset_insurance_trend_report(world, START, END, depot_code="NOPE")
    with raises_code(NotFoundError, "category_not_found"):
        asset_insurance_trend_report(world, START, END, category_code="NOPE")
    assert_broken_tz_refused(asset_insurance_trend_report, world, END)
