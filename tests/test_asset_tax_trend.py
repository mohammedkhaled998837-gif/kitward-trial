"""Asset tax trend: exact taxable months, flooring, split, reconciliation."""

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
from kitward.asset_tax_trend import (
    asset_tax_trend,
    asset_tax_trend_report,
    asset_tax_trend_rows,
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
    customer = insert_customer(store, "CUST-1")
    gen1 = insert_asset(store, "GEN-1", north, power)
    gen2 = insert_asset(store, "GEN-2", north, power)
    saw = insert_asset(store, "SAW-1", south, tool)
    old = insert_asset(store, "OLD-1", north, power, status="retired")
    idle = insert_asset(store, "IDLE-1", south, tool)

    # GEN-1: modelled tax grows 1100 -> 4100 at 10%.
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

    # SAW-1: modelled tax declines 4000 -> 1000.
    _hire(store, 11, customer, [saw])
    for month, amount in ((1, 40000), (2, 30000), (3, 20000), (4, 10000)):
        insert_charge(store, 11, "rental", amount, f"2026-{month:02d}-05T09:00:00Z")

    # Shared January hire: GEN-2 takes each odd cent (earlier asset code).
    _hire(store, 21, customer, [old, gen2])
    insert_charge(store, 21, "rental", 10001, "2026-01-05T09:00:00Z")
    insert_charge(store, 21, "other", 1001, "2026-01-06T09:00:00Z")

    # IDLE-1: a credit-only March; the base floors at zero, no tax credit.
    _hire(store, 31, customer, [idle])
    insert_charge(store, 31, "cleaning", -5000, "2026-03-05T09:00:00Z")
    insert_charge(store, 31, "other", 1000, "2026-03-06T09:00:00Z")

    # No lines: unattributed, never guessed onto an asset.
    _hire(store, 22, customer, [])
    insert_charge(store, 22, "rental", 7777, "2026-02-05T09:00:00Z")
    insert_charge(store, 22, "other", 223, "2026-02-06T09:00:00Z")
    return store


def test_exact_months_trend_and_ranking(world: Store) -> None:
    before = audit_count(world)
    report = asset_tax_trend_report(world, START, END, tax_percent=10)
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
    assert gen["rank"] == 1
    assert month_field(gen["months"], "gross_taxable_cents") == [11000, 20000, 32000, 41000]
    assert month_field(gen["months"], "taxable_adjustments_cents") == [0, -1000, 0, 0]
    assert month_field(gen["months"], "net_taxable_cents") == [11000, 19000, 32000, 41000]
    assert month_field(gen["months"], "taxable_base_cents") == [11000, 19000, 32000, 41000]
    assert month_field(gen["months"], "non_taxable_cents") == [500, -500, 0, 0]
    assert month_field(gen["months"], "charges_total_cents") == [11500, 18500, 32000, 41000]
    assert month_field(gen["months"], "tax_cents") == [1100, 1900, 3200, 4100]
    assert month_field(gen["months"], "total_with_tax_cents") == [12600, 20400, 35200, 45100]
    assert month_field(gen["months"], "charge_count") == [3, 3, 2, 3]
    assert month_field(gen["months"], "cumulative_tax_cents") == [1100, 3000, 6200, 10300]
    assert month_field(gen["months"], "change_percent") == [None, 72.73, 68.42, 28.13]
    assert gen["months"][0]["share_of_scope_tax_percent"] == 18.03
    assert gen["months"][1]["adjustment_rate_percent"] == 5.0
    assert gen["months"][3]["zero_count"] == 1
    assert gen["gross_taxable_cents"] == 104000
    assert gen["taxable_adjustments_cents"] == -1000
    assert gen["net_taxable_cents"] == 103000
    assert gen["taxable_base_cents"] == 103000
    assert gen["non_taxable_cents"] == 0
    assert gen["charges_total_cents"] == 103000
    assert gen["tax_cents"] == 10300
    assert gen["total_with_tax_cents"] == 113300
    assert gen["charge_count"] == 11
    assert gen["taxable_charge_count"] == 8
    assert gen["non_taxable_charge_count"] == 3
    assert gen["rental_cents"] == 100000
    assert gen["late_cents"] == 1000
    assert gen["damage_cents"] == 2000
    assert gen["cleaning_cents"] == -1000
    assert gen["delivery_cents"] == 1000
    assert gen["other_cents"] == 0
    assert gen["other_charge_count"] == 3
    assert gen["direction"] == "growing"
    assert gen["slope_cents_per_month"] == 1030.0
    assert gen["momentum_cents"] == 4300
    assert gen["momentum_percent"] == 143.33
    assert gen["peak_month"] == "2026-04"
    assert gen["peak_tax_cents"] == 4100
    assert gen["share_of_scope_tax_percent"] == 48.36
    assert gen["effective_tax_rate_percent"] == 10.0
    assert gen["average_tax_per_taxable_charge_cents"] == 1287.5
    assert gen["reasons"] == ["tax_growing", "adjustments_present", "non_taxable_present"]

    saw = assets["SAW-1"]
    assert saw["rank"] == 2
    assert month_field(saw["months"], "tax_cents") == [4000, 3000, 2000, 1000]
    assert saw["taxable_base_cents"] == 100000
    assert saw["tax_cents"] == 10000
    assert saw["direction"] == "declining"
    assert saw["slope_cents_per_month"] == -1000.0
    assert saw["momentum_cents"] == -4000
    assert saw["momentum_percent"] == -57.14
    assert saw["reasons"] == ["tax_declining"]

    gen2 = assets["GEN-2"]
    assert gen2["taxable_base_cents"] == 5001  # odd cent, first line
    assert gen2["tax_cents"] == 500
    assert gen2["non_taxable_cents"] == 501
    assert gen2["charges_total_cents"] == 5502
    assert gen2["total_with_tax_cents"] == 6002
    assert gen2["direction"] == "insufficient_data"
    assert gen2["reasons"] == ["single_active_month", "non_taxable_present"]
    old = assets["OLD-1"]
    assert old["taxable_base_cents"] == 5000
    assert old["tax_cents"] == 500
    assert old["reasons"] == [
        "single_active_month",
        "non_taxable_present",
        "charges_after_retirement",
    ]
    idle = assets["IDLE-1"]
    assert idle["net_taxable_cents"] == -5000
    assert idle["taxable_base_cents"] == 0  # floored, never a tax credit
    assert idle["tax_cents"] == 0
    assert idle["charges_total_cents"] == -4000
    assert idle["peak_tax_cents"] == 0
    assert idle["reasons"] == [
        "single_active_month",
        "no_tax_due",
        "adjustments_present",
        "non_taxable_present",
        "base_floored",
    ]


def test_fleet_months_and_reconciliation(world: Store) -> None:
    report = asset_tax_trend_report(world, START, END, tax_percent=10)
    fleet = report["fleet_months"]
    assert month_field(fleet, "taxable_base_cents") == [61001, 49000, 52000, 51000]
    assert month_field(fleet, "tax_cents") == [6100, 4900, 5200, 5100]
    assert month_field(fleet, "unattributed_tax_cents") == [0, 778, 0, 0]
    assert month_field(fleet, "rental_count") == [3, 2, 3, 2]
    assert month_field(fleet, "active_asset_count") == [4, 2, 3, 2]
    totals = report["totals"]
    assert totals["asset_count"] == 5
    assert totals["active_asset_count"] == 5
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
    assert totals["charge_count"] == 21  # asset incidences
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
    assert totals["rental_charge_count"] == 10
    assert totals["other_charge_count"] == 6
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
        "insufficient_data": 3,
    }
    # Zero tax: totals with tax are the charges themselves.
    untaxed = asset_tax_trend_report(world, START, END)
    assert untaxed["totals"]["tax_cents"] == 0
    assert untaxed["totals"]["total_with_tax_cents"] == 210002


def test_filters_limit_single_and_rows(world: Store) -> None:
    north = asset_tax_trend_report(world, START, END, tax_percent=10, depot_code="NORTH")
    assert month_field(north["assets"], "asset_code") == ["GEN-1", "GEN-2", "OLD-1"]
    totals = north["totals"]
    assert totals["tax_cents"] == 11300
    assert totals["taxable_base_cents"] == 113001
    assert totals["out_of_scope_tax_cents"] == 10000
    assert totals["out_of_scope_charges_total_cents"] == 96000
    assert (
        totals["tax_cents"] + totals["unattributed_tax_cents"] + totals["out_of_scope_tax_cents"]
        == totals["window_tax_cents"]
        == 22078
    )
    tool = asset_tax_trend_report(world, START, END, tax_percent=10, category_code="TOOL")
    assert month_field(tool["assets"], "asset_code") == ["SAW-1", "IDLE-1"]
    assert tool["totals"]["tax_cents"] == 10000

    limited = asset_tax_trend_report(world, START, END, tax_percent=10, limit=2)
    assert month_field(limited["assets"], "asset_code") == ["GEN-1", "SAW-1"]
    assert limited["truncated"] is True
    assert limited["totals"]["tax_cents"] == 21300  # totals cover all

    single = asset_tax_trend(world, "SAW-1", START, END, tax_percent=10)
    assert single["asset"]["asset_code"] == "SAW-1"
    assert single["asset"]["rank"] == 2
    assert single["tax_percent"] == 10
    with raises_code(NotFoundError, "asset_not_found"):
        asset_tax_trend(world, "NOPE-1", START, END)

    rows = asset_tax_trend_rows(asset_tax_trend_report(world, START, END, tax_percent=10))
    assert len(rows) == 20
    assert rows[0]["asset_code"] == "GEN-1"
    assert rows[0]["month"] == "2026-01"
    assert rows[0]["tax_cents"] == 1100
    assert sum(r["tax_cents"] for r in rows) == 21300
    assert sum(r["charges_total_cents"] for r in rows) == 210002
    with raises_code(ValidationError, "bad_report"):
        asset_tax_trend_rows({"assets": [{"asset_code": "X"}]})
    with raises_code(ValidationError, "bad_report"):
        asset_tax_trend_rows({})


def test_partial_months_offset_and_empty(tmp_path: Path, world: Store) -> None:
    partial = asset_tax_trend_report(
        world, "2026-01-15T00:00:00Z", "2026-02-15T00:00:00Z", tax_percent=10
    )
    assert month_field(partial["months"], "complete") == [False, False]
    # January charges fall before the window; February's count.
    assert partial["totals"]["window_taxable_base_cents"] == 56777
    assert partial["totals"]["window_tax_cents"] == 5678
    assert partial["totals"]["window_charges_total_cents"] == 56500
    assert partial["totals"]["window_charge_count"] == 6
    offset = asset_tax_trend_report(
        world, "2026-01-01T02:00:00+02:00", "2026-05-01T02:00:00+02:00", tax_percent=10
    )
    assert offset["totals"]["window_tax_cents"] == 22078

    fresh = Store.open(tmp_path / "empty.db")
    try:
        empty = asset_tax_trend_report(fresh, START, END, tax_percent=10)
    finally:
        fresh.close()
    assert empty["assets"] == []
    assert empty["totals"]["tax_cents"] == 0
    assert empty["totals"]["window_charge_count"] == 0


def test_validation(world: Store) -> None:
    assert_trend_validation(
        asset_tax_trend_report, world, "2026-01-01T00:00:00Z", "2026-05-01T00:00:00Z"
    )
    for bad_tax in (-1, 101, True, 1.5, "10", 10**5000):
        with raises_code(ValidationError, "bad_int"):
            asset_tax_trend_report(world, START, END, tax_percent=bad_tax)  # type: ignore[arg-type]
    for bad in (BrokenTz(), WideTz()):
        with raises_code(ValidationError, "bad_time"):
            asset_tax_trend_report(world, datetime(2026, 1, 1, tzinfo=bad), END)
    with raises_code(NotFoundError, "depot_not_found"):
        asset_tax_trend_report(world, START, END, depot_code="EAST")
    with raises_code(NotFoundError, "category_not_found"):
        asset_tax_trend_report(world, START, END, category_code="HEAVY")
