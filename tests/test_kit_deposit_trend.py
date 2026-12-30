"""Kit deposit trend: exact custody months, attribution and reconciliation."""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import (
    DEPOSIT_TREND_MONEY_KEYS,
    assert_direction_counts,
    assert_fields,
    assert_month_fields,
    assert_payment_totals_reconcile,
    assert_trend_rows_refuse_foreign,
    assert_trend_validation,
    by_code,
    empty_trend_report,
    entry_codes,
    month_field,
    offset_trend_report,
    partial_trend_report,
    raises_code,
    read_only,
    seed_deposit_trend_world,
    seed_kit_trend_registry,
)
from conftest import TREND_MAY_END as END
from conftest import TREND_START as START
from kitward.errors import NotFoundError
from kitward.kit_deposit_trend import (
    kit_deposit_trend,
    kit_deposit_trend_report,
    kit_deposit_trend_rows,
)
from kitward.store import Store
from trend_seeders import assert_trend_limited, assert_trend_single


@pytest.fixture()
def world(store: Store) -> Store:
    _power, customer, gen, drill, saw, loose = seed_kit_trend_registry(store)
    # Whole POWER-KIT custody grows 20k to 60k; SAW-KIT declines 40k to
    # 10k; the partial hire splits by line weight (GEN-1 30k, LOOSE-1 10k).
    seed_deposit_trend_world(
        store,
        customer,
        [gen, drill],
        saw,
        [gen, loose],
        (30000, 10000),
        opening_held=12000,
        held=(20000, 30000, 40000, 60000),
        required=(10000, 15000, 20000, 25000),
        refunds=(4000, 10000),
        zero_id=13,
        zero_asset=loose,
        after_id=12,
        after_assets=[gen, drill],
    )
    return store


def test_exact_months_trend_and_ranking(world: Store) -> None:
    with read_only(world):
        report = kit_deposit_trend_report(world, START, END)
    assert month_field(report["months"], "month") == ["2026-01", "2026-02", "2026-03", "2026-04"]
    assert all(m["complete"] for m in report["months"])
    assert entry_codes(report, "kits", "kit_code") == [
        "POWER-KIT",
        "SAW-KIT",
        "GEN-KIT",
        "EMPTY-KIT",
    ]
    kits = by_code(report["kits"], "kit_code")

    power = kits["POWER-KIT"]
    assert power["rank"] == 1
    assert power["components"] == 2
    assert power["component_codes"] == ["DRILL-1", "GEN-1"]
    assert power["opening_custody_cents"] == 10000  # 12000 taken, 2000 refunded, pre-window
    assert month_field(power["months"], "taken_cents") == [27501, 30000, 40000, 60000]
    assert month_field(power["months"], "refunded_cents") == [3000, 7001, 0, 10000]
    assert month_field(power["months"], "net_custody_cents") == [24501, 22999, 40000, 50000]
    assert month_field(power["months"], "custody_balance_cents") == [34501, 57500, 97500, 147500]
    assert month_field(power["months"], "required_cents") == [50000, 30000, 40000, 50000]
    assert month_field(power["months"], "coverage_percent") == [55.0, 100.0, 100.0, 120.0]
    assert month_field(power["months"], "refund_rate_percent") == [10.91, 23.34, 0.0, 16.67]
    assert month_field(power["months"], "change_cents") == [None, 2499, 10000, 20000]
    assert month_field(power["months"], "change_percent") == [None, 9.09, 33.33, 50.0]
    assert_month_fields(
        power["months"], trailing_3m_average_taken_cents=[None, None, 32500.33, 43333.33]
    )
    assert month_field(power["months"], "whole_event_count") == [2, 2, 1, 2]
    assert month_field(power["months"], "partial_event_count") == [1, 1, 0, 0]
    assert power["taken_cents"] == 157501
    assert power["refunded_cents"] == 20001
    assert power["net_custody_cents"] == 137500
    assert power["closing_custody_cents"] == 147500
    assert power["required_cents"] == 170000
    assert power["shortfall_cents"] == 12499
    assert power["coverage_percent"] == 92.65
    assert power["refund_rate_percent"] == 12.7
    assert power["checkout_count"] == 9  # component incidences, whole hire counts twice
    assert power["deposit_checkout_count"] == 9
    assert power["refund_count"] == 7
    assert power["whole_event_count"] == 7
    assert power["partial_event_count"] == 2
    assert power["rental_count"] == 6  # the pre-window rental refunds inside it
    assert power["direction"] == "growing"
    assert power["slope_cents_per_month"] == 10749.7
    assert power["intercept_cents"] == 23250.7
    assert power["mean_monthly_taken_cents"] == 39375.25
    assert power["momentum_cents"] == 42499
    assert power["momentum_percent"] == 73.91
    assert power["peak_month"] == "2026-04"
    assert power["peak_taken_cents"] == 60000
    assert power["growth_streak_months"] == 3
    assert power["share_of_attributed_taken_percent"] == 46.32
    assert power["taken_per_component_cents"] == 78750.5
    assert power["reasons"] == ["custody_taken_growing", "under_held", "custody_still_held"]

    saw = kits["SAW-KIT"]
    assert saw["rank"] == 2
    assert saw["unrentable_components"] == 1
    assert month_field(saw["months"], "taken_cents") == [40000, 30000, 20000, 10000]
    assert saw["taken_cents"] == 100000
    assert saw["refunded_cents"] == 10000
    assert saw["closing_custody_cents"] == 90000
    assert saw["coverage_percent"] == 100.0
    assert saw["direction"] == "declining"
    assert saw["slope_cents_per_month"] == -10000.0
    assert saw["momentum_percent"] == -57.14
    assert saw["share_of_attributed_taken_percent"] == 29.41
    assert_fields(
        saw, reasons=["custody_taken_declining", "custody_still_held", "unrentable_component"]
    )

    gen = kits["GEN-KIT"]  # the shared component counts here in full too
    assert gen["rank"] == 3
    assert gen["opening_custody_cents"] == 5000
    assert month_field(gen["months"], "taken_cents") == [17501, 15000, 20000, 30000]
    assert month_field(gen["months"], "refunded_cents") == [1500, 5001, 0, 5000]
    assert gen["taken_cents"] == 82501
    assert gen["refunded_cents"] == 11501
    assert gen["closing_custody_cents"] == 76000
    assert gen["required_cents"] == 100000
    assert gen["coverage_percent"] == 82.5
    assert gen["whole_event_count"] == 9
    assert gen["partial_event_count"] == 0
    assert gen["direction"] == "growing"
    assert gen["slope_cents_per_month"] == 4249.7
    assert gen["share_of_attributed_taken_percent"] == 24.26
    assert gen["reasons"] == ["custody_taken_growing", "under_held", "custody_still_held"]

    empty = kits["EMPTY-KIT"]
    assert empty["empty"] is True
    assert empty["taken_cents"] == 0
    assert empty["direction"] == "insufficient_data"
    assert empty["peak_month"] is None
    assert empty["taken_per_component_cents"] is None
    assert empty["reasons"] == ["no_deposits_taken", "empty"]


def test_fleet_months_and_reconciliation(world: Store) -> None:
    report = kit_deposit_trend_report(world, START, END)
    fleet = report["fleet_months"]
    # Attributed fleet double-counts the shared GEN-1 by design.
    assert month_field(fleet, "taken_cents") == [85002, 75000, 80000, 100000]
    assert month_field(fleet, "refunded_cents") == [4500, 12002, 0, 25000]
    assert month_field(fleet, "custody_balance_cents") == [95502, 158500, 238500, 313500]
    assert month_field(fleet, "distinct_taken_cents") == [67501, 60000, 60000, 70000]
    assert month_field(fleet, "distinct_refunded_cents") == [3000, 7001, 0, 20000]
    assert month_field(fleet, "unkitted_taken_cents") == [2500, 0, 0, 0]
    assert month_field(fleet, "unkitted_refunded_cents") == [0, 1000, 0, 0]
    assert month_field(fleet, "unattributed_taken_cents") == [0, 7777, 0, 0]
    assert month_field(fleet, "unattributed_refunded_cents") == [0, 0, 4110, 0]
    assert month_field(fleet, "rental_count") == [4, 4, 2, 3]
    assert month_field(fleet, "active_kit_count") == [3, 3, 3, 3]
    totals = report["totals"]
    assert totals["kit_count"] == 4
    assert totals["active_kit_count"] == 3
    assert totals["empty_kits"] == 1
    assert totals["month_count"] == 4
    assert totals["highest_taken_kit"] == "POWER-KIT"
    assert totals["opening_custody_cents"] == 15000
    assert totals["taken_cents"] == 340002
    assert totals["refunded_cents"] == 41502
    assert totals["net_custody_cents"] == 298500
    assert totals["closing_custody_cents"] == 313500
    assert totals["required_cents"] == 370000
    assert totals["distinct_opening_custody_cents"] == 10000
    assert totals["distinct_taken_cents"] == 257501
    assert totals["distinct_refunded_cents"] == 30001
    assert totals["distinct_closing_custody_cents"] == 237500
    assert totals["unkitted_taken_cents"] == 2500
    assert totals["unkitted_closing_custody_cents"] == 1500
    assert totals["unattributed_taken_cents"] == 7777
    assert totals["unattributed_closing_custody_cents"] == 3667
    assert totals["window_opening_custody_cents"] == 10000
    assert totals["window_taken_cents"] == 267778
    assert totals["window_refunded_cents"] == 35111
    assert totals["window_net_custody_cents"] == 232667
    assert totals["window_closing_custody_cents"] == 242667
    assert totals["window_required_cents"] == 285000
    assert totals["window_checkout_count"] == 16
    assert totals["window_deposit_checkout_count"] == 15
    assert totals["window_refund_count"] == 11
    assert_payment_totals_reconcile(
        totals, "distinct_", "unkitted_", "unattributed_", keys=DEPOSIT_TREND_MONEY_KEYS
    )
    assert_direction_counts(totals, growing=2, stable=0, declining=1, insufficient_data=1)


def test_filter_limit_single_and_rows(world: Store) -> None:
    filtered = kit_deposit_trend_report(world, START, END, kit_code="GEN-KIT")
    assert entry_codes(filtered, "kits", "kit_code") == ["GEN-KIT"]
    assert filtered["kits"][0]["rank"] == 3  # fleet rank kept
    assert filtered["totals"]["taken_cents"] == 340002  # totals cover all

    assert_trend_limited(
        kit_deposit_trend_report,
        world,
        START,
        END,
        "kits",
        "kit_code",
        ["POWER-KIT", "SAW-KIT"],
        limit=2,
        count_field="kit_count",
        count=2,
        totals={"taken_cents": 340002},
    )

    assert_trend_single(
        kit_deposit_trend,
        world,
        "SAW-KIT",
        START,
        END,
        "kit",
        "kit_code",
        2,
        totals={"taken_cents": 340002},
    )
    with raises_code(NotFoundError, "kit_not_found"):
        kit_deposit_trend(world, "NOPE-KIT", START, END)

    rows = kit_deposit_trend_rows(kit_deposit_trend_report(world, START, END))
    assert len(rows) == 16
    assert rows[0]["kit_code"] == "POWER-KIT"
    assert rows[0]["month"] == "2026-01"
    assert rows[0]["taken_cents"] == 27501
    assert sum(r["taken_cents"] for r in rows) == 340002
    assert sum(r["net_custody_cents"] for r in rows) == 298500
    assert_trend_rows_refuse_foreign(kit_deposit_trend_rows, "kits", "kit_code", "X")


def test_partial_months_offset_and_empty(world: Store, tmp_path: Path) -> None:
    partial = partial_trend_report(kit_deposit_trend_report, world)
    assert month_field(partial["months"], "month") == ["2026-01", "2026-02"]
    # January events fall before the window and into the opening balance.
    assert partial["totals"]["opening_custody_cents"] == 95502
    assert partial["totals"]["taken_cents"] == 75000
    assert partial["totals"]["refunded_cents"] == 12002
    assert partial["totals"]["window_opening_custody_cents"] == 77001
    assert partial["totals"]["window_taken_cents"] == 67777
    offset = offset_trend_report(kit_deposit_trend_report, world)
    assert offset["totals"]["window_taken_cents"] == 267778
    empty = empty_trend_report(tmp_path, kit_deposit_trend_report, START, END)
    assert empty["kits"] == []
    assert empty["totals"]["taken_cents"] == 0
    assert empty["totals"]["window_closing_custody_cents"] == 0
    assert empty["totals"]["highest_taken_kit"] is None
    assert month_field(empty["fleet_months"], "taken_cents") == [0, 0, 0, 0]


def test_validation(world: Store) -> None:
    assert_trend_validation(
        kit_deposit_trend_report,
        world,
        "2026-01-01T00:00:00Z",
        "2026-05-01T00:00:00Z",
        filters={"kit_code": "NOPE-KIT"},
        broken_tz=True,
    )
