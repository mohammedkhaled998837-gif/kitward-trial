"""Kit warranty trend: exact cohorts, attribution, reconciliation."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from conftest import (
    assert_fields,
    assert_kit_trend_partial_offset,
    assert_kit_trend_rows,
    assert_month_fields,
    assert_payment_totals_reconcile,
    assert_trend_validation_with_tz,
    audit_count,
    by_code,
    corrupt_warranty_marker,
    empty_trend_report,
    month_field,
    raises_code,
    seed_warranty_trend_world,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.kit_warranty_trend import (
    kit_warranty_trend,
    kit_warranty_trend_report,
    kit_warranty_trend_rows,
)
from kitward.store import Store

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
END = datetime(2026, 5, 1, tzinfo=timezone.utc)


@pytest.fixture()
def world(store: Store) -> Store:
    return seed_warranty_trend_world(store, kits=True)


def test_exact_months_trend_and_ranking(world: Store) -> None:
    before = audit_count(world)
    report = kit_warranty_trend_report(world, START, END)
    assert audit_count(world) == before  # read-only
    assert month_field(report["kits"], "kit_code") == [
        "GEN-KIT",
        "POWER-KIT",
        "SAW-KIT",
        "EMPTY-KIT",
    ]
    kits = by_code(report["kits"], "kit_code")

    gen = kits["GEN-KIT"]
    assert gen["empty"] is False
    assert_fields(gen, rank=1, components=2, component_codes=["GEN-1", "OLD-1"])
    assert_fields(gen, unrentable_components=1, claimed_asset_count=2)  # OLD-1 retired
    assert_month_fields(gen["months"], claimed_cents=[10000, 27000, 30000, 40000])
    assert_month_fields(gen["months"], claim_count=[1, 2, 1, 1])
    assert_month_fields(gen["months"], claimed_asset_count=[1, 2, 1, 1])
    assert_month_fields(gen["months"], approved_cents=[10000, 22000, 0, 0])
    assert_month_fields(gen["months"], open_claimed_cents=[0, 0, 0, 40000])
    assert_month_fields(gen["months"], shortfall_cents=[0, 5000, 30000, 0])
    assert_month_fields(gen["months"], cumulative_claimed_cents=[10000, 37000, 67000, 107000])
    assert_fields(gen, claim_count=5, claimed_cents=107000, open_count=1)
    assert_fields(gen, approved_count=3, rejected_count=1, resolved_claimed_cents=67000)
    assert_fields(gen, approved_cents=32000, shortfall_cents=35000)
    assert_fields(gen, full_approval_count=2, partial_approval_count=1)
    assert_fields(gen, zero_approval_count=0, document_count=5)  # distinct/month, summed
    assert_fields(gen, average_claimed_cents=21400.0, approval_rate_percent=75.0)
    assert_fields(gen, rejection_rate_percent=25.0, recovery_percent=47.76)
    assert_fields(gen, open_share_percent=37.38, average_resolution_days=10.5)
    assert_fields(gen, share_of_attributed_claimed_percent=34.29, direction="growing")
    assert_fields(gen, slope_cents_per_month=9300.0, mean_monthly_claimed_cents=26750.0)
    assert_fields(gen, momentum_cents=33000, momentum_percent=89.19)
    assert_fields(gen, peak_month="2026-04", trough_month="2026-01")
    assert gen["reasons"] == [
        "claims_growing",
        "open_claims_present",
        "rejected_claims_present",
        "partial_approvals_present",
        "low_recovery",
        "unrentable_component",
    ]

    power = kits["POWER-KIT"]
    assert_fields(power, rank=2, component_codes=["GEN-1", "GEN-2"])
    assert_fields(power, unrentable_components=0, claimed_cents=105000)  # GEN-1 here too
    assert_month_fields(power["months"], claimed_cents=[15000, 20000, 30000, 40000])
    assert_month_fields(power["months"], claimed_asset_count=[2, 1, 1, 1])
    assert_fields(power, open_count=2, open_claimed_cents=45000, approved_cents=25000)
    assert_fields(power, shortfall_cents=35000, recovery_percent=41.67)
    assert_fields(power, average_resolution_days=11.67, direction="growing")
    assert_fields(power, share_of_attributed_claimed_percent=33.65)
    assert_fields(power, slope_cents_per_month=8500.0, momentum_cents=35000)
    assert_fields(power, momentum_percent=100.0)
    assert power["reasons"] == [
        "claims_growing",
        "open_claims_present",
        "rejected_claims_present",
        "partial_approvals_present",
        "low_recovery",
    ]

    saw = kits["SAW-KIT"]
    assert_fields(saw, rank=3, direction="declining", slope_cents_per_month=-10000.0)
    assert_month_fields(saw["months"], claimed_cents=[40000, 30000, 20000, 10000])
    assert_fields(saw, approved_cents=60000, shortfall_cents=40000)  # zero approval, full
    assert_fields(saw, full_approval_count=3, zero_approval_count=1)
    assert_fields(saw, recovery_percent=60.0, average_resolution_days=15.0)
    assert_fields(saw, share_of_attributed_claimed_percent=32.05)
    assert_fields(saw, reasons=["claims_declining", "zero_approvals_present"])

    empty = kits["EMPTY-KIT"]
    assert empty["empty"] is True
    assert empty["average_claimed_cents"] is None
    assert empty["recovery_percent"] is None
    assert_fields(empty, rank=4, components=0, claim_count=0)
    assert_fields(empty, direction="insufficient_data", reasons=["no_claims", "empty"])


def test_fleet_totals_reconciliation_and_unreadable(world: Store) -> None:
    corrupt_warranty_marker(world)
    report = kit_warranty_trend_report(world, START, END)
    fleet = report["fleet_months"]
    # Attributed: the shared GEN-1 counts in both of its kits.
    assert_month_fields(fleet, claimed_cents=[65000, 77000, 80000, 90000])
    assert_month_fields(fleet, claim_count=[4, 4, 3, 3])
    assert_month_fields(fleet, active_kit_count=[3, 3, 3, 3])
    assert_month_fields(fleet, distinct_claimed_cents=[55000, 57000, 50000, 50000])
    assert_month_fields(fleet, distinct_claimed_asset_count=[3, 3, 2, 2])
    assert_month_fields(fleet, unkitted_claimed_cents=[3000, 0, 0, 0])
    assert_month_fields(fleet, unkitted_claimed_asset_count=[1, 0, 0, 0])

    totals = report["totals"]
    assert_fields(totals, kit_count=4, active_kit_count=3, empty_kits=1)
    assert_fields(totals, claim_count=14, claimed_cents=312000)  # kit incidences
    assert_fields(totals, approved_cents=117000, shortfall_cents=110000)
    assert_fields(totals, recovery_percent=51.54, distinct_claim_count=10)
    assert_fields(totals, distinct_claimed_cents=212000, unkitted_claim_count=1)
    assert_fields(totals, unkitted_claimed_cents=3000, window_claim_count=11)
    assert_fields(totals, window_claimed_cents=215000, window_approved_cents=95000)
    assert_fields(totals, window_shortfall_cents=75000, unreadable_records=1)
    assert_payment_totals_reconcile(
        totals,
        "distinct_",
        "unkitted_",
        keys=("claim_count", "claimed_cents", "approved_cents", "shortfall_cents"),
    )
    assert_fields(
        totals, direction_counts={"growing": 2, "stable": 0, "declining": 1, "insufficient_data": 1}
    )


def test_filter_limit_single_rows_and_current_register(world: Store) -> None:
    saw_only = kit_warranty_trend_report(world, START, END, kit_code="SAW-KIT")
    assert month_field(saw_only["kits"], "kit_code") == ["SAW-KIT"]
    assert_fields(saw_only["kits"][0], rank=3)  # fleet rank kept
    assert_fields(saw_only["totals"], claimed_cents=312000)  # fleet totals kept

    limited = kit_warranty_trend_report(world, START, END, limit=1)
    assert month_field(limited["kits"], "kit_code") == ["GEN-KIT"]
    assert limited["truncated"] is True
    assert_fields(limited["totals"], claimed_cents=312000)

    single = kit_warranty_trend(world, "POWER-KIT", START, END)
    assert_fields(single["kit"], rank=2, claimed_cents=105000)
    assert_fields(single["totals"], window_claimed_cents=215000)
    with raises_code(NotFoundError, "kit_not_found"):
        kit_warranty_trend(world, "NOPE", START, END)
    with raises_code(ValidationError, "blank"):
        kit_warranty_trend(world, "  ", START, END)

    assert_kit_trend_rows(
        kit_warranty_trend_rows,
        kit_warranty_trend_report(world, START, END),
        "claimed_cents",
        312000,
        "GEN-KIT",
    )

    # Current register: kitting LONE-1 moves its claim inside.
    kit_row = world.fetch_one("SELECT id FROM kits WHERE code = 'EMPTY-KIT'")
    lone_row = world.fetch_one("SELECT id FROM assets WHERE code = 'LONE-1'")
    assert kit_row is not None and lone_row is not None
    with world.transaction() as conn:
        conn.execute(
            "INSERT INTO kit_items(kit_id, asset_id) VALUES (?, ?)",
            (int(kit_row["id"]), int(lone_row["id"])),
        )
    moved = kit_warranty_trend_report(world, START, END)
    kits = by_code(moved["kits"], "kit_code")
    assert kits["EMPTY-KIT"]["empty"] is False
    assert_fields(kits["EMPTY-KIT"], claimed_cents=3000, reasons=["single_active_month"])
    assert_fields(moved["totals"], unkitted_claimed_cents=0, distinct_claimed_cents=215000)
    assert_fields(moved["totals"], window_claimed_cents=215000)


def test_partial_offset_empty_and_validation(world: Store, tmp_path: Path) -> None:
    partial = assert_kit_trend_partial_offset(
        kit_warranty_trend_report, world, END, "window_claimed_cents", 215000
    )
    kits = by_code(partial["kits"], "kit_code")
    assert_month_fields(kits["POWER-KIT"]["months"], claimed_cents=[0, 20000])
    assert_month_fields(kits["GEN-KIT"]["months"], claimed_cents=[0, 27000])

    empty = empty_trend_report(tmp_path, kit_warranty_trend_report, START, END)
    assert empty["kits"] == []
    assert_fields(empty["totals"], claimed_cents=0, window_claim_count=0)
    assert_fields(empty["totals"], unreadable_records=0)

    assert_trend_validation_with_tz(kit_warranty_trend_report, world, END)
    with raises_code(NotFoundError, "kit_not_found"):
        kit_warranty_trend_report(world, START, END, kit_code="NOPE")
