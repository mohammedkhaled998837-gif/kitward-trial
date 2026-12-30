"""Depot warranty trend: exact cohorts, outcomes, reconciliation."""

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
from kitward.depot_warranty_trend import (
    depot_warranty_trend,
    depot_warranty_trend_report,
    depot_warranty_trend_rows,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
END = datetime(2026, 5, 1, tzinfo=timezone.utc)


@pytest.fixture()
def world(store: Store) -> Store:
    return seed_warranty_trend_world(store, east=True)


def test_exact_months_trend_and_ranking(world: Store) -> None:
    before = audit_count(world)
    report = depot_warranty_trend_report(world, START, END)
    assert audit_count(world) == before  # read-only
    assert month_field(report["depots"], "depot_code") == ["NORTH", "SOUTH", "EAST"]
    depots = by_code(report["depots"], "depot_code")

    north = depots["NORTH"]
    assert north["active"] is True
    assert_fields(north, rank=1, registered_asset_count=3, claimed_asset_count=3)
    assert_month_fields(north["months"], claimed_cents=[15000, 27000, 30000, 40000])
    assert_month_fields(north["months"], claim_count=[2, 2, 1, 1])
    assert_month_fields(north["months"], claimed_asset_count=[2, 2, 1, 1])
    assert_month_fields(north["months"], approved_cents=[10000, 22000, 0, 0])
    assert_month_fields(north["months"], open_claimed_cents=[5000, 0, 0, 40000])
    assert_month_fields(north["months"], shortfall_cents=[0, 5000, 30000, 0])
    assert_month_fields(north["months"], cumulative_claimed_cents=[15000, 42000, 72000, 112000])
    assert_fields(north, claim_count=6, claimed_cents=112000, open_count=2)
    assert_fields(north, approved_count=3, rejected_count=1, resolved_claimed_cents=67000)
    assert_fields(north, approved_cents=32000, shortfall_cents=35000, full_approval_count=2)
    assert_fields(north, partial_approval_count=1, zero_approval_count=0, document_count=6)
    assert_fields(north, average_claimed_cents=18666.67, approval_rate_percent=75.0)
    assert_fields(north, rejection_rate_percent=25.0, recovery_percent=47.76)
    assert_fields(north, open_share_percent=40.18, average_resolution_days=10.5)
    assert_fields(north, share_of_scope_claimed_percent=52.83, direction="growing")
    assert_fields(north, slope_cents_per_month=7800.0, mean_monthly_claimed_cents=28000.0)
    assert_fields(north, momentum_cents=28000, momentum_percent=66.67, peak_month="2026-04")
    assert_fields(north, trough_month="2026-01")
    assert north["reasons"] == [
        "claims_growing",
        "open_claims_present",
        "rejected_claims_present",
        "partial_approvals_present",
        "low_recovery",
    ]

    south = depots["SOUTH"]
    assert_fields(south, rank=2, registered_asset_count=2, claimed_asset_count=1)
    assert_month_fields(south["months"], claimed_cents=[40000, 30000, 20000, 10000])
    assert_fields(south, direction="declining", slope_cents_per_month=-10000.0)
    assert_fields(south, approved_cents=60000, shortfall_cents=40000, full_approval_count=3)
    assert_fields(south, zero_approval_count=1, recovery_percent=60.0)
    assert_fields(south, average_resolution_days=15.0, share_of_scope_claimed_percent=47.17)
    assert south["reasons"] == ["claims_declining", "zero_approvals_present"]

    east = depots["EAST"]
    assert east["active"] is False
    assert east["average_claimed_cents"] is None
    assert east["recovery_percent"] is None
    assert_fields(east, rank=3, registered_asset_count=0, claim_count=0)
    assert_fields(east, direction="insufficient_data", reasons=["no_claims", "empty_depot"])


def test_fleet_totals_reconciliation_and_unreadable(world: Store) -> None:
    corrupt_warranty_marker(world)
    report = depot_warranty_trend_report(world, START, END)
    assert_warranty_fleet_totals(report)
    assert_month_fields(report["fleet_months"], claimed_asset_count=[3, 3, 2, 2])
    assert_month_fields(report["fleet_months"], active_depot_count=[2, 2, 2, 2])
    totals = report["totals"]
    assert_fields(totals, depot_count=3, active_depot_count=2)
    assert_fields(
        totals, direction_counts={"growing": 1, "stable": 0, "declining": 1, "insufficient_data": 1}
    )


def test_filters_limit_single_rows_and_current_home(world: Store) -> None:
    tool = depot_warranty_trend_report(world, START, END, category_code="TOOL")
    assert month_field(tool["depots"], "depot_code") == ["SOUTH", "EAST", "NORTH"]
    assert_fields(tool["totals"], claimed_cents=100000, out_of_scope_claimed_cents=112000)
    assert_fields(tool["totals"], window_claimed_cents=212000)
    north = by_code(tool["depots"], "depot_code")["NORTH"]
    assert_fields(north, claimed_cents=0, reasons=["no_claims"])  # zero-filled

    south_only = depot_warranty_trend_report(world, START, END, depot_code="SOUTH")
    assert month_field(south_only["depots"], "depot_code") == ["SOUTH"]
    assert_fields(south_only["depots"][0], rank=2)  # fleet rank kept
    assert_fields(south_only["totals"], claimed_cents=212000)  # fleet totals kept

    limited = depot_warranty_trend_report(world, START, END, limit=1)
    assert month_field(limited["depots"], "depot_code") == ["NORTH"]
    assert limited["truncated"] is True
    assert_fields(limited["totals"], claimed_cents=212000)

    single = depot_warranty_trend(world, "SOUTH", START, END)
    assert_fields(single["depot"], rank=2, claimed_cents=100000)
    assert_fields(single["totals"], window_claimed_cents=212000)
    with raises_code(NotFoundError, "depot_not_found"):
        depot_warranty_trend(world, "NOPE", START, END)
    with raises_code(ValidationError, "blank"):
        depot_warranty_trend(world, "  ", START, END)

    assert_kit_trend_rows(
        depot_warranty_trend_rows,
        depot_warranty_trend_report(world, START, END),
        "claimed_cents",
        212000,
        "NORTH",
        key="depot_code",
        count=12,
        collection="depots",
    )

    # Current register: re-homing SAW-1 moves its whole history.
    north_row = world.fetch_one("SELECT id FROM depots WHERE code = 'NORTH'")
    assert north_row is not None
    with world.transaction() as conn:
        conn.execute("UPDATE assets SET depot_id = ? WHERE code = 'SAW-1'", (int(north_row["id"]),))
    moved = depot_warranty_trend_report(world, START, END)
    depots = by_code(moved["depots"], "depot_code")
    assert_fields(depots["NORTH"], claimed_cents=212000, claimed_asset_count=4)
    assert_fields(depots["SOUTH"], claimed_cents=0, reasons=["no_claims"])


def test_partial_offset_empty_and_validation(world: Store, tmp_path: Path) -> None:
    partial = assert_kit_trend_partial_offset(
        depot_warranty_trend_report, world, END, "claimed_cents", 212000
    )
    north = by_code(partial["depots"], "depot_code")["NORTH"]
    assert_month_fields(north["months"], claimed_cents=[0, 27000])

    empty = empty_trend_report(tmp_path, depot_warranty_trend_report, START, END)
    assert empty["depots"] == []
    assert_fields(empty["totals"], claimed_cents=0, window_claim_count=0)
    assert_fields(empty["totals"], unreadable_records=0)

    assert_trend_validation_with_tz(depot_warranty_trend_report, world, END)
    with raises_code(NotFoundError, "depot_not_found"):
        depot_warranty_trend_report(world, START, END, depot_code="NOPE")
    with raises_code(NotFoundError, "category_not_found"):
        depot_warranty_trend_report(world, START, END, category_code="NOPE")
