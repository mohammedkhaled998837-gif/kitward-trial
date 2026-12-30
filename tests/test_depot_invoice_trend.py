"""Depot invoice trend: exact invoiced months, tax, split, reconciliation."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from conftest import (
    INVOICE_TREND_MONEY_KEYS,
    OffsetlessTz,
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
    month_field,
    raises_code,
    seed_invoice_trend_hires,
)
from kitward.depot_invoice_trend import (
    depot_invoice_trend,
    depot_invoice_trend_report,
    depot_invoice_trend_rows,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
END = datetime(2026, 5, 1, tzinfo=timezone.utc)


@pytest.fixture()
def world(store: Store) -> Store:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    east = insert_depot(store, "EAST", active=0)
    insert_depot(store, "EMPTY")
    power = insert_category(store, "POWER")
    tool = insert_category(store, "TOOL")
    customer = insert_customer(store, "CUST-1")
    gen1 = insert_asset(store, "GEN-1", north, power)
    gen2 = insert_asset(store, "GEN-2", north, power)
    saw = insert_asset(store, "SAW-1", south, tool)
    old = insert_asset(store, "OLD-1", north, power, status="retired")
    east_asset = insert_asset(store, "OLD-2", east, tool, status="retired")
    insert_asset(store, "IDLE-1", south, tool)

    # NORTH grows 11k -> 44k invoiced, SOUTH declines 44k -> 11k settled,
    # shared January hire inside NORTH, line-less unattributed, end excluded.
    seed_invoice_trend_hires(
        store, (customer, [gen1]), (customer, [saw]), customer, shared=(customer, [old, gen2])
    )
    # Inactive EAST still invoiced once.
    hire_in_month(store, 24, customer, [east_asset], 1)
    insert_charge(store, 24, "other", 777, "2026-01-05T09:00:00Z")
    return store


def test_exact_months_trend_and_ranking(world: Store) -> None:
    before = audit_count(world)
    report = depot_invoice_trend_report(world, START, END, tax_percent=10)
    assert audit_count(world) == before  # read-only
    assert report["tax_percent"] == 10
    assert month_field(report["depots"], "depot_code") == ["NORTH", "SOUTH", "EAST", "EMPTY"]
    depots = by_code(report["depots"], "depot_code")

    north = depots["NORTH"]
    assert north["rank"] == 1 and north["active"] is True
    assert north["registered_asset_count"] == 3
    assert north["invoiced_asset_count"] == 3
    assert north["rental_count"] == 5
    assert month_field(north["months"], "subtotal_cents") == [20001, 20000, 30000, 40000]
    assert month_field(north["months"], "tax_cents") == [2000, 2000, 3000, 4000]
    assert month_field(north["months"], "total_cents") == [22001, 22000, 33000, 44000]
    assert month_field(north["months"], "payments_applied_cents") == [22001, 12000, 33000, 50000]
    assert month_field(north["months"], "balance_due_cents") == [0, 10000, 0, -6000]
    assert month_field(north["months"], "invoice_count") == [3, 1, 1, 1]
    assert month_field(north["months"], "asset_count") == [3, 1, 1, 1]
    assert month_field(north["months"], "cumulative_total_cents") == [22001, 44001, 77001, 121001]
    assert north["subtotal_cents"] == 110001
    assert north["adjustments_cents"] == -1000
    assert north["tax_cents"] == 11000
    assert north["total_cents"] == 121001
    assert north["payments_applied_cents"] == 117001
    assert north["balance_due_cents"] == 4000
    assert north["deposit_held_cents"] == 25001
    assert north["deposit_refunded_cents"] == 11001
    assert north["deposit_remaining_cents"] == 14000
    assert north["invoice_count"] == 6
    assert north["charge_count"] == 8
    assert north["direction"] == "growing"
    assert north["slope_cents_per_month"] == 7699.7
    assert north["momentum_cents"] == 32999
    assert north["momentum_percent"] == 75.0
    assert north["peak_month"] == "2026-04"
    assert north["share_of_scope_total_percent"] == 52.19
    assert north["collection_rate_percent"] == 96.69
    assert north["average_invoice_total_cents"] == 20166.83
    assert north["reasons"] == [
        "invoicing_growing",
        "unpaid_balance",
        "credits_present",
        "custody_remaining",
    ]

    south = depots["SOUTH"]
    assert south["rank"] == 2
    assert month_field(south["months"], "total_cents") == [44000, 33000, 22000, 11000]
    assert south["total_cents"] == 110000
    assert south["balance_due_cents"] == 0
    assert south["direction"] == "declining"
    assert south["slope_cents_per_month"] == -11000.0
    assert south["collection_rate_percent"] == 100.0
    assert south["reasons"] == ["invoicing_declining"]

    east = depots["EAST"]
    assert east["active"] is False
    assert east["total_cents"] == 855
    assert east["direction"] == "insufficient_data"
    assert east["reasons"] == ["single_active_month", "unpaid_balance", "inactive_depot_invoices"]
    empty = depots["EMPTY"]
    assert empty["total_cents"] == 0
    assert empty["peak_month"] is None
    assert empty["average_invoice_total_cents"] is None
    assert empty["reasons"] == ["no_invoices"]


def test_fleet_months_and_reconciliation(world: Store) -> None:
    report = depot_invoice_trend_report(world, START, END, tax_percent=10)
    fleet = report["fleet_months"]
    assert month_field(fleet, "total_cents") == [66856, 55000, 55000, 55000]
    assert month_field(fleet, "unattributed_total_cents") == [0, 8555, 0, 0]
    assert month_field(fleet, "rental_count") == [4, 2, 2, 2]
    assert month_field(fleet, "active_depot_count") == [3, 2, 2, 2]
    totals = report["totals"]
    assert totals["depot_count"] == 4
    assert totals["active_depot_count"] == 3
    assert totals["top_depot"] == "NORTH"
    assert totals["subtotal_cents"] == 210778
    assert totals["tax_cents"] == 21078
    assert totals["total_cents"] == 231856
    assert totals["payments_applied_cents"] == 227001
    assert totals["balance_due_cents"] == 4855
    assert totals["deposit_held_cents"] == 25001
    assert totals["deposit_refunded_cents"] == 11001
    assert totals["deposit_remaining_cents"] == 14000
    assert totals["invoice_count"] == 11  # line incidences
    assert totals["window_invoice_count"] == 11  # rentals, line-less included
    assert totals["still_out_rental_count"] == 0
    assert totals["unattributed_subtotal_cents"] == 7777
    assert totals["unattributed_tax_cents"] == 778
    assert totals["unattributed_total_cents"] == 8555
    assert totals["out_of_scope_total_cents"] == 0
    assert totals["window_subtotal_cents"] == 218555
    assert totals["window_tax_cents"] == 21856
    assert totals["window_total_cents"] == 240411
    assert totals["window_balance_due_cents"] == 4855
    assert_payment_totals_reconcile(
        totals, "", "unattributed_", "out_of_scope_", keys=INVOICE_TREND_MONEY_KEYS
    )
    assert totals["direction_counts"] == {
        "growing": 1,
        "stable": 0,
        "declining": 1,
        "insufficient_data": 2,
    }
    untaxed = depot_invoice_trend_report(world, START, END)
    assert untaxed["totals"]["tax_cents"] == 0
    assert untaxed["totals"]["total_cents"] == 210778


def test_filters_limit_single_and_rows(world: Store) -> None:
    power = depot_invoice_trend_report(world, START, END, tax_percent=10, category_code="POWER")
    depots = by_code(power["depots"], "depot_code")
    assert depots["NORTH"]["total_cents"] == 121001  # all its lines are POWER
    assert depots["SOUTH"]["invoice_count"] == 0  # TOOL lines out of scope
    assert depots["EAST"]["invoice_count"] == 0
    totals = power["totals"]
    assert totals["total_cents"] == 121001
    assert totals["out_of_scope_total_cents"] == 110855
    assert (
        totals["total_cents"]
        + totals["unattributed_total_cents"]
        + totals["out_of_scope_total_cents"]
        == totals["window_total_cents"]
        == 240411
    )

    only = depot_invoice_trend_report(world, START, END, tax_percent=10, depot_code="SOUTH")
    assert [e["depot_code"] for e in only["depots"]] == ["SOUTH"]
    assert only["depots"][0]["rank"] == 2  # fleet rank kept
    assert only["totals"]["total_cents"] == 231856  # totals cover the fleet

    limited = depot_invoice_trend_report(world, START, END, tax_percent=10, limit=1)
    assert [e["depot_code"] for e in limited["depots"]] == ["NORTH"]
    assert limited["truncated"] is True
    assert limited["totals"]["total_cents"] == 231856

    single = depot_invoice_trend(world, "SOUTH", START, END, tax_percent=10)
    assert single["depot"]["depot_code"] == "SOUTH"
    assert single["depot"]["rank"] == 2
    assert single["tax_percent"] == 10
    assert single["totals"]["top_depot"] == "NORTH"
    with raises_code(NotFoundError, "depot_not_found"):
        depot_invoice_trend(world, "NOWHERE", START, END)
    with raises_code(NotFoundError, "depot_not_found"):
        depot_invoice_trend_report(world, START, END, depot_code="NOWHERE")
    with raises_code(NotFoundError, "category_not_found"):
        depot_invoice_trend_report(world, START, END, category_code="NOWHERE")

    rows = depot_invoice_trend_rows(depot_invoice_trend_report(world, START, END, tax_percent=10))
    assert len(rows) == 16
    assert rows[0]["depot_code"] == "NORTH"
    assert rows[0]["month"] == "2026-01"
    assert rows[0]["total_cents"] == 22001
    assert sum(r["total_cents"] for r in rows) == 231856
    assert sum(r["balance_due_cents"] for r in rows) == 4855
    with raises_code(ValidationError, "bad_report"):
        depot_invoice_trend_rows({"depots": [{"depot_code": "X"}]})
    with raises_code(ValidationError, "bad_report"):
        depot_invoice_trend_rows({})


def test_partial_months_offset_empty_and_credit(tmp_path: Path, world: Store) -> None:
    partial = depot_invoice_trend_report(
        world, "2026-01-15T00:00:00Z", "2026-02-15T00:00:00Z", tax_percent=10
    )
    assert month_field(partial["months"], "complete") == [False, False]
    # January returns on the 10th fall before the window; February's count.
    assert partial["totals"]["window_total_cents"] == 63555
    assert partial["totals"]["window_invoice_count"] == 3
    offset = depot_invoice_trend_report(
        world, "2026-01-01T02:00:00+02:00", "2026-05-01T02:00:00+02:00", tax_percent=10
    )
    assert offset["totals"]["window_total_cents"] == 240411

    empty = empty_trend_report(tmp_path, depot_invoice_trend_report, START, END, tax_percent=10)
    assert empty["depots"] == []
    assert empty["totals"]["top_depot"] is None
    assert empty["totals"]["total_cents"] == 0
    # A credit-only hire owes no tax and is owed no tax credit.
    entry = credit_only_invoice_entry(tmp_path, depot_invoice_trend_report, START, END, "depots")
    assert entry["subtotal_cents"] == -5000
    assert entry["tax_cents"] == 0
    assert entry["total_cents"] == -5000
    assert entry["balance_due_cents"] == -5000
    assert entry["reasons"] == ["single_active_month", "overpaid", "credits_present"]


def test_validation(world: Store) -> None:
    assert_invoice_trend_validation(depot_invoice_trend_report, world, START, END)
    with raises_code(ValidationError, "bad_time"):
        depot_invoice_trend_report(world, datetime(2026, 1, 1, tzinfo=OffsetlessTz()), END)
    with raises_code(ValidationError, "blank"):
        depot_invoice_trend_report(world, START, END, depot_code="  ")
