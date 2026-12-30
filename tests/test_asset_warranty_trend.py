"""Asset warranty trend: exact cohorts, outcomes, reconciliation."""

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
from kitward.asset_warranty_trend import (
    asset_warranty_trend,
    asset_warranty_trend_report,
    asset_warranty_trend_rows,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
END = datetime(2026, 5, 1, tzinfo=timezone.utc)


@pytest.fixture()
def world(store: Store) -> Store:
    return seed_warranty_trend_world(store)


def test_exact_months_trend_and_ranking(world: Store) -> None:
    before = audit_count(world)
    report = asset_warranty_trend_report(world, START, END)
    assert audit_count(world) == before  # read-only
    assert month_field(report["assets"], "asset_code") == [
        "GEN-1",
        "SAW-1",
        "OLD-1",
        "GEN-2",
        "EMPTY-1",
    ]
    assets = by_code(report["assets"], "asset_code")

    gen = assets["GEN-1"]
    assert_fields(gen, rank=1)  # tied claimed and count with SAW-1; code wins
    assert_month_fields(gen["months"], claimed_cents=[10000, 20000, 30000, 40000])
    assert_month_fields(gen["months"], approved_cents=[10000, 15000, 0, 0])
    assert_month_fields(gen["months"], open_claimed_cents=[0, 0, 0, 40000])
    assert_month_fields(gen["months"], shortfall_cents=[0, 5000, 30000, 0])
    assert_month_fields(gen["months"], cumulative_claimed_cents=[10000, 30000, 60000, 100000])
    assert_fields(gen["months"][3], trailing_3m_average_claimed_cents=30000.0)
    assert_fields(gen, claim_count=4, claimed_cents=100000, open_count=1)
    assert_fields(gen, approved_count=2, rejected_count=1, resolved_claimed_cents=60000)
    assert_fields(gen, approved_cents=25000, shortfall_cents=35000, full_approval_count=1)
    assert_fields(gen, partial_approval_count=1, zero_approval_count=0, document_count=4)
    assert_fields(gen, average_claimed_cents=25000.0, approval_rate_percent=66.67)
    assert_fields(gen, rejection_rate_percent=33.33, recovery_percent=41.67)
    assert_fields(gen, open_share_percent=40.0, average_resolution_days=11.67)
    assert_fields(gen, share_of_scope_claimed_percent=47.17, direction="growing")
    assert_fields(gen, slope_cents_per_month=10000.0, mean_monthly_claimed_cents=25000.0)
    assert_fields(gen, momentum_cents=40000, momentum_percent=133.33, peak_month="2026-04")
    assert_fields(gen, peak_claimed_cents=40000, trough_month="2026-01")
    assert gen["reasons"] == [
        "claims_growing",
        "open_claims_present",
        "rejected_claims_present",
        "partial_approvals_present",
        "low_recovery",
    ]

    saw = assets["SAW-1"]
    assert_fields(saw, rank=2)
    assert_month_fields(saw["months"], claimed_cents=[40000, 30000, 20000, 10000])
    assert_fields(saw, direction="declining", slope_cents_per_month=-10000.0)
    assert_fields(saw, approved_cents=60000, shortfall_cents=40000, full_approval_count=3)
    assert_fields(saw, zero_approval_count=1, recovery_percent=60.0)
    assert_fields(saw, average_resolution_days=15.0)
    assert saw["reasons"] == ["claims_declining", "zero_approvals_present"]

    assert_fields(
        assets["OLD-1"],
        claimed_cents=7000,
        reasons=["single_active_month", "claims_after_retirement"],
    )
    gen2 = assets["GEN-2"]
    # The December claim is outside; nothing resolved, never zero.
    assert_fields(gen2, claimed_cents=5000, reasons=["single_active_month", "open_claims_present"])
    assert gen2["recovery_percent"] is None
    assert gen2["average_resolution_days"] is None
    empty = assets["EMPTY-1"]
    assert_fields(empty, claim_count=0, direction="insufficient_data", reasons=["no_claims"])
    assert empty["average_claimed_cents"] is None


def test_fleet_totals_reconciliation_and_unreadable(world: Store) -> None:
    corrupt_warranty_marker(world)
    report = asset_warranty_trend_report(world, START, END)
    assert_warranty_fleet_totals(report)
    assert_month_fields(report["fleet_months"], active_asset_count=[3, 3, 2, 2])
    assert_fields(
        report["totals"],
        direction_counts={"growing": 1, "stable": 0, "declining": 1, "insufficient_data": 3},
    )


def test_filters_limit_single_and_rows(world: Store) -> None:
    north = asset_warranty_trend_report(world, START, END, depot_code="NORTH")
    assert month_field(north["assets"], "asset_code") == ["GEN-1", "OLD-1", "GEN-2"]
    assert_fields(north["totals"], claimed_cents=112000, out_of_scope_claimed_cents=100000)
    assert_fields(north["totals"], window_claimed_cents=212000)

    tool = asset_warranty_trend_report(world, START, END, category_code="TOOL")
    assert month_field(tool["assets"], "asset_code") == ["SAW-1", "EMPTY-1"]
    assert_fields(tool["totals"], claimed_cents=100000)

    limited = asset_warranty_trend_report(world, START, END, limit=2)
    assert month_field(limited["assets"], "asset_code") == ["GEN-1", "SAW-1"]
    assert limited["truncated"] is True
    assert_fields(limited["totals"], claimed_cents=212000)

    single = asset_warranty_trend(world, "SAW-1", START, END)
    assert_fields(single["asset"], rank=2, claimed_cents=100000)
    assert_fields(single["totals"], window_claimed_cents=212000)
    with raises_code(NotFoundError, "asset_not_found"):
        asset_warranty_trend(world, "NOPE-1", START, END)
    with raises_code(ValidationError, "blank"):
        asset_warranty_trend(world, "  ", START, END)

    assert_kit_trend_rows(
        asset_warranty_trend_rows,
        asset_warranty_trend_report(world, START, END),
        "claimed_cents",
        212000,
        "GEN-1",
        key="asset_code",
        count=20,
        collection="assets",
    )


def test_partial_offset_empty_and_validation(world: Store, tmp_path: Path) -> None:
    partial = assert_kit_trend_partial_offset(
        asset_warranty_trend_report, world, END, "claimed_cents", 212000
    )
    gen = by_code(partial["assets"], "asset_code")["GEN-1"]
    assert_month_fields(gen["months"], claimed_cents=[0, 20000])

    empty = empty_trend_report(tmp_path, asset_warranty_trend_report, START, END)
    assert empty["assets"] == []
    assert_fields(empty["totals"], claimed_cents=0, window_claim_count=0)
    assert_fields(empty["totals"], unreadable_records=0)

    assert_trend_validation_with_tz(asset_warranty_trend_report, world, END)
    with raises_code(NotFoundError, "depot_not_found"):
        asset_warranty_trend_report(world, START, END, depot_code="NOPE")
    with raises_code(NotFoundError, "category_not_found"):
        asset_warranty_trend_report(world, START, END, category_code="NOPE")
