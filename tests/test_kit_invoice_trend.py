"""Kit invoice trend: exact invoiced months, tax, attribution, reconciliation."""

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
    hire_in_month,
    insert_asset,
    insert_category,
    insert_charge,
    insert_customer,
    insert_depot,
    insert_kit,
    insert_payment,
    month_field,
    raises_code,
    seed_monthly_invoice_hires,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.kit_invoice_trend import (
    kit_invoice_trend,
    kit_invoice_trend_report,
    kit_invoice_trend_rows,
)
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
    gen = insert_asset(store, "GEN-1", north, power)
    drill = insert_asset(store, "DRILL-1", north, power)
    saw = insert_asset(store, "SAW-1", south, tool, status="retired")
    loose = insert_asset(store, "LOOSE-1", south, tool)
    insert_kit(store, "POWER-KIT", [gen, drill])
    insert_kit(store, "GEN-KIT", [gen])
    insert_kit(store, "SAW-KIT", [saw])
    insert_kit(store, "EMPTY-KIT", [])

    # Whole POWER-KIT hires: totals grow 22k -> 88k at 10% tax, April short.
    seed_monthly_invoice_hires(
        store,
        customer,
        [gen, drill],
        1,
        (20000, 40000, 60000, 80000),
        held=10000,
        shortfall=4000,
    )
    insert_payment(store, customer, 1, "refund", 5000, "2026-01-12T09:00:00Z", "deposit refund")

    # Partial January hire of GEN-1 alone: odd cents, custody returned.
    hire_in_month(store, 11, customer, [gen], 1, held=4001)
    insert_charge(store, 11, "rental", 10001, "2026-01-05T09:00:00Z")
    insert_payment(store, customer, 11, "payment", 11001, "2026-01-11T09:00:00Z")
    insert_payment(store, customer, 11, "refund", 4001, "2026-01-12T09:00:00Z", "Deposit Refund")

    # SAW-KIT: totals decline 44k -> 11k, settled in full.
    seed_monthly_invoice_hires(store, customer, [saw], 21, (40000, 30000, 20000, 10000))

    # Unkitted asset and a line-less rental, both February.
    hire_in_month(store, 31, customer, [loose], 2)
    insert_charge(store, 31, "rental", 7777, "2026-02-05T09:00:00Z")
    insert_payment(store, customer, 31, "payment", 8555, "2026-02-11T09:00:00Z")
    hire_in_month(store, 32, customer, [], 2, held=500)
    insert_charge(store, 32, "rental", 1000, "2026-02-05T09:00:00Z")
    insert_payment(store, customer, 32, "payment", 1100, "2026-02-11T09:00:00Z")
    insert_payment(store, customer, 32, "refund", 500, "2026-02-12T09:00:00Z", "deposit refund")

    # Returned at the window end: excluded.
    hire_in_month(store, 41, customer, [gen, drill], 5)
    insert_charge(store, 41, "rental", 999999, "2026-04-05T09:00:00Z")
    return store


def test_exact_months_trend_and_ranking(world: Store) -> None:
    before = audit_count(world)
    report = kit_invoice_trend_report(world, START, END, tax_percent=10)
    assert audit_count(world) == before  # read-only
    assert report["tax_percent"] == 10
    assert month_field(report["kits"], "kit_code") == [
        "POWER-KIT",
        "GEN-KIT",
        "SAW-KIT",
        "EMPTY-KIT",
    ]
    kits = by_code(report["kits"], "kit_code")

    power = kits["POWER-KIT"]
    assert power["rank"] == 1
    assert power["components"] == 2
    assert power["component_codes"] == ["DRILL-1", "GEN-1"]
    assert month_field(power["months"], "subtotal_cents") == [30001, 40000, 60000, 80000]
    assert month_field(power["months"], "tax_cents") == [3000, 4000, 6000, 8000]
    assert month_field(power["months"], "total_cents") == [33001, 44000, 66000, 88000]
    assert month_field(power["months"], "balance_due_cents") == [0, 0, 0, 4000]
    assert month_field(power["months"], "invoice_count") == [3, 2, 2, 2]
    assert month_field(power["months"], "whole_invoice_count") == [1, 1, 1, 1]
    assert month_field(power["months"], "partial_invoice_count") == [1, 0, 0, 0]
    assert month_field(power["months"], "cumulative_total_cents") == [
        33001,
        77001,
        143001,
        231001,
    ]
    assert power["subtotal_cents"] == 210001
    assert power["tax_cents"] == 21000
    assert power["total_cents"] == 231001
    assert power["balance_due_cents"] == 4000
    assert power["deposit_held_cents"] == 44001
    assert power["deposit_refunded_cents"] == 9001
    assert power["deposit_remaining_cents"] == 35000
    assert power["invoice_count"] == 9  # component incidences
    assert power["whole_invoice_count"] == 4
    assert power["partial_invoice_count"] == 1
    assert power["rental_count"] == 5
    assert power["direction"] == "growing"
    assert power["slope_cents_per_month"] == 18699.7
    assert power["share_of_attributed_total_percent"] == 50.0
    assert power["collection_rate_percent"] == 98.27
    assert power["reasons"] == ["invoicing_growing", "unpaid_balance", "custody_remaining"]

    gen = kits["GEN-KIT"]
    assert gen["rank"] == 2
    assert month_field(gen["months"], "total_cents") == [22001, 22000, 33000, 44000]
    assert gen["total_cents"] == 121001
    assert gen["balance_due_cents"] == 2000
    assert gen["deposit_held_cents"] == 24001
    assert gen["deposit_refunded_cents"] == 6501
    assert gen["deposit_remaining_cents"] == 17500
    assert gen["whole_invoice_count"] == 5
    assert gen["partial_invoice_count"] == 0
    assert gen["direction"] == "growing"
    assert gen["slope_cents_per_month"] == 7699.7

    saw = kits["SAW-KIT"]
    assert saw["rank"] == 3
    assert month_field(saw["months"], "total_cents") == [44000, 33000, 22000, 11000]
    assert saw["total_cents"] == 110000
    assert saw["balance_due_cents"] == 0
    assert saw["direction"] == "declining"
    assert saw["slope_cents_per_month"] == -11000.0
    assert saw["unrentable_components"] == 1
    assert saw["reasons"] == ["invoicing_declining", "unrentable_component"]

    empty = kits["EMPTY-KIT"]
    assert empty["total_cents"] == 0
    assert empty["empty"] is True
    assert empty["peak_month"] is None
    assert empty["average_invoice_total_cents"] is None
    assert empty["reasons"] == ["no_invoices", "empty"]


def test_fleet_months_and_reconciliation(world: Store) -> None:
    report = kit_invoice_trend_report(world, START, END, tax_percent=10)
    fleet = report["fleet_months"]
    assert month_field(fleet, "total_cents") == [99002, 99000, 121000, 143000]
    assert month_field(fleet, "distinct_total_cents") == [77001, 77000, 88000, 99000]
    assert month_field(fleet, "unkitted_total_cents") == [0, 8555, 0, 0]
    assert month_field(fleet, "unattributed_total_cents") == [0, 1100, 0, 0]
    assert month_field(fleet, "active_kit_count") == [3, 3, 3, 3]
    totals = report["totals"]
    assert totals["kit_count"] == 4
    assert totals["active_kit_count"] == 3
    assert totals["empty_kits"] == 1
    assert totals["total_cents"] == 462002
    assert totals["distinct_total_cents"] == 341001
    assert totals["unkitted_total_cents"] == 8555
    assert totals["unattributed_total_cents"] == 1100
    assert totals["window_total_cents"] == 350656
    assert totals["window_invoice_count"] == 11
    assert totals["still_out_rental_count"] == 0
    assert_payment_totals_reconcile(
        totals, "distinct_", "unkitted_", "unattributed_", keys=INVOICE_TREND_MONEY_KEYS
    )
    assert totals["direction_counts"] == {
        "growing": 2,
        "stable": 0,
        "declining": 1,
        "insufficient_data": 1,
    }
    untaxed = kit_invoice_trend_report(world, START, END)
    assert untaxed["totals"]["tax_cents"] == 0
    assert untaxed["totals"]["window_total_cents"] == 318778


def test_filter_limit_single_and_rows(world: Store) -> None:
    filtered = kit_invoice_trend_report(world, START, END, tax_percent=10, kit_code="SAW-KIT")
    assert month_field(filtered["kits"], "kit_code") == ["SAW-KIT"]
    assert filtered["kits"][0]["rank"] == 3  # fleet rank kept
    assert filtered["totals"]["total_cents"] == 462002  # totals cover every kit
    with raises_code(NotFoundError, "kit_not_found"):
        kit_invoice_trend_report(world, START, END, kit_code="NOPE-KIT")

    limited = kit_invoice_trend_report(world, START, END, tax_percent=10, limit=2)
    assert month_field(limited["kits"], "kit_code") == ["POWER-KIT", "GEN-KIT"]
    assert limited["truncated"] is True
    assert limited["totals"]["total_cents"] == 462002

    single = kit_invoice_trend(world, "GEN-KIT", START, END, tax_percent=10)
    assert single["kit"]["kit_code"] == "GEN-KIT"
    assert single["kit"]["rank"] == 2
    assert single["tax_percent"] == 10

    rows = kit_invoice_trend_rows(kit_invoice_trend_report(world, START, END, tax_percent=10))
    assert len(rows) == 16
    assert rows[0]["kit_code"] == "POWER-KIT"
    assert rows[0]["month"] == "2026-01"
    assert rows[0]["total_cents"] == 33001
    assert sum(r["total_cents"] for r in rows) == 462002
    assert sum(r["balance_due_cents"] for r in rows) == 6000
    with raises_code(ValidationError, "bad_report"):
        kit_invoice_trend_rows({"kits": [{"kit_code": "X"}]})
    with raises_code(ValidationError, "bad_report"):
        kit_invoice_trend_rows({})


def test_partial_months_offset_empty_and_credit(tmp_path: Path, world: Store) -> None:
    partial = kit_invoice_trend_report(
        world, "2026-01-15T00:00:00Z", "2026-02-15T00:00:00Z", tax_percent=10
    )
    assert month_field(partial["months"], "complete") == [False, False]
    # January returns on the 10th fall before the window; February's count.
    assert partial["totals"]["window_total_cents"] == 86655
    assert partial["totals"]["window_invoice_count"] == 4
    offset = kit_invoice_trend_report(
        world, "2026-01-01T02:00:00+02:00", "2026-05-01T02:00:00+02:00", tax_percent=10
    )
    assert offset["totals"]["window_total_cents"] == 350656

    empty = empty_trend_report(tmp_path, kit_invoice_trend_report, START, END, tax_percent=10)
    assert empty["kits"] == []
    assert empty["totals"]["total_cents"] == 0
    # A credit-only hire owes no tax and is owed no tax credit.
    entry = credit_only_invoice_entry(
        tmp_path, kit_invoice_trend_report, START, END, "kits", kit_code="GEN-KIT"
    )
    assert entry["subtotal_cents"] == -5000
    assert entry["tax_cents"] == 0
    assert entry["total_cents"] == -5000
    assert entry["balance_due_cents"] == -5000
    assert entry["reasons"] == ["single_active_month", "overpaid", "credits_present"]


def test_validation(world: Store) -> None:
    assert_invoice_trend_validation(kit_invoice_trend_report, world, START, END)
