"""Category warranty trend: exact cohorts, outcomes, reconciliation."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from conftest import (
    assert_fields,
    assert_kit_trend_partial_offset,
    assert_kit_trend_rows,
    assert_month_fields,
    assert_trend_validation_with_tz,
    assert_warranty_fleet_totals,
    audit_count,
    by_code,
    corrupt_warranty_marker,
    empty_trend_report,
    month_field,
    raises_code,
    seed_warranty_trend_world,
)
from kitward.category_warranty_trend import (
    category_warranty_trend,
    category_warranty_trend_report,
    category_warranty_trend_rows,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
END = datetime(2026, 5, 1, tzinfo=timezone.utc)


@pytest.fixture()
def world(store: Store) -> Store:
    return seed_warranty_trend_world(store, empty_category=True)


def test_exact_months_trend_and_ranking(world: Store) -> None:
    before = audit_count(world)
    report = category_warranty_trend_report(world, START, END)
    assert audit_count(world) == before  # read-only
    assert month_field(report["categories"], "category_code") == ["POWER", "TOOL", "EMPTYCAT"]
    categories = by_code(report["categories"], "category_code")

    power = categories["POWER"]
    assert_fields(power, rank=1, registered_asset_count=3, registered_depot_count=1)
    assert_fields(power, claimed_asset_count=3, claim_count=6, claimed_cents=112000)
    assert_month_fields(
        power["months"],
        claimed_cents=[15000, 27000, 30000, 40000],
        claim_count=[2, 2, 1, 1],
        claimed_asset_count=[2, 2, 1, 1],
        approved_cents=[10000, 22000, 0, 0],
        open_claimed_cents=[5000, 0, 0, 40000],
        shortfall_cents=[0, 5000, 30000, 0],
        cumulative_claimed_cents=[15000, 42000, 72000, 112000],
    )
    assert_fields(power, open_count=2, approved_count=3, rejected_count=1)
    assert_fields(power, resolved_claimed_cents=67000, approved_cents=32000)
    assert_fields(power, shortfall_cents=35000, full_approval_count=2)
    assert_fields(power, partial_approval_count=1, zero_approval_count=0)
    assert_fields(power, document_count=6)  # distinct/month, summed
    assert_fields(power, average_claimed_cents=18666.67, approval_rate_percent=75.0)
    assert_fields(power, rejection_rate_percent=25.0, recovery_percent=47.76)
    assert_fields(power, open_share_percent=40.18, average_resolution_days=10.5)
    assert_fields(power, share_of_scope_claimed_percent=52.83, direction="growing")
    assert_fields(power, slope_cents_per_month=7800.0, mean_monthly_claimed_cents=28000.0)
    assert_fields(power, momentum_cents=28000, momentum_percent=66.67)
    assert_fields(power, peak_month="2026-04", trough_month="2026-01")
    assert power["reasons"] == [
        "claims_growing",
        "open_claims_present",
        "rejected_claims_present",
        "partial_approvals_present",
        "low_recovery",
    ]

    tool = categories["TOOL"]
    assert_fields(tool, rank=2, registered_asset_count=2, registered_depot_count=1)
    assert_fields(tool, claimed_asset_count=1)
    assert month_field(tool["months"], "claimed_cents") == [40000, 30000, 20000, 10000]
    assert_fields(tool, direction="declining", slope_cents_per_month=-10000.0)
    assert_fields(tool, approved_cents=60000, shortfall_cents=40000)  # zero approval, full
    assert_fields(tool, full_approval_count=3, zero_approval_count=1)
    assert_fields(tool, recovery_percent=60.0, average_resolution_days=15.0)
    assert_fields(tool, share_of_scope_claimed_percent=47.17)
    assert tool["reasons"] == ["claims_declining", "zero_approvals_present"]

    empty = categories["EMPTYCAT"]
    assert empty["average_claimed_cents"] is None
    assert empty["recovery_percent"] is None
    assert_fields(empty, rank=3, registered_asset_count=0, registered_depot_count=0)
    assert_fields(empty, claim_count=0, direction="insufficient_data")
    assert empty["reasons"] == ["no_claims", "empty_category"]


def test_fleet_totals_reconciliation_and_unreadable(world: Store) -> None:
    corrupt_warranty_marker(world)
    report = category_warranty_trend_report(world, START, END)
    assert_warranty_fleet_totals(report)
    assert_month_fields(
        report["fleet_months"], claimed_asset_count=[3, 3, 2, 2], active_category_count=[2] * 4
    )
    assert_fields(report["totals"], category_count=3, active_category_count=2)
    assert_fields(
        report["totals"],
        direction_counts={"growing": 1, "stable": 0, "declining": 1, "insufficient_data": 1},
    )


def test_filters_limit_single_rows_and_current_category(world: Store) -> None:
    north = category_warranty_trend_report(world, START, END, depot_code="NORTH")
    assert month_field(north["categories"], "category_code") == ["POWER", "EMPTYCAT", "TOOL"]
    assert_fields(north["totals"], claimed_cents=112000, out_of_scope_claimed_cents=100000)
    assert_fields(north["totals"], window_claimed_cents=212000)
    tool = by_code(north["categories"], "category_code")["TOOL"]
    assert tool["claimed_cents"] == 0  # zero-filled under the filter
    assert tool["reasons"] == ["no_claims"]

    tool_only = category_warranty_trend_report(world, START, END, category_code="TOOL")
    assert month_field(tool_only["categories"], "category_code") == ["TOOL"]
    assert tool_only["categories"][0]["rank"] == 2  # fleet rank kept
    assert tool_only["totals"]["claimed_cents"] == 212000  # fleet totals kept

    limited = category_warranty_trend_report(world, START, END, limit=1)
    assert month_field(limited["categories"], "category_code") == ["POWER"]
    assert limited["truncated"] is True
    assert limited["totals"]["claimed_cents"] == 212000

    single = category_warranty_trend(world, "TOOL", START, END)
    assert single["category"]["rank"] == 2
    assert single["category"]["claimed_cents"] == 100000
    assert single["totals"]["window_claimed_cents"] == 212000
    with raises_code(NotFoundError, "category_not_found"):
        category_warranty_trend(world, "NOPE", START, END)
    with raises_code(ValidationError, "blank"):
        category_warranty_trend(world, "  ", START, END)

    assert_kit_trend_rows(
        category_warranty_trend_rows,
        category_warranty_trend_report(world, START, END),
        "claimed_cents",
        212000,
        "POWER",
        key="category_code",
        count=12,
    )

    # Current register: recategorising SAW-1 moves its whole history.
    power_row = world.fetch_one("SELECT id FROM categories WHERE code = 'POWER'")
    assert power_row is not None
    with world.transaction() as conn:
        conn.execute(
            "UPDATE assets SET category_id = ? WHERE code = 'SAW-1'", (int(power_row["id"]),)
        )
    moved = category_warranty_trend_report(world, START, END)
    categories = by_code(moved["categories"], "category_code")
    assert_fields(categories["POWER"], claimed_cents=212000, claimed_asset_count=4)
    assert_fields(categories["POWER"], registered_depot_count=2)
    assert categories["TOOL"]["claimed_cents"] == 0
    assert categories["TOOL"]["reasons"] == ["no_claims"]


def test_partial_offset_empty_and_validation(world: Store, tmp_path: Path) -> None:
    partial = assert_kit_trend_partial_offset(
        category_warranty_trend_report, world, END, "claimed_cents", 212000
    )
    power = by_code(partial["categories"], "category_code")["POWER"]
    assert month_field(power["months"], "claimed_cents") == [0, 27000]

    empty = empty_trend_report(tmp_path, category_warranty_trend_report, START, END)
    assert empty["categories"] == []
    assert_fields(empty["totals"], claimed_cents=0, window_claim_count=0)
    assert_fields(empty["totals"], unreadable_records=0)

    assert_trend_validation_with_tz(category_warranty_trend_report, world, END)
    with raises_code(NotFoundError, "category_not_found"):
        category_warranty_trend_report(world, START, END, category_code="NOPE")
    with raises_code(NotFoundError, "depot_not_found"):
        category_warranty_trend_report(world, START, END, depot_code="NOPE")
