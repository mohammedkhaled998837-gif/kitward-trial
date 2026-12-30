"""Category invoice trend: exact invoiced months, tax, split, reconciliation."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from conftest import (
    BrokenTz,
    WideTz,
    assert_payment_totals_reconcile,
    assert_trend_validation,
    audit_count,
    by_code,
    insert_asset,
    insert_category,
    insert_charge,
    insert_customer,
    insert_depot,
    insert_payment,
    insert_returned_rental,
    month_field,
    raises_code,
)
from kitward.category_invoice_trend import (
    category_invoice_trend,
    category_invoice_trend_report,
    category_invoice_trend_rows,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
END = datetime(2026, 5, 1, tzinfo=timezone.utc)


def _hire(
    store: Store,
    rental_id: int,
    customer: int,
    asset_ids: list[int],
    month: int,
    *,
    held: int = 0,
) -> None:
    insert_returned_rental(
        store,
        rental_id,
        customer,
        asset_ids,
        checked_out_at=f"2026-{month:02d}-02T09:00:00Z",
        due_at=f"2026-{month:02d}-10T09:00:00Z",
        deposit_held_cents=held,
    )


@pytest.fixture()
def world(store: Store) -> Store:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    tool = insert_category(store, "TOOL")
    insert_category(store, "EMPTYCAT")
    customer = insert_customer(store, "CUST-1")
    gen1 = insert_asset(store, "GEN-1", north, power)
    gen2 = insert_asset(store, "GEN-2", north, power)
    saw = insert_asset(store, "SAW-1", south, tool)
    old = insert_asset(store, "OLD-1", north, power, status="retired")
    insert_asset(store, "IDLE-1", south, tool)

    # POWER via GEN-1: invoiced totals grow 11k -> 44k at 10% tax.
    _hire(store, 1, customer, [gen1], 1, held=5000)
    insert_charge(store, 1, "rental", 10000, "2026-01-05T09:00:00Z")
    insert_payment(store, customer, 1, "payment", 11000, "2026-01-11T09:00:00Z")
    insert_payment(store, customer, 1, "refund", 5000, "2026-01-12T09:00:00Z", "deposit refund")
    _hire(store, 2, customer, [gen1], 2, held=6000)
    insert_charge(store, 2, "rental", 20000, "2026-02-05T09:00:00Z")
    insert_charge(store, 2, "late", 1000, "2026-02-06T09:00:00Z")
    insert_charge(store, 2, "cleaning", -1000, "2026-02-07T09:00:00Z")
    insert_payment(store, customer, 2, "payment", 12000, "2026-02-11T09:00:00Z")
    insert_payment(store, customer, 2, "refund", 2000, "2026-02-12T09:00:00Z", "Deposit Refund")
    _hire(store, 3, customer, [gen1], 3)
    insert_charge(store, 3, "rental", 30000, "2026-03-05T09:00:00Z")
    insert_payment(store, customer, 3, "payment", 33000, "2026-03-11T09:00:00Z")
    _hire(store, 4, customer, [gen1], 4, held=10000)
    insert_charge(store, 4, "rental", 40000, "2026-04-05T09:00:00Z")
    insert_payment(store, customer, 4, "payment", 50000, "2026-04-11T09:00:00Z")

    # TOOL via SAW-1: invoiced totals decline 44k -> 11k, settled in full.
    for index, (month, subtotal) in enumerate(((1, 40000), (2, 30000), (3, 20000), (4, 10000))):
        rental_id = 11 + index
        _hire(store, rental_id, customer, [saw], month)
        insert_charge(store, rental_id, "rental", subtotal, f"2026-{month:02d}-05T09:00:00Z")
        paid = subtotal + subtotal // 10
        insert_payment(
            store, customer, rental_id, "payment", paid, f"2026-{month:02d}-11T09:00:00Z"
        )

    # Shared January hire, both lines POWER: the category takes it whole,
    # odd cents included, and the retired line flags the category.
    _hire(store, 21, customer, [old, gen2], 1, held=4001)
    insert_charge(store, 21, "rental", 10001, "2026-01-05T09:00:00Z")
    insert_payment(store, customer, 21, "payment", 11001, "2026-01-11T09:00:00Z")
    insert_payment(store, customer, 21, "refund", 4001, "2026-01-12T09:00:00Z", "deposit refund")

    # No lines: unattributed, never guessed onto a category.
    _hire(store, 22, customer, [], 2, held=1000)
    insert_charge(store, 22, "rental", 7777, "2026-02-05T09:00:00Z")
    insert_payment(store, customer, 22, "payment", 8555, "2026-02-11T09:00:00Z")
    insert_payment(store, customer, 22, "refund", 1000, "2026-02-12T09:00:00Z", "deposit refund")

    # Returned at the window end: excluded.
    _hire(store, 23, customer, [gen1], 5)
    insert_charge(store, 23, "rental", 999999, "2026-04-05T09:00:00Z")
    return store


def test_exact_months_trend_and_ranking(world: Store) -> None:
    before = audit_count(world)
    report = category_invoice_trend_report(world, START, END, tax_percent=10)
    assert audit_count(world) == before  # read-only
    assert report["tax_percent"] == 10
    assert month_field(report["categories"], "category_code") == ["POWER", "TOOL", "EMPTYCAT"]
    categories = by_code(report["categories"], "category_code")

    power = categories["POWER"]
    assert power["rank"] == 1
    assert power["registered_asset_count"] == 3
    assert power["registered_depot_count"] == 1
    assert power["invoice_asset_count"] == 3
    assert power["rental_count"] == 5
    assert month_field(power["months"], "subtotal_cents") == [20001, 20000, 30000, 40000]
    assert month_field(power["months"], "tax_cents") == [2000, 2000, 3000, 4000]
    assert month_field(power["months"], "total_cents") == [22001, 22000, 33000, 44000]
    assert month_field(power["months"], "payments_applied_cents") == [22001, 12000, 33000, 50000]
    assert month_field(power["months"], "balance_due_cents") == [0, 10000, 0, -6000]
    assert month_field(power["months"], "invoice_count") == [3, 1, 1, 1]
    assert month_field(power["months"], "asset_count") == [3, 1, 1, 1]
    assert month_field(power["months"], "cumulative_total_cents") == [22001, 44001, 77001, 121001]
    assert power["months"][1]["collection_rate_percent"] == 54.55
    assert power["months"][0]["share_of_scope_total_percent"] == 33.33
    assert power["subtotal_cents"] == 110001
    assert power["adjustments_cents"] == -1000
    assert power["tax_cents"] == 11000
    assert power["total_cents"] == 121001
    assert power["payments_applied_cents"] == 117001
    assert power["balance_due_cents"] == 4000
    assert power["deposit_held_cents"] == 25001
    assert power["deposit_refunded_cents"] == 11001
    assert power["deposit_remaining_cents"] == 14000
    assert power["invoice_count"] == 6  # line incidences
    assert power["charge_count"] == 8  # shared hire's charge on both lines
    assert power["direction"] == "growing"
    assert power["slope_cents_per_month"] == 7699.7
    assert power["momentum_cents"] == 32999
    assert power["momentum_percent"] == 75.0
    assert power["peak_month"] == "2026-04"
    assert power["share_of_scope_total_percent"] == 52.38
    assert power["collection_rate_percent"] == 96.69
    assert power["average_invoice_total_cents"] == 20166.83
    assert power["reasons"] == [
        "invoicing_growing",
        "unpaid_balance",
        "credits_present",
        "custody_remaining",
        "invoices_after_retirement",
    ]

    tool = categories["TOOL"]
    assert tool["rank"] == 2
    assert tool["registered_asset_count"] == 2
    assert month_field(tool["months"], "total_cents") == [44000, 33000, 22000, 11000]
    assert tool["total_cents"] == 110000
    assert tool["balance_due_cents"] == 0
    assert tool["direction"] == "declining"
    assert tool["slope_cents_per_month"] == -11000.0
    assert tool["collection_rate_percent"] == 100.0
    assert tool["reasons"] == ["invoicing_declining"]

    empty = categories["EMPTYCAT"]
    assert empty["total_cents"] == 0
    assert empty["peak_month"] is None
    assert empty["average_invoice_total_cents"] is None
    assert empty["reasons"] == ["no_invoices", "empty_category"]


def test_fleet_months_and_reconciliation(world: Store) -> None:
    report = category_invoice_trend_report(world, START, END, tax_percent=10)
    fleet = report["fleet_months"]
    assert month_field(fleet, "total_cents") == [66001, 55000, 55000, 55000]
    assert month_field(fleet, "unattributed_total_cents") == [0, 8555, 0, 0]
    assert month_field(fleet, "rental_count") == [3, 2, 2, 2]
    assert month_field(fleet, "active_category_count") == [2, 2, 2, 2]
    totals = report["totals"]
    assert totals["category_count"] == 3
    assert totals["active_category_count"] == 2
    assert totals["top_category"] == "POWER"
    assert totals["subtotal_cents"] == 210001
    assert totals["tax_cents"] == 21000
    assert totals["total_cents"] == 231001
    assert totals["payments_applied_cents"] == 227001
    assert totals["balance_due_cents"] == 4000
    assert totals["deposit_held_cents"] == 25001
    assert totals["deposit_refunded_cents"] == 11001
    assert totals["deposit_remaining_cents"] == 14000
    assert totals["invoice_count"] == 10  # line incidences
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
        keys=(
            "subtotal_cents",
            "adjustments_cents",
            "tax_cents",
            "total_cents",
            "payments_applied_cents",
            "balance_due_cents",
            "deposit_held_cents",
            "deposit_refunded_cents",
            "deposit_remaining_cents",
        ),
    )
    assert totals["direction_counts"] == {
        "growing": 1,
        "stable": 0,
        "declining": 1,
        "insufficient_data": 1,
    }
    # Zero tax: totals are subtotals.
    untaxed = category_invoice_trend_report(world, START, END)
    assert untaxed["totals"]["tax_cents"] == 0
    assert untaxed["totals"]["total_cents"] == 210001


def test_filters_limit_single_and_rows(world: Store) -> None:
    north = category_invoice_trend_report(world, START, END, tax_percent=10, depot_code="NORTH")
    assert month_field(north["categories"], "category_code") == ["POWER", "EMPTYCAT", "TOOL"]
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
    power = category_invoice_trend_report(world, START, END, tax_percent=10, category_code="POWER")
    assert month_field(power["categories"], "category_code") == ["POWER"]
    assert power["categories"][0]["rank"] == 1  # fleet rank kept
    assert power["totals"]["total_cents"] == 231001  # totals cover the fleet

    limited = category_invoice_trend_report(world, START, END, tax_percent=10, limit=1)
    assert month_field(limited["categories"], "category_code") == ["POWER"]
    assert limited["truncated"] is True
    assert limited["totals"]["total_cents"] == 231001

    single = category_invoice_trend(world, "TOOL", START, END, tax_percent=10)
    assert single["category"]["category_code"] == "TOOL"
    assert single["category"]["rank"] == 2
    assert single["tax_percent"] == 10
    with raises_code(NotFoundError, "category_not_found"):
        category_invoice_trend(world, "HEAVY", START, END)

    rows = category_invoice_trend_rows(
        category_invoice_trend_report(world, START, END, tax_percent=10)
    )
    assert len(rows) == 12
    assert rows[0]["category_code"] == "POWER"
    assert rows[0]["month"] == "2026-01"
    assert rows[0]["total_cents"] == 22001
    assert sum(r["total_cents"] for r in rows) == 231001
    assert sum(r["balance_due_cents"] for r in rows) == 4000
    with raises_code(ValidationError, "bad_report"):
        category_invoice_trend_rows({"categories": [{"category_code": "X"}]})
    with raises_code(ValidationError, "bad_report"):
        category_invoice_trend_rows({})


def test_partial_months_offset_empty_and_credit(tmp_path: Path, world: Store) -> None:
    partial = category_invoice_trend_report(
        world, "2026-01-15T00:00:00Z", "2026-02-15T00:00:00Z", tax_percent=10
    )
    assert month_field(partial["months"], "complete") == [False, False]
    # January returns on the 10th fall before the window; February's count.
    assert partial["totals"]["window_total_cents"] == 63555
    assert partial["totals"]["window_invoice_count"] == 3
    offset = category_invoice_trend_report(
        world, "2026-01-01T02:00:00+02:00", "2026-05-01T02:00:00+02:00", tax_percent=10
    )
    assert offset["totals"]["window_total_cents"] == 239556

    fresh = Store.open(tmp_path / "empty.db")
    try:
        empty = category_invoice_trend_report(fresh, START, END, tax_percent=10)
        assert empty["categories"] == []
        assert empty["totals"]["total_cents"] == 0
        # A credit-only hire owes no tax and is owed no tax credit.
        depot = insert_depot(fresh, "NORTH")
        category = insert_category(fresh, "POWER")
        customer = insert_customer(fresh, "CUST-1")
        asset = insert_asset(fresh, "GEN-1", depot, category)
        _hire(fresh, 1, customer, [asset], 1)
        insert_charge(fresh, 1, "other", -5000, "2026-01-05T09:00:00Z")
        credit = category_invoice_trend_report(fresh, START, END, tax_percent=10)
    finally:
        fresh.close()
    entry = credit["categories"][0]
    assert entry["subtotal_cents"] == -5000
    assert entry["tax_cents"] == 0
    assert entry["total_cents"] == -5000
    assert entry["balance_due_cents"] == -5000
    assert entry["reasons"] == ["single_active_month", "overpaid", "credits_present"]


def test_validation(world: Store) -> None:
    assert_trend_validation(
        category_invoice_trend_report, world, "2026-01-01T00:00:00Z", "2026-05-01T00:00:00Z"
    )
    for bad_tax in (-1, 101, True, 1.5, "10", 10**5000):
        with raises_code(ValidationError, "bad_int"):
            category_invoice_trend_report(world, START, END, tax_percent=bad_tax)  # type: ignore[arg-type]
    for bad in (BrokenTz(), WideTz()):
        with raises_code(ValidationError, "bad_time"):
            category_invoice_trend_report(world, datetime(2026, 1, 1, tzinfo=bad), END)
    with raises_code(NotFoundError, "depot_not_found"):
        category_invoice_trend_report(world, START, END, depot_code="EAST")
    with raises_code(NotFoundError, "category_not_found"):
        category_invoice_trend_report(world, START, END, category_code="HEAVY")
    with raises_code(ValidationError, "blank"):
        category_invoice_trend_report(world, START, END, category_code="  ")
