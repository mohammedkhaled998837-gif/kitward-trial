"""Category and depot invoice trend: exact invoiced months, tax, split, reconciliation.

One parametrized suite per scope; the seeded world and every expected
number are the ones the two single-scope suites asserted.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from conftest import (
    INVOICE_TREND_MONEY_KEYS,
    OffsetlessTz,
    assert_direction_counts,
    assert_fields,
    assert_invoice_trend_validation,
    assert_payment_totals_reconcile,
    assert_trend_validation,
    audit_count,
    by_code,
    credit_only_invoice_entry,
    empty_trend_report,
    hire_in_month,
    insert_asset,
    insert_categories,
    insert_category,
    insert_charge,
    insert_customer,
    insert_depot,
    insert_depots,
    insert_payment,
    insert_returned_rental,
    month_field,
    offset_trend_report,
    partial_trend_report,
    raises_code,
    seed_invoice_trend_hires,
)
from kitward.category_invoice_trend import (
    category_invoice_trend,
    category_invoice_trend_report,
    category_invoice_trend_rows,
)
from kitward.depot_invoice_trend import (
    depot_invoice_trend,
    depot_invoice_trend_report,
    depot_invoice_trend_rows,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store
from trend_seeders import (
    assert_trend_limited,
    assert_trend_rows_refuse_foreign,
    assert_trend_single,
    assert_trend_unknown,
    scoped,
    trend_scopes,
)

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
END = datetime(2026, 5, 1, tzinfo=timezone.utc)

SCOPES = trend_scopes(
    (category_invoice_trend_report, category_invoice_trend, category_invoice_trend_rows),
    (depot_invoice_trend_report, depot_invoice_trend, depot_invoice_trend_rows),
)


@pytest.fixture(params=["category", "depot"])
def scope(request: pytest.FixtureRequest) -> dict[str, Any]:
    return SCOPES[request.param]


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
def world(store: Store, scope: dict[str, Any]) -> Store:
    north, south = insert_depots(store, "NORTH", "SOUTH")
    if scope["name"] == "depot":
        east = insert_depot(store, "EAST", active=0)
        insert_depot(store, "EMPTY")
    power, tool = insert_categories(store, "POWER", "TOOL")
    if scope["name"] == "category":
        insert_category(store, "EMPTYCAT")
    customer = insert_customer(store, "CUST-1")
    gen1 = insert_asset(store, "GEN-1", north, power)
    gen2 = insert_asset(store, "GEN-2", north, power)
    saw = insert_asset(store, "SAW-1", south, tool)
    old = insert_asset(store, "OLD-1", north, power, status="retired")
    if scope["name"] == "depot":
        east_asset = insert_asset(store, "OLD-2", east, tool, status="retired")
    insert_asset(store, "IDLE-1", south, tool)
    if scope["name"] == "category":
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
        insert_payment(
            store, customer, 21, "refund", 4001, "2026-01-12T09:00:00Z", "deposit refund"
        )

        # No lines: unattributed, never guessed onto a category.
        _hire(store, 22, customer, [], 2, held=1000)
        insert_charge(store, 22, "rental", 7777, "2026-02-05T09:00:00Z")
        insert_payment(store, customer, 22, "payment", 8555, "2026-02-11T09:00:00Z")
        insert_payment(
            store, customer, 22, "refund", 1000, "2026-02-12T09:00:00Z", "deposit refund"
        )

        # Returned at the window end: excluded.
        _hire(store, 23, customer, [gen1], 5)
        insert_charge(store, 23, "rental", 999999, "2026-04-05T09:00:00Z")
    else:
        # NORTH grows 11k -> 44k invoiced, SOUTH declines 44k -> 11k settled,
        # shared January hire inside NORTH, line-less unattributed, end excluded.
        seed_invoice_trend_hires(
            store, (customer, [gen1]), (customer, [saw]), customer, shared=(customer, [old, gen2])
        )
        # Inactive EAST still invoiced once.
        hire_in_month(store, 24, customer, [east_asset], 1)
        insert_charge(store, 24, "other", 777, "2026-01-05T09:00:00Z")
    return store


def test_exact_months_trend_and_ranking(world: Store, scope: dict[str, Any]) -> None:

    before = audit_count(world)
    report = scope["report"](world, START, END, tax_percent=10)
    assert audit_count(world) == before  # read-only
    assert report["tax_percent"] == 10
    assert month_field(report[scope["entries"]], scope["code"]) == scoped(
        scope, ["POWER", "TOOL", "EMPTYCAT"], ["NORTH", "SOUTH", "EAST", "EMPTY"]
    )
    entries = by_code(report[scope["entries"]], scope["code"])
    if scope["name"] == "category":
        first = entries["POWER"]
        assert first["rank"] == 1
    else:
        first = entries["NORTH"]
        assert first["rank"] == 1 and first["active"] is True
    assert first["registered_asset_count"] == 3
    if scope["name"] == "category":
        assert first["registered_depot_count"] == 1
        assert first["invoice_asset_count"] == 3
    else:
        assert first["invoiced_asset_count"] == 3
    assert first["rental_count"] == 5
    assert month_field(first["months"], "subtotal_cents") == [20001, 20000, 30000, 40000]
    assert month_field(first["months"], "tax_cents") == [2000, 2000, 3000, 4000]
    assert month_field(first["months"], "total_cents") == [22001, 22000, 33000, 44000]
    assert month_field(first["months"], "payments_applied_cents") == [22001, 12000, 33000, 50000]
    assert month_field(first["months"], "balance_due_cents") == [0, 10000, 0, -6000]
    assert month_field(first["months"], "invoice_count") == [3, 1, 1, 1]
    assert month_field(first["months"], "asset_count") == [3, 1, 1, 1]
    assert month_field(first["months"], "cumulative_total_cents") == [22001, 44001, 77001, 121001]
    if scope["name"] == "category":
        assert first["months"][1]["collection_rate_percent"] == 54.55
        assert first["months"][0]["share_of_scope_total_percent"] == 33.33
    assert first["subtotal_cents"] == 110001
    assert first["adjustments_cents"] == -1000
    assert first["tax_cents"] == 11000
    assert first["total_cents"] == 121001
    assert first["payments_applied_cents"] == 117001
    assert first["balance_due_cents"] == 4000
    assert first["deposit_held_cents"] == 25001
    assert first["deposit_refunded_cents"] == 11001
    assert first["deposit_remaining_cents"] == 14000
    assert first["invoice_count"] == 6
    assert first["charge_count"] == 8
    assert first["direction"] == "growing"
    assert first["slope_cents_per_month"] == 7699.7
    assert first["momentum_cents"] == 32999
    assert first["momentum_percent"] == 75.0
    assert first["peak_month"] == "2026-04"
    assert first["share_of_scope_total_percent"] == scoped(scope, 52.38, 52.19)
    assert first["collection_rate_percent"] == 96.69
    assert first["average_invoice_total_cents"] == 20166.83
    if scope["name"] == "category":
        assert_fields(
            first,
            reasons=[
                "invoicing_growing",
                "unpaid_balance",
                "credits_present",
                "custody_remaining",
                "invoices_after_retirement",
            ],
        )

        second = entries["TOOL"]
    else:
        assert_fields(
            first,
            reasons=["invoicing_growing", "unpaid_balance", "credits_present", "custody_remaining"],
        )

        second = entries["SOUTH"]
    assert second["rank"] == 2
    if scope["name"] == "category":
        assert second["registered_asset_count"] == 2
    assert month_field(second["months"], "total_cents") == [44000, 33000, 22000, 11000]
    assert second["total_cents"] == 110000
    assert second["balance_due_cents"] == 0
    assert second["direction"] == "declining"
    assert second["slope_cents_per_month"] == -11000.0
    assert second["collection_rate_percent"] == 100.0
    assert second["reasons"] == ["invoicing_declining"]
    if scope["name"] == "category":
        empty = entries["EMPTYCAT"]
    else:
        east = entries["EAST"]
        assert east["active"] is False
        assert east["total_cents"] == 855
        assert east["direction"] == "insufficient_data"
        assert_fields(
            east, reasons=["single_active_month", "unpaid_balance", "inactive_depot_invoices"]
        )
        empty = entries["EMPTY"]
    assert empty["total_cents"] == 0
    assert empty["peak_month"] is None
    assert empty["average_invoice_total_cents"] is None
    assert empty["reasons"] == scoped(
        scope, ["no_invoices", scope["empty_reason"]], ["no_invoices"]
    )


def test_fleet_months_and_reconciliation(world: Store, scope: dict[str, Any]) -> None:

    report = scope["report"](world, START, END, tax_percent=10)
    fleet = report["fleet_months"]
    assert month_field(fleet, "total_cents") == scoped(
        scope, [66001, 55000, 55000, 55000], [66856, 55000, 55000, 55000]
    )
    assert month_field(fleet, "unattributed_total_cents") == [0, 8555, 0, 0]
    assert month_field(fleet, "rental_count") == scoped(scope, [3, 2, 2, 2], [4, 2, 2, 2])
    assert month_field(fleet, scope["active_count"]) == scoped(scope, [2, 2, 2, 2], [3, 2, 2, 2])
    totals = report["totals"]
    assert totals[scope["count"]] == scoped(scope, 3, 4)
    assert totals[scope["active_count"]] == scoped(scope, 2, 3)
    assert totals[scope["top"]] == scoped(scope, "POWER", "NORTH")
    assert totals["subtotal_cents"] == scoped(scope, 210001, 210778)
    assert totals["tax_cents"] == scoped(scope, 21000, 21078)
    assert totals["total_cents"] == scoped(scope, 231001, 231856)
    assert totals["payments_applied_cents"] == 227001
    assert totals["balance_due_cents"] == scoped(scope, 4000, 4855)
    assert totals["deposit_held_cents"] == 25001
    assert totals["deposit_refunded_cents"] == 11001
    assert totals["deposit_remaining_cents"] == 14000
    assert totals["invoice_count"] == scoped(scope, 10, 11)
    assert totals["window_invoice_count"] == scoped(scope, 10, 11)
    assert totals["still_out_rental_count"] == 0
    assert totals["unattributed_subtotal_cents"] == 7777
    assert totals["unattributed_tax_cents"] == 778
    assert totals["unattributed_total_cents"] == 8555
    assert totals["out_of_scope_total_cents"] == 0
    if scope["name"] == "category":
        assert totals["window_subtotal_cents"] == 217778
        assert totals["window_tax_cents"] == 21778
        assert totals["window_total_cents"] == 239556
        assert totals["window_balance_due_cents"] == 4000
        assert_payment_totals_reconcile(
            totals, "", "unattributed_", "out_of_scope_", keys=INVOICE_TREND_MONEY_KEYS
        )
        assert_direction_counts(totals, growing=1, stable=0, declining=1, insufficient_data=1)
        # Zero tax: totals are subtotals.
        untaxed = scope["report"](world, START, END)
    else:
        assert totals["window_subtotal_cents"] == 218555
        assert totals["window_tax_cents"] == 21856
        assert totals["window_total_cents"] == 240411
        assert totals["window_balance_due_cents"] == 4855
        assert_payment_totals_reconcile(
            totals, "", "unattributed_", "out_of_scope_", keys=INVOICE_TREND_MONEY_KEYS
        )
        assert_direction_counts(totals, growing=1, stable=0, declining=1, insufficient_data=2)
        untaxed = scope["report"](world, START, END)
    assert untaxed["totals"]["tax_cents"] == 0
    assert untaxed["totals"]["total_cents"] == scoped(scope, 210001, 210778)


def test_filters_limit_single_and_rows(world: Store, scope: dict[str, Any]) -> None:
    if scope["name"] == "category":
        north = scope["report"](world, START, END, tax_percent=10, depot_code="NORTH")
        assert month_field(north[scope["entries"]], scope["code"]) == ["POWER", "EMPTYCAT", "TOOL"]
        totals = north["totals"]
    else:
        power = scope["report"](world, START, END, tax_percent=10, category_code="POWER")
        entries = by_code(power[scope["entries"]], scope["code"])
        assert entries["NORTH"]["total_cents"] == 121001  # all its lines are POWER
        assert entries["SOUTH"]["invoice_count"] == 0  # TOOL lines out of scope
        assert entries["EAST"]["invoice_count"] == 0
        totals = power["totals"]
    assert totals["total_cents"] == 121001
    if scope["name"] == "category":
        assert totals["out_of_scope_total_cents"] == 110000
        assert (
            totals["total_cents"]
            + totals["unattributed_total_cents"]
            + totals["out_of_scope_total_cents"]
            == totals["window_total_cents"]
            == 239556
        )
        first = scope["report"](world, START, END, tax_percent=10, category_code="POWER")
        assert month_field(first[scope["entries"]], scope["code"]) == ["POWER"]
        assert first[scope["entries"]][0]["rank"] == 1  # fleet rank kept
        assert first["totals"]["total_cents"] == 231001  # totals cover the fleet

        assert_trend_limited(
            scope["report"],
            world,
            START,
            END,
            scope["entries"],
            scope["code"],
            ["POWER"],
            tax_percent=10,
            limit=1,
            totals={"total_cents": 231001},
        )

        single = assert_trend_single(
            scope["trend"], world, "TOOL", START, END, "category", scope["code"], 2, tax_percent=10
        )
    else:
        assert totals["out_of_scope_total_cents"] == 110855
        assert (
            totals["total_cents"]
            + totals["unattributed_total_cents"]
            + totals["out_of_scope_total_cents"]
            == totals["window_total_cents"]
            == 240411
        )

        only = scope["report"](world, START, END, tax_percent=10, depot_code="SOUTH")
        assert [e[scope["code"]] for e in only[scope["entries"]]] == ["SOUTH"]
        assert only[scope["entries"]][0]["rank"] == 2  # fleet rank kept
        assert only["totals"]["total_cents"] == 231856  # totals cover the fleet

        assert_trend_limited(
            scope["report"],
            world,
            START,
            END,
            scope["entries"],
            scope["code"],
            ["NORTH"],
            tax_percent=10,
            limit=1,
            totals={"total_cents": 231856},
        )

        single = assert_trend_single(
            scope["trend"], world, "SOUTH", START, END, "depot", scope["code"], 2, tax_percent=10
        )
    assert single["tax_percent"] == 10
    if scope["name"] == "category":
        with raises_code(NotFoundError, scope["not_found"]):
            scope["trend"](world, "HEAVY", START, END)

        rows = scope["rows"](scope["report"](world, START, END, tax_percent=10))
        assert len(rows) == 12
        assert rows[0][scope["code"]] == "POWER"
    else:
        assert single["totals"][scope["top"]] == "NORTH"
        assert_trend_unknown(
            world,
            START,
            END,
            "NOWHERE",
            single=scope["trend"],
            entity=scope["singular"],
            report=scope["report"],
            filters=(scope["name"], scope["other"]),
        )

        rows = scope["rows"](scope["report"](world, START, END, tax_percent=10))
        assert len(rows) == 16
        assert rows[0][scope["code"]] == "NORTH"
    assert rows[0]["month"] == "2026-01"
    assert rows[0]["total_cents"] == 22001
    assert sum(r["total_cents"] for r in rows) == scoped(scope, 231001, 231856)
    assert sum(r["balance_due_cents"] for r in rows) == scoped(scope, 4000, 4855)
    assert_trend_rows_refuse_foreign(scope["rows"], scope["entries"], scope["code"])


def test_partial_months_offset_empty_and_credit(
    tmp_path: Path, world: Store, scope: dict[str, Any]
) -> None:

    partial = partial_trend_report(scope["report"], world, tax_percent=10)
    # January returns on the 10th fall before the window; February's count.
    assert partial["totals"]["window_total_cents"] == 63555
    assert partial["totals"]["window_invoice_count"] == 3
    offset = offset_trend_report(scope["report"], world, tax_percent=10)
    if scope["name"] == "category":
        assert offset["totals"]["window_total_cents"] == 239556

        fresh = Store.open(tmp_path / "empty.db")
        try:
            empty = scope["report"](fresh, START, END, tax_percent=10)
            assert empty[scope["entries"]] == []
            assert empty["totals"]["total_cents"] == 0
            # A credit-only hire owes no tax and is owed no tax credit.
            depot = insert_depot(fresh, "NORTH")
            category = insert_category(fresh, "POWER")
            customer = insert_customer(fresh, "CUST-1")
            asset = insert_asset(fresh, "GEN-1", depot, category)
            _hire(fresh, 1, customer, [asset], 1)
            insert_charge(fresh, 1, "other", -5000, "2026-01-05T09:00:00Z")
            credit = scope["report"](fresh, START, END, tax_percent=10)
        finally:
            fresh.close()
        entry = credit[scope["entries"]][0]
    else:
        assert offset["totals"]["window_total_cents"] == 240411

        empty = empty_trend_report(tmp_path, scope["report"], START, END, tax_percent=10)
        assert empty[scope["entries"]] == []
        assert empty["totals"][scope["top"]] is None
        assert empty["totals"]["total_cents"] == 0
        # A credit-only hire owes no tax and is owed no tax credit.
        entry = credit_only_invoice_entry(tmp_path, scope["report"], START, END, scope["entries"])
    assert entry["subtotal_cents"] == -5000
    assert entry["tax_cents"] == 0
    assert entry["total_cents"] == -5000
    assert entry["balance_due_cents"] == -5000
    assert entry["reasons"] == ["single_active_month", "overpaid", "credits_present"]


def test_validation(world: Store, scope: dict[str, Any]) -> None:
    if scope["name"] == "category":
        assert_trend_validation(
            scope["report"],
            world,
            "2026-01-01T00:00:00Z",
            "2026-05-01T00:00:00Z",
            option=("tax_percent", (-1, 101, True, 1.5, "10", 10**5000)),
            broken_tz=True,
        )
        with raises_code(NotFoundError, scope["cross_not_found"]):
            scope["report"](world, START, END, depot_code="EAST")
        with raises_code(NotFoundError, scope["not_found"]):
            scope["report"](world, START, END, category_code="HEAVY")
        with raises_code(ValidationError, "blank"):
            scope["report"](world, START, END, category_code="  ")
    else:
        assert_invoice_trend_validation(scope["report"], world, START, END)
        with raises_code(ValidationError, "bad_time"):
            scope["report"](world, datetime(2026, 1, 1, tzinfo=OffsetlessTz()), END)
        with raises_code(ValidationError, "blank"):
            scope["report"](world, START, END, depot_code="  ")
