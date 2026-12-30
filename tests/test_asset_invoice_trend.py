"""Asset invoice trend: exact invoiced months, tax, split, reconciliation."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from conftest import (
    INVOICE_TREND_MONEY_KEYS,
    assert_invoice_trend_validation,
    assert_payment_totals_reconcile,
    audit_count,
    by_code,
    credit_only_invoice_entry,
    empty_trend_report,
    insert_asset,
    insert_category,
    insert_customer,
    insert_depot,
    month_field,
    raises_code,
    seed_invoice_trend_hires,
)
from kitward.asset_invoice_trend import (
    asset_invoice_trend,
    asset_invoice_trend_report,
    asset_invoice_trend_rows,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
END = datetime(2026, 5, 1, tzinfo=timezone.utc)


@pytest.fixture()
def world(store: Store) -> Store:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    tool = insert_category(store, "TOOL")
    customer = insert_customer(store, "CUST-1")
    gen1 = insert_asset(store, "GEN-1", north, power)
    gen2 = insert_asset(store, "GEN-2", north, power)
    saw = insert_asset(store, "SAW-1", south, tool)
    old = insert_asset(store, "OLD-1", north, power, status="retired")
    insert_asset(store, "IDLE-1", south, tool)

    # GEN-1 grows, SAW-1 declines; shared hire: GEN-2 takes each odd cent.
    seed_invoice_trend_hires(
        store, (customer, [gen1]), (customer, [saw]), customer, shared=(customer, [old, gen2])
    )
    return store


def test_exact_months_trend_and_ranking(world: Store) -> None:
    before = audit_count(world)
    report = asset_invoice_trend_report(world, START, END, tax_percent=10)
    assert audit_count(world) == before  # read-only
    assert report["tax_percent"] == 10
    assert month_field(report["assets"], "asset_code") == [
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
    assert gen["reasons"] == [
        "invoicing_growing",
        "unpaid_balance",
        "credits_present",
        "custody_remaining",
    ]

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
        totals,
        "",
        "unattributed_",
        "out_of_scope_",
        keys=INVOICE_TREND_MONEY_KEYS,
    )
    assert totals["direction_counts"] == {
        "growing": 1,
        "stable": 0,
        "declining": 1,
        "insufficient_data": 3,
    }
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

    limited = asset_invoice_trend_report(world, START, END, tax_percent=10, limit=2)
    assert month_field(limited["assets"], "asset_code") == ["GEN-1", "SAW-1"]
    assert limited["truncated"] is True
    assert limited["totals"]["total_cents"] == 231001  # totals cover all

    single = asset_invoice_trend(world, "SAW-1", START, END, tax_percent=10)
    assert single["asset"]["asset_code"] == "SAW-1"
    assert single["asset"]["rank"] == 2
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
    with raises_code(ValidationError, "bad_report"):
        asset_invoice_trend_rows({"assets": [{"asset_code": "X"}]})
    with raises_code(ValidationError, "bad_report"):
        asset_invoice_trend_rows({})


def test_partial_months_offset_empty_and_credit(tmp_path: Path, world: Store) -> None:
    partial = asset_invoice_trend_report(
        world, "2026-01-15T00:00:00Z", "2026-02-15T00:00:00Z", tax_percent=10
    )
    assert month_field(partial["months"], "complete") == [False, False]
    # January returns on the 10th fall before the window; February's count.
    assert partial["totals"]["window_total_cents"] == 63555
    assert partial["totals"]["window_invoice_count"] == 3
    offset = asset_invoice_trend_report(
        world, "2026-01-01T02:00:00+02:00", "2026-05-01T02:00:00+02:00", tax_percent=10
    )
    assert offset["totals"]["window_total_cents"] == 239556

    empty = empty_trend_report(tmp_path, asset_invoice_trend_report, START, END, tax_percent=10)
    assert empty["assets"] == [] and empty["totals"]["total_cents"] == 0
    # A credit-only hire owes no tax and is owed no tax credit.
    entry = credit_only_invoice_entry(tmp_path, asset_invoice_trend_report, START, END, "assets")
    assert entry["subtotal_cents"] == -5000
    assert entry["tax_cents"] == 0
    assert entry["total_cents"] == -5000
    assert entry["balance_due_cents"] == -5000
    assert entry["reasons"] == ["single_active_month", "overpaid", "credits_present"]


def test_validation(world: Store) -> None:
    assert_invoice_trend_validation(asset_invoice_trend_report, world, START, END)
    with raises_code(NotFoundError, "depot_not_found"):
        asset_invoice_trend_report(world, START, END, depot_code="EAST")
    with raises_code(NotFoundError, "category_not_found"):
        asset_invoice_trend_report(world, START, END, category_code="HEAVY")
