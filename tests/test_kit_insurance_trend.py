"""Kit insurance trend: exact premium cohorts, cover, reconciliation."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from conftest import (
    assert_broken_tz_refused,
    assert_fields,
    assert_kit_trend_partial_offset,
    assert_kit_trend_rows,
    assert_month_fields,
    assert_trend_validation,
    audit_count,
    by_code,
    corrupt_insurance_marker,
    empty_trend_report,
    month_field,
    raises_code,
    seed_insurance_trend_world,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.kit_insurance_trend import (
    kit_insurance_trend,
    kit_insurance_trend_report,
    kit_insurance_trend_rows,
)
from kitward.store import Store

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
END = datetime(2026, 5, 1, tzinfo=timezone.utc)
DAY = 86400


@pytest.fixture()
def world(store: Store) -> Store:
    return seed_insurance_trend_world(store, kits=True)


def test_exact_months_trend_and_ranking(world: Store) -> None:
    before = audit_count(world)
    report = kit_insurance_trend_report(world, START, END)
    assert audit_count(world) == before  # read-only
    assert month_field(report["kits"], "kit_code") == [
        "GEN-KIT",
        "POWER-KIT",
        "SAW-KIT",
        "EMPTY-KIT",
    ]
    kits = by_code(report["kits"], "kit_code")

    gen = kits["GEN-KIT"]
    assert gen["rank"] == 1  # premium and count tie broken by code
    assert_fields(gen, components=2, component_codes=["GEN-1", "OLD-1"])
    assert_fields(gen, unrentable_components=1, covered_asset_count=2)
    assert gen["covered_at_window_end_count"] == 1
    assert_month_fields(
        gen["months"],
        premium_cents=[10000, 27000, 30000, 40000],
        policy_count=[1, 2, 1, 1],
        covered_seconds=[31 * DAY, 56 * DAY, 31 * DAY, 30 * DAY],
        gap_seconds=[31 * DAY, 0, 31 * DAY, 30 * DAY],
        expiring_count=[1, 2, 1, 1],
    )
    assert_fields(gen, premium_cents=107000, excess_cents=25000)
    assert_fields(gen, covered_days=148.0, gap_days=92.0, coverage_percent=61.67)
    assert_fields(gen, share_of_attributed_premium_percent=34.08, direction="growing")
    assert_fields(gen, slope_cents_per_month=9300.0, momentum_cents=33000)
    assert gen["reasons"] == [
        "premium_growing",
        "coverage_gap_present",
        "expiring_policies_present",
        "unrentable_component",
    ]

    power = kits["POWER-KIT"]
    assert power["rank"] == 2
    assert_month_fields(
        power["months"],
        premium_cents=[10000, 20000, 37000, 40000],
        covered_seconds=[62 * DAY, 42 * DAY, 48 * DAY, 60 * DAY],
    )
    assert_fields(power, premium_cents=107000, covered_days=212.0, gap_days=28.0)
    assert_fields(power, coverage_percent=88.33, covered_at_window_end_count=2)
    assert_fields(power, slope_cents_per_month=10700.0, momentum_cents=47000)
    assert power["reasons"] == [
        "premium_growing",
        "coverage_gap_present",
        "expiring_policies_present",
    ]

    saw = kits["SAW-KIT"]
    assert saw["rank"] == 3
    assert month_field(saw["months"], "premium_cents") == [40000, 30000, 20000, 10000]
    assert_fields(saw, premium_cents=100000, covered_days=120.0, gap_days=0.0)
    assert_fields(saw, coverage_percent=100.0, direction="declining")
    assert saw["slope_cents_per_month"] == -10000.0
    assert saw["reasons"] == ["premium_declining", "expiring_policies_present"]

    empty = kits["EMPTY-KIT"]
    assert empty["empty"] is True
    assert_fields(empty, components=0, premium_cents=0, gap_seconds=0)
    assert empty["coverage_percent"] is None
    assert empty["average_premium_cents"] is None
    assert_fields(empty, direction="insufficient_data", reasons=["empty"])


def test_fleet_totals_reconciliation_and_unreadable(world: Store) -> None:
    corrupt_insurance_marker(world)
    report = kit_insurance_trend_report(world, START, END)
    assert_month_fields(
        report["fleet_months"],
        premium_cents=[60000, 77000, 87000, 90000],
        distinct_premium_cents=[50000, 57000, 57000, 50000],
        unkitted_premium_cents=[0, 3000, 0, 0],
        active_kit_count=[3, 3, 3, 3],
    )

    totals = report["totals"]
    # policy_count is kit-attributed incidences, distinct counts each policy once.
    assert_fields(totals, policy_count=14, premium_cents=314000, excess_cents=50000)
    assert_fields(totals, expiring_count=14, covered_seconds=480 * DAY)
    assert_fields(totals, gap_seconds=120 * DAY, distinct_policy_count=10)
    assert_fields(totals, distinct_premium_cents=214000, distinct_covered_seconds=360 * DAY)
    assert_fields(totals, distinct_gap_seconds=120 * DAY)
    assert totals["distinct_covered_at_window_end_count"] == 3
    assert_fields(totals, unkitted_policy_count=1, unkitted_premium_cents=3000)
    assert_fields(totals, unkitted_covered_seconds=28 * DAY, unkitted_gap_seconds=92 * DAY)
    assert_fields(totals, window_policy_count=11, window_premium_cents=217000)
    assert_fields(totals, window_covered_seconds=388 * DAY, unreadable_records=1)
    for key in ("policy_count", "premium_cents", "covered_seconds", "expiring_count"):
        assert totals[f"distinct_{key}"] + totals[f"unkitted_{key}"] == totals[f"window_{key}"]
    assert totals["direction_counts"] == {
        "growing": 2,
        "stable": 0,
        "declining": 1,
        "insufficient_data": 1,
    }


def test_filter_limit_single_and_rows(world: Store) -> None:
    saw = kit_insurance_trend_report(world, START, END, kit_code="SAW-KIT")
    assert month_field(saw["kits"], "kit_code") == ["SAW-KIT"]
    assert saw["kits"][0]["rank"] == 3  # fleet rank kept
    assert saw["totals"]["premium_cents"] == 314000  # fleet totals kept

    limited = kit_insurance_trend_report(world, START, END, limit=1)
    assert month_field(limited["kits"], "kit_code") == ["GEN-KIT"]
    assert limited["truncated"] is True
    assert limited["totals"]["premium_cents"] == 314000

    single = kit_insurance_trend(world, "SAW-KIT", START, END)
    assert single["kit"]["rank"] == 3
    assert single["kit"]["premium_cents"] == 100000
    assert single["totals"]["window_premium_cents"] == 217000
    with raises_code(NotFoundError, "kit_not_found"):
        kit_insurance_trend(world, "NOPE", START, END)
    with raises_code(ValidationError, "blank"):
        kit_insurance_trend(world, "  ", START, END)
    with raises_code(NotFoundError, "kit_not_found"):
        kit_insurance_trend_report(world, START, END, kit_code="NOPE")

    report = kit_insurance_trend_report(world, START, END)
    assert_kit_trend_rows(kit_insurance_trend_rows, report, "premium_cents", 314000, "GEN-KIT")
    rows = kit_insurance_trend_rows(report)
    assert sum(int(row["covered_seconds"]) for row in rows) == 480 * DAY


def test_current_register_partial_offset_empty_and_validation(world: Store, tmp_path: Path) -> None:
    # Kitting EMPTY-1 moves its policy inside; unkitted falls to zero.
    with world.transaction() as conn:
        conn.execute(
            "INSERT INTO kit_items(kit_id, asset_id) "
            "SELECT k.id, a.id FROM kits k, assets a "
            "WHERE k.code = 'SAW-KIT' AND a.code = 'EMPTY-1'"
        )
    moved = kit_insurance_trend_report(world, START, END)
    kits = by_code(moved["kits"], "kit_code")
    assert kits["SAW-KIT"]["premium_cents"] == 103000
    assert kits["SAW-KIT"]["components"] == 2
    assert moved["totals"]["unkitted_premium_cents"] == 0
    assert moved["totals"]["distinct_premium_cents"] == 217000
    assert moved["totals"]["window_premium_cents"] == 217000

    partial = assert_kit_trend_partial_offset(
        kit_insurance_trend_report, world, END, "window_premium_cents", 217000
    )
    gen = by_code(partial["kits"], "kit_code")["GEN-KIT"]
    assert month_field(gen["months"], "premium_cents") == [0, 27000]

    empty = empty_trend_report(tmp_path, kit_insurance_trend_report, START, END)
    assert empty["kits"] == []
    assert_fields(empty["totals"], premium_cents=0, unreadable_records=0)

    assert_trend_validation(
        kit_insurance_trend_report, world, "2026-01-01T00:00:00Z", "2026-05-01T00:00:00Z"
    )
    assert_broken_tz_refused(kit_insurance_trend_report, world, END)
