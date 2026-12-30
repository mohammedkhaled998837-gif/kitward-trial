"""Customer invoice trend: exact invoiced months, tax, filters, reconciliation."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from conftest import (
    assert_invoice_trend_validation,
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
from kitward.customer_invoice_trend import (
    customer_invoice_trend,
    customer_invoice_trend_report,
    customer_invoice_trend_rows,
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
    alpha = insert_customer(store, "ALPHA", credit_limit_cents=50000)
    beta = insert_customer(store, "BETA")
    gamma = insert_customer(store, "GAMMA", blocked=1)
    insert_customer(store, "EMPTY")
    gen = insert_asset(store, "GEN-1", north, power)
    saw = insert_asset(store, "SAW-1", south, tool)

    # ALPHA grows, BETA declines; blocked GAMMA's line-less invoice is whole.
    seed_invoice_trend_hires(store, (alpha, [gen]), (beta, [saw]), gamma)
    return store


def test_exact_months_trend_and_ranking(world: Store) -> None:
    before = audit_count(world)
    report = customer_invoice_trend_report(world, START, END, tax_percent=10)
    assert audit_count(world) == before  # read-only
    assert report["tax_percent"] == 10
    assert month_field(report["customers"], "customer_code") == [
        "ALPHA",
        "BETA",
        "GAMMA",
        "EMPTY",
    ]
    customers = by_code(report["customers"], "customer_code")

    alpha = customers["ALPHA"]
    assert alpha["rank"] == 1  # total ties BETA; balance due breaks it
    assert alpha["blocked"] is False
    assert alpha["credit_limit_cents"] == 50000
    assert month_field(alpha["months"], "subtotal_cents") == [10000, 20000, 30000, 40000]
    assert month_field(alpha["months"], "tax_cents") == [1000, 2000, 3000, 4000]
    assert month_field(alpha["months"], "total_cents") == [11000, 22000, 33000, 44000]
    assert month_field(alpha["months"], "payments_applied_cents") == [11000, 12000, 33000, 50000]
    assert month_field(alpha["months"], "balance_due_cents") == [0, 10000, 0, -6000]
    assert month_field(alpha["months"], "invoice_count") == [1, 1, 1, 1]
    assert month_field(alpha["months"], "asset_count") == [1, 1, 1, 1]
    assert month_field(alpha["months"], "cumulative_total_cents") == [11000, 33000, 66000, 110000]
    assert month_field(alpha["months"], "change_percent") == [None, 100.0, 50.0, 33.33]
    assert alpha["months"][1]["collection_rate_percent"] == 54.55
    assert alpha["months"][0]["share_of_scope_total_percent"] == 20.0
    assert alpha["subtotal_cents"] == 100000
    assert alpha["adjustments_cents"] == -1000
    assert alpha["tax_cents"] == 10000
    assert alpha["total_cents"] == 110000
    assert alpha["payments_applied_cents"] == 106000
    assert alpha["balance_due_cents"] == 4000
    assert alpha["deposit_held_cents"] == 21000
    assert alpha["deposit_refunded_cents"] == 7000
    assert alpha["deposit_remaining_cents"] == 14000
    assert alpha["invoice_count"] == 4
    assert alpha["charge_count"] == 6
    assert alpha["rental_count"] == 4
    assert alpha["direction"] == "growing"
    assert alpha["slope_cents_per_month"] == 11000.0
    assert alpha["momentum_cents"] == 44000
    assert alpha["momentum_percent"] == 133.33
    assert alpha["peak_month"] == "2026-04"
    assert alpha["share_of_scope_total_percent"] == 48.13
    assert alpha["collection_rate_percent"] == 96.36
    assert alpha["average_invoice_total_cents"] == 27500.0
    assert alpha["reasons"] == [
        "invoicing_growing",
        "unpaid_balance",
        "credits_present",
        "custody_remaining",
    ]

    beta = customers["BETA"]
    assert beta["rank"] == 2
    assert month_field(beta["months"], "total_cents") == [44000, 33000, 22000, 11000]
    assert beta["total_cents"] == 110000
    assert beta["balance_due_cents"] == 0
    assert beta["direction"] == "declining"
    assert beta["slope_cents_per_month"] == -11000.0
    assert beta["collection_rate_percent"] == 100.0
    assert beta["reasons"] == ["invoicing_declining"]

    gamma = customers["GAMMA"]
    assert gamma["blocked"] is True
    assert gamma["total_cents"] == 8555
    assert gamma["balance_due_cents"] == 0
    assert gamma["direction"] == "insufficient_data"
    assert gamma["reasons"] == ["single_active_month", "blocked_customer"]
    empty = customers["EMPTY"]
    assert empty["total_cents"] == 0
    assert empty["peak_month"] is None
    assert empty["average_invoice_total_cents"] is None
    assert empty["reasons"] == ["no_invoices"]


def test_fleet_months_and_reconciliation(world: Store) -> None:
    report = customer_invoice_trend_report(world, START, END, tax_percent=10)
    fleet = report["fleet_months"]
    assert month_field(fleet, "total_cents") == [55000, 63555, 55000, 55000]
    assert month_field(fleet, "rental_count") == [2, 3, 2, 2]
    assert month_field(fleet, "active_customer_count") == [2, 3, 2, 2]
    totals = report["totals"]
    assert totals["customer_count"] == 4
    assert totals["active_customer_count"] == 3
    assert totals["subtotal_cents"] == 207777
    assert totals["tax_cents"] == 20778
    assert totals["total_cents"] == 228555
    assert totals["payments_applied_cents"] == 224555
    assert totals["balance_due_cents"] == 4000
    assert totals["deposit_held_cents"] == 22000
    assert totals["deposit_refunded_cents"] == 8000
    assert totals["deposit_remaining_cents"] == 14000
    assert totals["invoice_count"] == 9
    assert totals["window_invoice_count"] == 9
    assert totals["still_out_rental_count"] == 0
    assert totals["out_of_scope_total_cents"] == 0
    assert totals["window_total_cents"] == 228555
    assert totals["direction_counts"] == {
        "growing": 1,
        "stable": 0,
        "declining": 1,
        "insufficient_data": 2,
    }
    untaxed = customer_invoice_trend_report(world, START, END)
    assert untaxed["totals"]["tax_cents"] == 0
    assert untaxed["totals"]["total_cents"] == 207777


def test_filters_limit_single_and_rows(world: Store) -> None:
    north = customer_invoice_trend_report(world, START, END, tax_percent=10, depot_code="NORTH")
    totals = north["totals"]
    assert totals["total_cents"] == 110000
    # BETA's southern hires and GAMMA's line-less hire are out of scope.
    assert totals["out_of_scope_total_cents"] == 118555
    assert totals["total_cents"] + totals["out_of_scope_total_cents"] == 228555
    tool = customer_invoice_trend_report(world, START, END, tax_percent=10, category_code="TOOL")
    assert tool["totals"]["total_cents"] == 110000

    only = customer_invoice_trend_report(world, START, END, tax_percent=10, customer_code="BETA")
    assert month_field(only["customers"], "customer_code") == ["BETA"]
    assert only["customers"][0]["rank"] == 2  # fleet rank kept
    assert only["totals"]["total_cents"] == 228555

    limited = customer_invoice_trend_report(world, START, END, tax_percent=10, limit=2)
    assert month_field(limited["customers"], "customer_code") == ["ALPHA", "BETA"]
    assert limited["truncated"] is True
    assert limited["totals"]["total_cents"] == 228555  # totals cover all

    single = customer_invoice_trend(world, "BETA", START, END, tax_percent=10)
    assert single["customer"]["customer_code"] == "BETA"
    assert single["customer"]["rank"] == 2
    assert single["tax_percent"] == 10
    with raises_code(NotFoundError, "customer_not_found"):
        customer_invoice_trend(world, "NOPE", START, END)

    rows = customer_invoice_trend_rows(
        customer_invoice_trend_report(world, START, END, tax_percent=10)
    )
    assert len(rows) == 16
    assert rows[0]["customer_code"] == "ALPHA"
    assert rows[0]["month"] == "2026-01"
    assert rows[0]["total_cents"] == 11000
    assert sum(r["total_cents"] for r in rows) == 228555
    assert sum(r["balance_due_cents"] for r in rows) == 4000
    with raises_code(ValidationError, "bad_report"):
        customer_invoice_trend_rows({"customers": [{"customer_code": "X"}]})
    with raises_code(ValidationError, "bad_report"):
        customer_invoice_trend_rows({})


def test_partial_months_offset_empty_and_credit(tmp_path: Path, world: Store) -> None:
    partial = customer_invoice_trend_report(
        world, "2026-01-15T00:00:00Z", "2026-02-15T00:00:00Z", tax_percent=10
    )
    assert month_field(partial["months"], "complete") == [False, False]
    # January returns on the 10th fall before the window; February's count.
    assert partial["totals"]["window_total_cents"] == 63555
    assert partial["totals"]["window_invoice_count"] == 3
    offset = customer_invoice_trend_report(
        world, "2026-01-01T02:00:00+02:00", "2026-05-01T02:00:00+02:00", tax_percent=10
    )
    assert offset["totals"]["window_total_cents"] == 228555

    empty = empty_trend_report(tmp_path, customer_invoice_trend_report, START, END, tax_percent=10)
    assert empty["customers"] == [] and empty["totals"]["total_cents"] == 0
    # A credit-only hire owes no tax and is owed no tax credit.
    entry = credit_only_invoice_entry(
        tmp_path, customer_invoice_trend_report, START, END, "customers"
    )
    assert entry["subtotal_cents"] == -5000
    assert entry["tax_cents"] == 0
    assert entry["total_cents"] == -5000
    assert entry["balance_due_cents"] == -5000
    assert entry["reasons"] == ["single_active_month", "overpaid", "credits_present"]


def test_validation(world: Store) -> None:
    assert_invoice_trend_validation(customer_invoice_trend_report, world, START, END)
    with raises_code(NotFoundError, "customer_not_found"):
        customer_invoice_trend_report(world, START, END, customer_code="NOPE")
    with raises_code(NotFoundError, "depot_not_found"):
        customer_invoice_trend_report(world, START, END, depot_code="EAST")
    with raises_code(NotFoundError, "category_not_found"):
        customer_invoice_trend_report(world, START, END, category_code="HEAVY")
