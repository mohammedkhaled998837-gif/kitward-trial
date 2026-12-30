"""Category tax trend: exact taxable months, flooring, split, reconciliation."""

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
    insert_returned_rental,
    month_field,
    raises_code,
)
from kitward.category_tax_trend import (
    category_tax_trend,
    category_tax_trend_report,
    category_tax_trend_rows,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
END = datetime(2026, 5, 1, tzinfo=timezone.utc)


def _hire(store: Store, rental_id: int, customer: int, asset_ids: list[int]) -> None:
    insert_returned_rental(
        store,
        rental_id,
        customer,
        asset_ids,
        checked_out_at="2026-01-02T09:00:00Z",
        due_at="2026-01-10T09:00:00Z",
        deposit_held_cents=0,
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
    idle = insert_asset(store, "IDLE-1", south, tool)

    # GEN-1 (POWER): modelled tax grows 1100 -> 4100 at 10%.
    _hire(store, 1, customer, [gen1])
    insert_charge(store, 1, "rental", 10000, "2026-01-05T09:00:00Z")
    insert_charge(store, 1, "late", 1000, "2026-01-06T09:00:00Z")
    insert_charge(store, 1, "other", 500, "2026-01-07T09:00:00Z")
    insert_charge(store, 1, "rental", 20000, "2026-02-05T09:00:00Z")
    insert_charge(store, 1, "cleaning", -1000, "2026-02-06T09:00:00Z")
    insert_charge(store, 1, "other", -500, "2026-02-07T09:00:00Z")
    insert_charge(store, 1, "rental", 30000, "2026-03-05T09:00:00Z")
    insert_charge(store, 1, "damage", 2000, "2026-03-06T09:00:00Z")
    insert_charge(store, 1, "rental", 40000, "2026-04-05T09:00:00Z")
    insert_charge(store, 1, "delivery", 1000, "2026-04-06T09:00:00Z")
    insert_charge(store, 1, "other", 0, "2026-04-07T09:00:00Z")
    # At the window end: excluded.
    insert_charge(store, 1, "rental", 999999, "2026-05-01T00:00:00Z")

    # SAW-1 (TOOL): modelled tax declines 4000 -> 1000.
    _hire(store, 11, customer, [saw])
    for month, amount in ((1, 40000), (2, 30000), (3, 20000), (4, 10000)):
        insert_charge(store, 11, "rental", amount, f"2026-{month:02d}-05T09:00:00Z")

    # Shared January hire, both POWER: GEN-2 takes each odd cent.
    _hire(store, 21, customer, [old, gen2])
    insert_charge(store, 21, "rental", 10001, "2026-01-05T09:00:00Z")
    insert_charge(store, 21, "other", 1001, "2026-01-06T09:00:00Z")

    # IDLE-1 (TOOL): credit-only March; floored per asset-month, so
    # it never shelters SAW-1's March tax inside TOOL.
    _hire(store, 31, customer, [idle])
    insert_charge(store, 31, "cleaning", -5000, "2026-03-05T09:00:00Z")
    insert_charge(store, 31, "other", 1000, "2026-03-06T09:00:00Z")

    # No lines: unattributed, never guessed onto a category.
    _hire(store, 22, customer, [])
    insert_charge(store, 22, "rental", 7777, "2026-02-05T09:00:00Z")
    insert_charge(store, 22, "other", 223, "2026-02-06T09:00:00Z")
    return store


def test_exact_months_trend_and_ranking(world: Store) -> None:
    before = audit_count(world)
    report = category_tax_trend_report(world, START, END, tax_percent=10)
    assert audit_count(world) == before  # read-only
    assert report["tax_percent"] == 10
    assert month_field(report["categories"], "category_code") == ["POWER", "TOOL", "EMPTYCAT"]
    categories = by_code(report["categories"], "category_code")

    power = categories["POWER"]
    assert power["rank"] == 1
    assert power["registered_asset_count"] == 3
    assert power["registered_depot_count"] == 1
    assert power["rental_count"] == 2
    assert power["charge_asset_count"] == 3
    assert month_field(power["months"], "gross_taxable_cents") == [21001, 20000, 32000, 41000]
    assert month_field(power["months"], "taxable_adjustments_cents") == [0, -1000, 0, 0]
    assert month_field(power["months"], "net_taxable_cents") == [21001, 19000, 32000, 41000]
    assert month_field(power["months"], "taxable_base_cents") == [21001, 19000, 32000, 41000]
    assert month_field(power["months"], "non_taxable_cents") == [1501, -500, 0, 0]
    assert month_field(power["months"], "charges_total_cents") == [22502, 18500, 32000, 41000]
    assert month_field(power["months"], "tax_cents") == [2100, 1900, 3200, 4100]
    assert month_field(power["months"], "total_with_tax_cents") == [24602, 20400, 35200, 45100]
    assert month_field(power["months"], "charge_count") == [7, 3, 2, 3]
    assert month_field(power["months"], "asset_count") == [3, 1, 1, 1]
    assert month_field(power["months"], "cumulative_tax_cents") == [2100, 4000, 7200, 11300]
    assert power["months"][0]["share_of_scope_tax_percent"] == 34.43
    assert power["months"][1]["adjustment_rate_percent"] == 5.0
    assert power["gross_taxable_cents"] == 114001
    assert power["taxable_adjustments_cents"] == -1000
    assert power["net_taxable_cents"] == 113001
    assert power["taxable_base_cents"] == 113001
    assert power["non_taxable_cents"] == 1001
    assert power["charges_total_cents"] == 114002
    assert power["tax_cents"] == 11300
    assert power["total_with_tax_cents"] == 125302
    assert power["charge_count"] == 15
    assert power["taxable_charge_count"] == 10
    assert power["non_taxable_charge_count"] == 5
    assert power["rental_cents"] == 110001
    assert power["late_cents"] == 1000
    assert power["damage_cents"] == 2000
    assert power["cleaning_cents"] == -1000
    assert power["delivery_cents"] == 1000
    assert power["other_cents"] == 1001
    assert power["direction"] == "growing"
    assert power["slope_cents_per_month"] == 730.0
    assert power["momentum_cents"] == 3300
    assert power["momentum_percent"] == 82.5
    assert power["peak_month"] == "2026-04"
    assert power["peak_tax_cents"] == 4100
    assert power["share_of_scope_tax_percent"] == 53.05
    assert power["effective_tax_rate_percent"] == 10.0
    assert power["average_tax_per_taxable_charge_cents"] == 1130.0
    assert power["tax_per_rental_cents"] == 5650.0
    assert power["reasons"] == [
        "tax_growing",
        "adjustments_present",
        "non_taxable_present",
        "charges_after_retirement",
    ]

    tool = categories["TOOL"]
    assert tool["rank"] == 2
    assert tool["registered_asset_count"] == 2
    assert tool["rental_count"] == 2
    assert month_field(tool["months"], "gross_taxable_cents") == [40000, 30000, 20000, 10000]
    assert month_field(tool["months"], "taxable_adjustments_cents") == [0, 0, -5000, 0]
    assert month_field(tool["months"], "net_taxable_cents") == [40000, 30000, 15000, 10000]
    # March base keeps SAW-1's 20000: IDLE-1's credit floors in its
    # own asset-month and shelters nothing.
    assert month_field(tool["months"], "taxable_base_cents") == [40000, 30000, 20000, 10000]
    assert month_field(tool["months"], "tax_cents") == [4000, 3000, 2000, 1000]
    assert tool["gross_taxable_cents"] == 100000
    assert tool["net_taxable_cents"] == 95000
    assert tool["taxable_base_cents"] == 100000
    assert tool["non_taxable_cents"] == 1000
    assert tool["charges_total_cents"] == 96000
    assert tool["tax_cents"] == 10000
    assert tool["direction"] == "declining"
    assert tool["slope_cents_per_month"] == -1000.0
    assert tool["momentum_cents"] == -4000
    assert tool["share_of_scope_tax_percent"] == 46.95
    assert tool["average_tax_per_taxable_charge_cents"] == 2000.0
    assert tool["reasons"] == [
        "tax_declining",
        "adjustments_present",
        "non_taxable_present",
        "base_floored",
    ]

    empty = categories["EMPTYCAT"]
    assert empty["rank"] == 3
    assert empty["registered_asset_count"] == 0
    assert empty["tax_cents"] == 0
    assert empty["direction"] == "insufficient_data"
    assert empty["reasons"] == ["no_charges", "empty_category"]


def test_fleet_months_and_reconciliation(world: Store) -> None:
    report = category_tax_trend_report(world, START, END, tax_percent=10)
    fleet = report["fleet_months"]
    assert month_field(fleet, "taxable_base_cents") == [61001, 49000, 52000, 51000]
    assert month_field(fleet, "tax_cents") == [6100, 4900, 5200, 5100]
    assert month_field(fleet, "unattributed_tax_cents") == [0, 778, 0, 0]
    assert month_field(fleet, "rental_count") == [3, 2, 3, 2]
    assert month_field(fleet, "customer_count") == [1, 1, 1, 1]
    assert month_field(fleet, "asset_count") == [4, 2, 3, 2]
    assert month_field(fleet, "active_category_count") == [2, 2, 2, 2]
    totals = report["totals"]
    assert totals["category_count"] == 3
    assert totals["active_category_count"] == 2
    assert totals["top_category"] == "POWER"
    assert totals["gross_taxable_cents"] == 214001
    assert totals["taxable_adjustments_cents"] == -6000
    assert totals["net_taxable_cents"] == 208001
    # Base sums the floored asset-months, so it exceeds the net by
    # IDLE-1's floored March credit.
    assert totals["taxable_base_cents"] == 213001
    assert totals["non_taxable_cents"] == 2001
    assert totals["charges_total_cents"] == 210002
    assert totals["tax_cents"] == 21300
    assert totals["total_with_tax_cents"] == 231302
    assert totals["charge_count"] == 21  # line incidences
    assert totals["window_charge_count"] == 21  # charge rows
    assert totals["window_rental_count"] == 5
    assert totals["unattributed_taxable_base_cents"] == 7777
    assert totals["unattributed_tax_cents"] == 778
    assert totals["unattributed_charges_total_cents"] == 8000
    assert totals["out_of_scope_tax_cents"] == 0
    assert totals["window_net_taxable_cents"] == 215778
    assert totals["window_taxable_base_cents"] == 220778
    assert totals["window_tax_cents"] == 22078
    assert totals["window_charges_total_cents"] == 218002
    assert totals["window_total_with_tax_cents"] == 240080
    assert totals["rental_cents"] == 210001
    assert totals["cleaning_cents"] == -6000
    assert totals["other_cents"] == 2001
    assert_payment_totals_reconcile(
        totals,
        "",
        "unattributed_",
        "out_of_scope_",
        keys=(
            "gross_taxable_cents",
            "taxable_adjustments_cents",
            "net_taxable_cents",
            "taxable_base_cents",
            "non_taxable_cents",
            "charges_total_cents",
            "tax_cents",
            "total_with_tax_cents",
        ),
    )
    assert totals["direction_counts"] == {
        "growing": 1,
        "stable": 0,
        "declining": 1,
        "insufficient_data": 1,
    }
    # Zero tax: totals with tax are the charges themselves.
    untaxed = category_tax_trend_report(world, START, END)
    assert untaxed["totals"]["tax_cents"] == 0
    assert untaxed["totals"]["total_with_tax_cents"] == 210002


def test_filters_limit_single_and_rows(world: Store) -> None:
    north = category_tax_trend_report(world, START, END, tax_percent=10, depot_code="NORTH")
    # Every category still appears; TOOL's lines are out of scope.
    assert month_field(north["categories"], "category_code") == ["POWER", "EMPTYCAT", "TOOL"]
    totals = north["totals"]
    assert totals["tax_cents"] == 11300
    assert totals["taxable_base_cents"] == 113001
    assert totals["active_category_count"] == 1
    assert totals["out_of_scope_tax_cents"] == 10000
    assert totals["out_of_scope_charges_total_cents"] == 96000
    assert (
        totals["tax_cents"] + totals["unattributed_tax_cents"] + totals["out_of_scope_tax_cents"]
        == totals["window_tax_cents"]
        == 22078
    )
    tool = category_tax_trend_report(world, START, END, tax_percent=10, category_code="TOOL")
    assert month_field(tool["categories"], "category_code") == ["TOOL"]
    assert tool["categories"][0]["rank"] == 2  # fleet rank kept
    assert tool["totals"]["tax_cents"] == 21300  # totals cover all

    limited = category_tax_trend_report(world, START, END, tax_percent=10, limit=1)
    assert month_field(limited["categories"], "category_code") == ["POWER"]
    assert limited["truncated"] is True
    assert limited["totals"]["tax_cents"] == 21300

    single = category_tax_trend(world, "TOOL", START, END, tax_percent=10)
    assert single["category"]["category_code"] == "TOOL"
    assert single["category"]["rank"] == 2
    assert single["tax_percent"] == 10
    with raises_code(NotFoundError, "category_not_found"):
        category_tax_trend(world, "HEAVY", START, END)

    rows = category_tax_trend_rows(category_tax_trend_report(world, START, END, tax_percent=10))
    assert len(rows) == 12
    assert rows[0]["category_code"] == "POWER"
    assert rows[0]["month"] == "2026-01"
    assert rows[0]["tax_cents"] == 2100
    assert sum(r["tax_cents"] for r in rows) == 21300
    assert sum(r["charges_total_cents"] for r in rows) == 210002
    with raises_code(ValidationError, "bad_report"):
        category_tax_trend_rows({"categories": [{"category_code": "X"}]})
    with raises_code(ValidationError, "bad_report"):
        category_tax_trend_rows({})


def test_partial_months_offset_and_empty(tmp_path: Path, world: Store) -> None:
    partial = category_tax_trend_report(
        world, "2026-01-15T00:00:00Z", "2026-02-15T00:00:00Z", tax_percent=10
    )
    assert month_field(partial["months"], "complete") == [False, False]
    # January charges fall before the window; February's count.
    assert partial["totals"]["window_taxable_base_cents"] == 56777
    assert partial["totals"]["window_tax_cents"] == 5678
    assert partial["totals"]["window_charges_total_cents"] == 56500
    assert partial["totals"]["window_charge_count"] == 6
    offset = category_tax_trend_report(
        world, "2026-01-01T02:00:00+02:00", "2026-05-01T02:00:00+02:00", tax_percent=10
    )
    assert offset["totals"]["window_tax_cents"] == 22078

    fresh = Store.open(tmp_path / "empty.db")
    try:
        empty = category_tax_trend_report(fresh, START, END, tax_percent=10)
    finally:
        fresh.close()
    assert empty["categories"] == []
    assert empty["totals"]["tax_cents"] == 0
    assert empty["totals"]["window_charge_count"] == 0


def test_validation(world: Store) -> None:
    assert_trend_validation(
        category_tax_trend_report, world, "2026-01-01T00:00:00Z", "2026-05-01T00:00:00Z"
    )
    for bad_tax in (-1, 101, True, 1.5, "10", 10**5000):
        with raises_code(ValidationError, "bad_int"):
            category_tax_trend_report(world, START, END, tax_percent=bad_tax)  # type: ignore[arg-type]
    for bad in (BrokenTz(), WideTz()):
        with raises_code(ValidationError, "bad_time"):
            category_tax_trend_report(world, datetime(2026, 1, 1, tzinfo=bad), END)
    with raises_code(NotFoundError, "depot_not_found"):
        category_tax_trend_report(world, START, END, depot_code="EAST")
    with raises_code(NotFoundError, "category_not_found"):
        category_tax_trend_report(world, START, END, category_code="HEAVY")
    with raises_code(ValidationError, "blank"):
        category_tax_trend_report(world, START, END, category_code="  ")
