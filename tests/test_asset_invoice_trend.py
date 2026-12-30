"""Asset invoice trend: exact invoiced months, tax, split, reconciliation."""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import (
    INVOICE_TREND_MONEY_KEYS,
    assert_direction_counts,
    assert_fields,
    assert_invoice_partial_offset_empty_credit,
    assert_invoice_trend_validation,
    assert_payment_totals_reconcile,
    assert_trend_rows_refuse_foreign,
    by_code,
    entry_codes,
    month_field,
    raises_code,
    read_only,
    seed_asset_trend_registry,
    seed_invoice_trend_hires,
)
from conftest import TREND_MAY_END as END
from conftest import TREND_START as START
from kitward.asset_invoice_trend import (
    asset_invoice_trend,
    asset_invoice_trend_report,
    asset_invoice_trend_rows,
)
from kitward.errors import NotFoundError
from kitward.store import Store
from trend_seeders import assert_trend_limited, assert_trend_single


@pytest.fixture()
def world(store: Store) -> Store:
    customer, gen1, gen2, saw, old, _idle = seed_asset_trend_registry(store)

    # GEN-1 grows, SAW-1 declines; shared hire: GEN-2 takes each odd cent.
    seed_invoice_trend_hires(
        store, (customer, [gen1]), (customer, [saw]), customer, shared=(customer, [old, gen2])
    )
    return store


def test_exact_months_trend_and_ranking(world: Store) -> None:
    with read_only(world):
        report = asset_invoice_trend_report(world, START, END, tax_percent=10)
    assert report["tax_percent"] == 10
    assert entry_codes(report, "assets", "asset_code") == [
        "GEN-1",
        "SAW-1",
        "GEN-2",
        "OLD-1",
        "IDLE-1",
    ]
    assets = by_code(report["assets"], "asset_code")

    gen = assets["GEN-1"]
    assert gen["rank"] == 1  # total ties SAW-1; balance due breaks it
    assert month_field(gen["months"], "subtotal_cents") == [10000, 20000, 30000, 40000]
    assert month_field(gen["months"], "tax_cents") == [1000, 2000, 3000, 4000]
    assert month_field(gen["months"], "total_cents") == [11000, 22000, 33000, 44000]
    assert month_field(gen["months"], "payments_applied_cents") == [11000, 12000, 33000, 50000]
    assert month_field(gen["months"], "balance_due_cents") == [0, 10000, 0, -6000]
    assert month_field(gen["months"], "invoice_count") == [1, 1, 1, 1]
    assert month_field(gen["months"], "cumulative_total_cents") == [11000, 33000, 66000, 110000]
    assert month_field(gen["months"], "change_percent") == [None, 100.0, 50.0, 33.33]
    assert gen["months"][1]["collection_rate_percent"] == 54.55
    assert gen["months"][0]["share_of_scope_total_percent"] == 16.67
    assert gen["subtotal_cents"] == 100000
    assert gen["adjustments_cents"] == -1000
    assert gen["tax_cents"] == 10000
    assert gen["total_cents"] == 110000
    assert gen["payments_applied_cents"] == 106000
    assert gen["balance_due_cents"] == 4000
    assert gen["deposit_held_cents"] == 21000
    assert gen["deposit_refunded_cents"] == 7000
    assert gen["deposit_remaining_cents"] == 14000
    assert gen["invoice_count"] == 4
    assert gen["charge_count"] == 6
    assert gen["direction"] == "growing"
    assert gen["slope_cents_per_month"] == 11000.0
    assert gen["momentum_cents"] == 44000
    assert gen["momentum_percent"] == 133.33
    assert gen["peak_month"] == "2026-04"
    assert gen["share_of_scope_total_percent"] == 47.62
    assert gen["collection_rate_percent"] == 96.36
    assert gen["average_invoice_total_cents"] == 27500.0
    assert_fields(
        gen, reasons=["invoicing_growing", "unpaid_balance", "credits_present", "custody_remaining"]
    )

    saw = assets["SAW-1"]
    assert saw["rank"] == 2
    assert month_field(saw["months"], "total_cents") == [44000, 33000, 22000, 11000]
    assert saw["total_cents"] == 110000
    assert saw["balance_due_cents"] == 0
    assert saw["direction"] == "declining"
    assert saw["slope_cents_per_month"] == -11000.0
    assert saw["collection_rate_percent"] == 100.0
    assert saw["reasons"] == ["invoicing_declining"]

    gen2 = assets["GEN-2"]
    assert gen2["subtotal_cents"] == 5001  # odd cent, first line
    assert gen2["tax_cents"] == 500
    assert gen2["total_cents"] == 5501
    assert gen2["balance_due_cents"] == 0
    assert gen2["deposit_held_cents"] == 2001
    assert gen2["deposit_remaining_cents"] == 0
    assert gen2["direction"] == "insufficient_data"
    assert gen2["reasons"] == ["single_active_month"]
    old = assets["OLD-1"]
    assert old["total_cents"] == 5500
    assert old["reasons"] == ["single_active_month", "invoices_after_retirement"]
    idle = assets["IDLE-1"]
    assert idle["total_cents"] == 0
    assert idle["peak_month"] is None
    assert idle["average_invoice_total_cents"] is None
    assert idle["reasons"] == ["no_invoices"]


def test_fleet_months_and_reconciliation(world: Store) -> None:
    report = asset_invoice_trend_report(world, START, END, tax_percent=10)
    fleet = report["fleet_months"]
    assert month_field(fleet, "total_cents") == [66001, 55000, 55000, 55000]
    assert month_field(fleet, "unattributed_total_cents") == [0, 8555, 0, 0]
    assert month_field(fleet, "rental_count") == [3, 2, 2, 2]
    assert month_field(fleet, "active_asset_count") == [4, 2, 2, 2]
    totals = report["totals"]
    assert totals["asset_count"] == 5
    assert totals["active_asset_count"] == 4
    assert totals["subtotal_cents"] == 210001
    assert totals["tax_cents"] == 21000
    assert totals["total_cents"] == 231001
    assert totals["payments_applied_cents"] == 227001
    assert totals["balance_due_cents"] == 4000
    assert totals["deposit_held_cents"] == 25001
    assert totals["deposit_refunded_cents"] == 11001
    assert totals["deposit_remaining_cents"] == 14000
    assert totals["invoice_count"] == 10  # asset incidences
    assert totals["window_invoice_count"] == 10  # rentals, line-less included
    assert totals["still_out_rental_count"] == 0
    assert totals["unattributed_subtotal_cents"] == 7777
    assert totals["unattributed_tax_cents"] == 778
    assert totals["unattributed_total_cents"] == 8555
    assert totals["out_of_scope_total_cents"] == 0
    assert totals["window_subtotal_cents"] == 217778
    assert totals["window_tax_cents"] == 21778
    assert totals["window_total_cents"] == 239556
    assert totals["window_balance_due_cents"] == 4000
    assert_payment_totals_reconcile(
        totals, "", "unattributed_", "out_of_scope_", keys=INVOICE_TREND_MONEY_KEYS
    )
    assert_direction_counts(totals, growing=1, stable=0, declining=1, insufficient_data=3)
    # Zero tax: totals are subtotals.
    untaxed = asset_invoice_trend_report(world, START, END)
    assert untaxed["totals"]["tax_cents"] == 0
    assert untaxed["totals"]["total_cents"] == 210001


def test_filters_limit_single_and_rows(world: Store) -> None:
    north = asset_invoice_trend_report(world, START, END, tax_percent=10, depot_code="NORTH")
    assert month_field(north["assets"], "asset_code") == ["GEN-1", "GEN-2", "OLD-1"]
    totals = north["totals"]
    assert totals["total_cents"] == 121001
    assert totals["out_of_scope_total_cents"] == 110000
    assert (
        totals["total_cents"]
        + totals["unattributed_total_cents"]
        + totals["out_of_scope_total_cents"]
        == totals["window_total_cents"]
        == 239556
    )
    tool = asset_invoice_trend_report(world, START, END, tax_percent=10, category_code="TOOL")
    assert month_field(tool["assets"], "asset_code") == ["SAW-1", "IDLE-1"]
    assert tool["totals"]["total_cents"] == 110000

    assert_trend_limited(
        asset_invoice_trend_report,
        world,
        START,
        END,
        "assets",
        "asset_code",
        ["GEN-1", "SAW-1"],
        tax_percent=10,
        limit=2,
        totals={"total_cents": 231001},
    )

    single = assert_trend_single(
        asset_invoice_trend, world, "SAW-1", START, END, "asset", "asset_code", 2, tax_percent=10
    )
    assert single["tax_percent"] == 10
    with raises_code(NotFoundError, "asset_not_found"):
        asset_invoice_trend(world, "NOPE-1", START, END)

    rows = asset_invoice_trend_rows(asset_invoice_trend_report(world, START, END, tax_percent=10))
    assert len(rows) == 20
    assert rows[0]["asset_code"] == "GEN-1"
    assert rows[0]["month"] == "2026-01"
    assert rows[0]["total_cents"] == 11000
    assert sum(r["total_cents"] for r in rows) == 231001
    assert sum(r["balance_due_cents"] for r in rows) == 4000
    assert_trend_rows_refuse_foreign(asset_invoice_trend_rows, "assets", "asset_code", "X")


def test_partial_months_offset_empty_and_credit(tmp_path: Path, world: Store) -> None:
    # January returns on the 10th fall before the window; February's count.
    assert_invoice_partial_offset_empty_credit(
        tmp_path,
        world,
        asset_invoice_trend_report,
        START,
        END,
        "assets",
        partial_total=63555,
        partial_count=3,
        offset_total=239556,
    )


def test_validation(world: Store) -> None:
    assert_invoice_trend_validation(
        asset_invoice_trend_report,
        world,
        START,
        END,
        filters={"depot_code": "EAST", "category_code": "HEAVY"},
    )
