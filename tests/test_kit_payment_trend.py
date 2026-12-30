"""Kit payment trend: exact cash months, shared components, reconciliation."""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import TREND_MAY_END as END
from conftest import TREND_START as START
from conftest import (
    assert_direction_counts,
    assert_payment_partial_offset_empty,
    assert_payment_totals_reconcile,
    assert_trend_rows_refuse_foreign,
    assert_trend_validation,
    by_code,
    entry_codes,
    month_field,
    raises_code,
    read_only,
    seed_payment_trend_hires,
    seed_trend_registry,
)
from kitward.errors import NotFoundError
from kitward.kit_payment_trend import (
    kit_payment_trend,
    kit_payment_trend_report,
    kit_payment_trend_rows,
)
from kitward.store import Store
from trend_seeders import assert_trend_limited, assert_trend_single


@pytest.fixture()
def world(store: Store) -> Store:
    ids = seed_trend_registry(
        store,
        ("NORTH", "SOUTH"),
        ("POWER", "TOOL"),
        ("CUST-1",),
        (
            ("GEN-1", "NORTH", "POWER"),
            ("DRILL-1", "SOUTH", "TOOL"),
            ("SAW-1", "SOUTH", "TOOL"),
            ("OLD-1", "NORTH", "POWER", "retired"),
            ("IDLE-1", "SOUTH", "TOOL"),
        ),
        (
            ("KIT-A", ("GEN-1", "DRILL-1")),
            ("KIT-B", ("SAW-1", "DRILL-1")),
            ("KIT-EMPTY", ()),
            ("KIT-OLD", ("OLD-1",)),
        ),
    )
    customer, gen, drill, saw, _old, idle = (
        ids["CUST-1"],
        ids["GEN-1"],
        ids["DRILL-1"],
        ids["SAW-1"],
        ids["OLD-1"],
        ids["IDLE-1"],
    )

    # The first hire is whole KIT-A and partial KIT-B via the shared
    # drill: each line share lands in full in every kit containing
    # that asset. The saw-only hire is partial KIT-B, never whole;
    # the third hire's asset is un-kitted, beside the kits.
    seed_payment_trend_hires(
        store,
        customer,
        [gen, drill],
        [saw],
        [idle],
        first_payments=(20000, 40000, 60000, 80000),
        refund_cents=10000,
        writeoff_cents=14000,
        deposit_cents=100_000,
    )
    return store


def test_exact_months_trend_and_ranking(world: Store) -> None:
    with read_only(world):
        report = kit_payment_trend_report(world, START, END)
    assert month_field(report["months"], "month") == ["2026-01", "2026-02", "2026-03", "2026-04"]
    assert all(month_field(report["months"], "complete"))
    assert [e["kit_code"] for e in report["kits"]] == ["KIT-B", "KIT-A", "KIT-EMPTY", "KIT-OLD"]
    kits = by_code(report["kits"], "kit_code")

    kit_a = kits["KIT-A"]
    assert kit_a["rank"] == 2
    assert kit_a["components"] == 2
    assert kit_a["component_codes"] == ["DRILL-1", "GEN-1"]
    assert kit_a["empty"] is False
    assert month_field(kit_a["months"], "net_cash_cents") == [20000, 30000, 60000, 80000]
    assert month_field(kit_a["months"], "payments_cents") == [20000, 40000, 60000, 80000]
    assert month_field(kit_a["months"], "refunds_cents") == [0, 10000, 0, 0]
    # Write-off and deposit custody sit beside cash, never inside it.
    assert month_field(kit_a["months"], "writeoff_cents") == [0, 0, 14000, 0]
    assert month_field(kit_a["months"], "deposit_cents") == [100000, 0, 0, 0]
    assert month_field(kit_a["months"], "deposit_refund_cents") == [0, 0, 0, 100000]
    # One incidence per settlement, however many components held.
    assert month_field(kit_a["months"], "settlement_count") == [1, 2, 1, 1]
    assert month_field(kit_a["months"], "whole_settlement_count") == [1, 2, 1, 1]
    assert month_field(kit_a["months"], "partial_settlement_count") == [0, 0, 0, 0]
    assert kit_a["payments_cents"] == 200000
    assert kit_a["refunds_cents"] == 10000
    assert kit_a["net_cash_cents"] == 190000
    assert kit_a["settlement_count"] == 5
    assert kit_a["whole_settlement_count"] == 5
    assert kit_a["partial_settlement_count"] == 0
    assert kit_a["rental_count"] == 1
    assert kit_a["customer_count"] == 1
    assert kit_a["methods"] == {"": 150000, "card": 40000}
    assert kit_a["direction"] == "growing"
    assert kit_a["slope_cents_per_month"] == 21000.0
    assert kit_a["intercept_cents"] == 16000.0
    assert kit_a["mean_monthly_net_cash_cents"] == 47500.0
    assert kit_a["first_half_net_cash_cents"] == 50000
    assert kit_a["second_half_net_cash_cents"] == 140000
    assert kit_a["momentum_cents"] == 90000
    assert kit_a["momentum_percent"] == 180.0
    assert kit_a["peak_month"] == "2026-04"
    assert kit_a["trough_month"] == "2026-01"
    assert kit_a["share_of_attributed_net_cash_percent"] == 49.35
    assert kit_a["refund_rate_percent"] == 5.0
    assert kit_a["net_cash_per_rental_cents"] == 190000.0
    assert kit_a["net_cash_per_settlement_cents"] == 38000.0
    assert kit_a["net_cash_per_component_cents"] == 95000.0
    assert kit_a["reasons"] == ["writeoffs_present"]

    kit_b = kits["KIT-B"]
    assert kit_b["rank"] == 1
    # Drill shares from rental 1 plus the whole saw hire.
    assert month_field(kit_b["months"], "net_cash_cents") == [50000, 45000, 50000, 50000]
    assert kit_b["payments_cents"] == 200000
    assert kit_b["refunds_cents"] == 5000
    assert kit_b["net_cash_cents"] == 195000
    assert kit_b["writeoff_cents"] == 7000
    assert kit_b["deposit_cents"] == 50000
    assert kit_b["deposit_refund_cents"] == 50000
    assert kit_b["settlement_count"] == 9
    assert kit_b["whole_settlement_count"] == 0
    assert kit_b["partial_settlement_count"] == 9
    assert kit_b["rental_count"] == 2
    assert kit_b["methods"] == {"": 175000, "card": 20000}
    assert kit_b["direction"] == "stable"
    assert kit_b["slope_cents_per_month"] == 500.0
    assert kit_b["intercept_cents"] == 48000.0
    assert kit_b["momentum_cents"] == 5000
    assert kit_b["momentum_percent"] == 5.26
    assert kit_b["share_of_attributed_net_cash_percent"] == 50.65
    assert kit_b["refund_rate_percent"] == 2.5
    assert kit_b["net_cash_per_rental_cents"] == 97500.0
    assert kit_b["net_cash_per_settlement_cents"] == 21666.67
    assert kit_b["net_cash_per_component_cents"] == 97500.0
    assert kit_b["reasons"] == ["writeoffs_present", "never_whole"]

    empty = kits["KIT-EMPTY"]
    assert empty["empty"] is True
    assert empty["components"] == 0
    assert empty["net_cash_cents"] == 0
    assert empty["direction"] == "insufficient_data"
    assert empty["peak_month"] is None
    assert empty["net_cash_per_component_cents"] is None
    assert empty["reasons"] == ["no_cash_collected", "empty"]
    old = kits["KIT-OLD"]
    assert old["unrentable_components"] == 1
    assert old["reasons"] == ["no_cash_collected", "unrentable_component"]


def test_fleet_months_and_reconciliation(world: Store) -> None:
    report = kit_payment_trend_report(world, START, END)
    fleet = report["fleet_months"]
    # Kit-attributed: the shared drill's net 95,000 counts in both kits.
    assert month_field(fleet, "net_cash_cents") == [70000, 75000, 110000, 130000]
    assert month_field(fleet, "distinct_net_cash_cents") == [60000, 60000, 80000, 90000]
    assert month_field(fleet, "unkitted_net_cash_cents") == [10001, 0, 0, 0]
    assert month_field(fleet, "unattributed_net_cash_cents") == [0, 7777, 2556, 0]
    assert month_field(fleet, "rental_count") == [2, 2, 2, 2]
    assert month_field(fleet, "active_kit_count") == [2, 2, 2, 2]
    assert fleet[-1]["cumulative_net_cash_cents"] == 385000
    totals = report["totals"]
    assert totals["kit_count"] == 4
    assert totals["active_kit_count"] == 2
    assert totals["empty_kits"] == 1
    assert totals["month_count"] == 4
    assert totals["payments_cents"] == 400000
    assert totals["refunds_cents"] == 15000
    assert totals["net_cash_cents"] == 385000
    assert totals["settlement_count"] == 14
    assert totals["distinct_payments_cents"] == 300000
    assert totals["distinct_refunds_cents"] == 10000
    assert totals["distinct_net_cash_cents"] == 290000
    assert totals["distinct_settlement_count"] == 9
    assert totals["unkitted_net_cash_cents"] == 10001
    assert totals["unattributed_net_cash_cents"] == 10333
    assert totals["window_payments_cents"] == 321111
    assert totals["window_refunds_cents"] == 10777
    assert totals["window_net_cash_cents"] == 310334
    assert totals["window_settlement_count"] == 13
    assert totals["window_rental_count"] == 4
    assert totals["highest_net_cash_kit"] == "KIT-B"
    assert_payment_totals_reconcile(totals, "distinct_", "unkitted_", "unattributed_")
    assert_direction_counts(totals, growing=1, stable=1, declining=0, insufficient_data=2)


def test_filter_limit_single_and_rows(world: Store) -> None:
    kit_a = kit_payment_trend_report(world, START, END, kit_code="KIT-A")
    assert entry_codes(kit_a, "kits", "kit_code") == ["KIT-A"]
    assert kit_a["kits"][0]["rank"] == 2  # fleet rank kept
    assert kit_a["totals"]["net_cash_cents"] == 385000  # totals cover all

    assert_trend_limited(
        kit_payment_trend_report,
        world,
        START,
        END,
        "kits",
        "kit_code",
        ["KIT-B"],
        limit=1,
        count_field="kit_count",
        count=1,
        totals={"net_cash_cents": 385000},
    )

    assert_trend_single(
        kit_payment_trend,
        world,
        "KIT-A",
        START,
        END,
        "kit",
        "kit_code",
        2,
        totals={"net_cash_cents": 385000},
    )
    with raises_code(NotFoundError, "kit_not_found"):
        kit_payment_trend(world, "KIT-NOWHERE", START, END)

    rows = kit_payment_trend_rows(kit_payment_trend_report(world, START, END))
    assert len(rows) == 16
    assert rows[0]["kit_code"] == "KIT-B"
    assert rows[0]["month"] == "2026-01"
    assert rows[0]["net_cash_cents"] == 50000
    assert sum(r["net_cash_cents"] for r in rows) == 385000
    assert_trend_rows_refuse_foreign(kit_payment_trend_rows, "kits", "kit_code", "X")


def test_partial_months_offset_and_empty(world: Store, tmp_path: Path) -> None:
    # January settlements on the 5th fall before the window; February's count.
    empty = assert_payment_partial_offset_empty(
        tmp_path,
        world,
        kit_payment_trend_report,
        START,
        END,
        "kits",
        partial_payments=77777,
        partial_net=67777,
        offset_net=310334,
    )
    assert empty["totals"]["highest_net_cash_kit"] is None


def test_validation(world: Store) -> None:
    assert_trend_validation(
        kit_payment_trend_report,
        world,
        "2026-01-01T00:00:00Z",
        "2026-05-01T00:00:00Z",
        filters={"kit_code": "KIT-NOWHERE"},
    )
