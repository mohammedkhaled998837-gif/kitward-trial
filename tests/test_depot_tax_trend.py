"""Depot tax trend: exact taxable months, flooring, split, reconciliation."""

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
from kitward.asset_tax_trend import asset_tax_trend_report
from kitward.depot_tax_trend import (
    depot_tax_trend,
    depot_tax_trend_report,
    depot_tax_trend_rows,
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
    east = insert_depot(store, "EAST", active=0)
    insert_depot(store, "EMPTY")
    power = insert_category(store, "POWER")
    tool = insert_category(store, "TOOL")
    customer = insert_customer(store, "CUST-1")
    gen1 = insert_asset(store, "GEN-1", north, power)
    gen2 = insert_asset(store, "GEN-2", north, power)
    old = insert_asset(store, "OLD-1", north, power, status="retired")
    saw = insert_asset(store, "SAW-1", south, tool)
    idle = insert_asset(store, "IDLE-1", south, tool)
    east_asset = insert_asset(store, "OLD-2", east, tool, status="retired")

    # NORTH (GEN-1): modelled tax grows; GEN-2/OLD-1 share January.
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

    # Shared January hire: GEN-2 takes each odd cent (earlier asset code).
    _hire(store, 21, customer, [old, gen2])
    insert_charge(store, 21, "rental", 10001, "2026-01-05T09:00:00Z")
    insert_charge(store, 21, "other", 1001, "2026-01-06T09:00:00Z")

    # SOUTH (SAW-1): modelled tax declines 4000 -> 1000.
    _hire(store, 11, customer, [saw])
    for month, amount in ((1, 40000), (2, 30000), (3, 20000), (4, 10000)):
        insert_charge(store, 11, "rental", amount, f"2026-{month:02d}-05T09:00:00Z")

    # IDLE-1: a credit-only March at SOUTH; its base floors at zero
    # and does not shelter SAW-1's taxable March at the same depot.
    _hire(store, 31, customer, [idle])
    insert_charge(store, 31, "cleaning", -5000, "2026-03-05T09:00:00Z")
    insert_charge(store, 31, "other", 1000, "2026-03-06T09:00:00Z")

    # Inactive EAST still charged once.
    _hire(store, 41, customer, [east_asset])
    insert_charge(store, 41, "rental", 10000, "2026-01-05T09:00:00Z")

    # No lines: unattributed, never guessed onto a depot.
    _hire(store, 22, customer, [])
    insert_charge(store, 22, "rental", 7777, "2026-02-05T09:00:00Z")
    return store


def test_exact_months_trend_and_ranking(world: Store) -> None:
    before = audit_count(world)
    report = depot_tax_trend_report(world, START, END, tax_percent=10)
    assert audit_count(world) == before  # read-only
    assert report["tax_percent"] == 10
    assert month_field(report["depots"], "depot_code") == ["NORTH", "SOUTH", "EAST", "EMPTY"]
    depots = by_code(report["depots"], "depot_code")

    north = depots["NORTH"]
    assert north["rank"] == 1
    assert north["active"] is True
    assert north["registered_asset_count"] == 3
    assert north["charged_asset_count"] == 3
    assert month_field(north["months"], "gross_taxable_cents") == [21001, 20000, 32000, 41000]
    assert month_field(north["months"], "taxable_adjustments_cents") == [0, -1000, 0, 0]
    assert month_field(north["months"], "net_taxable_cents") == [21001, 19000, 32000, 41000]
    assert month_field(north["months"], "taxable_base_cents") == [21001, 19000, 32000, 41000]
    assert month_field(north["months"], "non_taxable_cents") == [1501, -500, 0, 0]
    assert month_field(north["months"], "charges_total_cents") == [22502, 18500, 32000, 41000]
    assert month_field(north["months"], "tax_cents") == [2100, 1900, 3200, 4100]
    assert month_field(north["months"], "total_with_tax_cents") == [24602, 20400, 35200, 45100]
    assert month_field(north["months"], "charge_count") == [7, 3, 2, 3]
    assert month_field(north["months"], "rental_count") == [2, 1, 1, 1]
    assert month_field(north["months"], "asset_count") == [3, 1, 1, 1]
    assert month_field(north["months"], "cumulative_tax_cents") == [2100, 4000, 7200, 11300]
    assert month_field(north["months"], "change_percent") == [None, -9.52, 68.42, 28.13]
    assert north["months"][0]["share_of_scope_tax_percent"] == 29.58
    assert north["gross_taxable_cents"] == 114001
    assert north["taxable_adjustments_cents"] == -1000
    assert north["net_taxable_cents"] == 113001
    assert north["taxable_base_cents"] == 113001
    assert north["non_taxable_cents"] == 1001
    assert north["charges_total_cents"] == 114002
    assert north["tax_cents"] == 11300
    assert north["total_with_tax_cents"] == 125302
    assert north["charge_count"] == 15
    assert north["rental_cents"] == 110001
    assert north["cleaning_cents"] == -1000
    assert north["other_cents"] == 1001
    assert north["direction"] == "growing"
    assert north["slope_cents_per_month"] == 730.0
    assert north["momentum_cents"] == 3300
    assert north["momentum_percent"] == 82.5
    assert north["peak_month"] == "2026-04"
    assert north["peak_tax_cents"] == 4100
    assert north["share_of_scope_tax_percent"] == 50.67
    assert north["effective_tax_rate_percent"] == 10.0
    assert north["average_tax_per_taxable_charge_cents"] == 1130.0
    assert north["tax_per_rental_cents"] == 5650.0
    assert north["floored_asset_month_count"] == 0
    assert north["reasons"] == ["tax_growing", "adjustments_present", "non_taxable_present"]

    south = depots["SOUTH"]
    assert south["rank"] == 2
    assert month_field(south["months"], "tax_cents") == [4000, 3000, 2000, 1000]
    # March net is SAW-1 20000 plus IDLE-1's -5000 credit, but the
    # base floors per asset-month, so March tax stays SAW-1's 2000.
    assert month_field(south["months"], "net_taxable_cents") == [40000, 30000, 15000, 10000]
    assert month_field(south["months"], "taxable_base_cents") == [40000, 30000, 20000, 10000]
    assert south["gross_taxable_cents"] == 100000
    assert south["taxable_adjustments_cents"] == -5000
    assert south["net_taxable_cents"] == 95000
    assert south["taxable_base_cents"] == 100000
    assert south["non_taxable_cents"] == 1000
    assert south["charges_total_cents"] == 96000
    assert south["tax_cents"] == 10000
    assert south["direction"] == "declining"
    assert south["slope_cents_per_month"] == -1000.0
    assert south["momentum_cents"] == -4000
    assert south["floored_asset_month_count"] == 1
    assert south["reasons"] == [
        "tax_declining",
        "adjustments_present",
        "non_taxable_present",
        "base_floored",
    ]

    east = depots["EAST"]
    assert east["rank"] == 3
    assert east["active"] is False
    assert east["registered_asset_count"] == 1
    assert east["taxable_base_cents"] == 10000
    assert east["tax_cents"] == 1000
    assert east["direction"] == "insufficient_data"
    assert east["reasons"] == ["single_active_month", "inactive_depot_charges"]

    empty = depots["EMPTY"]
    assert empty["rank"] == 4
    assert empty["registered_asset_count"] == 0
    assert empty["tax_cents"] == 0
    assert empty["reasons"] == ["no_charges", "empty_depot"]


def test_fleet_months_and_reconciliation(world: Store) -> None:
    report = depot_tax_trend_report(world, START, END, tax_percent=10)
    fleet = report["fleet_months"]
    assert month_field(fleet, "taxable_base_cents") == [71001, 49000, 52000, 51000]
    assert month_field(fleet, "tax_cents") == [7100, 4900, 5200, 5100]
    assert month_field(fleet, "unattributed_tax_cents") == [0, 778, 0, 0]
    assert month_field(fleet, "rental_count") == [4, 2, 3, 2]
    assert month_field(fleet, "asset_count") == [5, 2, 3, 2]
    assert month_field(fleet, "active_depot_count") == [3, 2, 2, 2]
    totals = report["totals"]
    assert totals["depot_count"] == 4
    assert totals["active_depot_count"] == 3
    assert totals["top_depot"] == "NORTH"
    assert totals["floored_asset_month_count"] == 1
    assert totals["gross_taxable_cents"] == 224001
    assert totals["taxable_adjustments_cents"] == -6000
    assert totals["net_taxable_cents"] == 218001
    # Base sums the floored asset-months, so it exceeds the net by
    # IDLE-1's floored March credit.
    assert totals["taxable_base_cents"] == 223001
    assert totals["non_taxable_cents"] == 2001
    assert totals["charges_total_cents"] == 220002
    assert totals["tax_cents"] == 22300
    assert totals["total_with_tax_cents"] == 242302
    assert totals["charge_count"] == 22  # line incidences
    assert totals["window_charge_count"] == 21  # charge rows
    assert totals["window_rental_count"] == 6
    assert totals["unattributed_taxable_base_cents"] == 7777
    assert totals["unattributed_tax_cents"] == 778
    assert totals["unattributed_charges_total_cents"] == 7777
    assert totals["out_of_scope_tax_cents"] == 0
    assert totals["window_net_taxable_cents"] == 225778
    assert totals["window_taxable_base_cents"] == 230778
    assert totals["window_tax_cents"] == 23078
    assert totals["window_charges_total_cents"] == 227779
    assert totals["window_total_with_tax_cents"] == 250857
    assert totals["rental_cents"] == 220001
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
        "insufficient_data": 2,
    }
    # Depot tax is the asset report summed by home depot, exactly.
    assets = asset_tax_trend_report(world, START, END, tax_percent=10)["assets"]
    by_depot: dict[str, int] = {}
    for asset in assets:
        by_depot[asset["depot_code"]] = by_depot.get(asset["depot_code"], 0) + asset["tax_cents"]
    assert by_depot == {"NORTH": 11300, "SOUTH": 10000, "EAST": 1000}
    # Zero tax: totals with tax are the charges themselves.
    untaxed = depot_tax_trend_report(world, START, END)
    assert untaxed["totals"]["tax_cents"] == 0
    assert untaxed["totals"]["total_with_tax_cents"] == 220002


def test_filters_limit_single_and_rows(world: Store) -> None:
    power = depot_tax_trend_report(world, START, END, tax_percent=10, category_code="POWER")
    totals = power["totals"]
    assert totals["tax_cents"] == 11300  # NORTH assets only
    assert totals["taxable_base_cents"] == 113001
    assert totals["out_of_scope_tax_cents"] == 11000  # SOUTH + EAST
    assert totals["out_of_scope_taxable_base_cents"] == 110000
    assert totals["out_of_scope_charges_total_cents"] == 106000
    assert (
        totals["tax_cents"] + totals["unattributed_tax_cents"] + totals["out_of_scope_tax_cents"]
        == totals["window_tax_cents"]
        == 23078  # window tax never depends on the filter
    )
    south_only = depot_tax_trend_report(world, START, END, tax_percent=10, depot_code="SOUTH")
    assert month_field(south_only["depots"], "depot_code") == ["SOUTH"]
    assert south_only["depots"][0]["rank"] == 2  # fleet rank kept
    assert south_only["totals"]["tax_cents"] == 22300  # fleet totals kept

    limited = depot_tax_trend_report(world, START, END, tax_percent=10, limit=2)
    assert month_field(limited["depots"], "depot_code") == ["NORTH", "SOUTH"]
    assert limited["truncated"] is True
    assert limited["totals"]["tax_cents"] == 22300  # totals cover all

    single = depot_tax_trend(world, "EAST", START, END, tax_percent=10)
    assert single["depot"]["depot_code"] == "EAST"
    assert single["depot"]["rank"] == 3
    assert single["tax_percent"] == 10
    with raises_code(NotFoundError, "depot_not_found"):
        depot_tax_trend(world, "WEST", START, END)

    rows = depot_tax_trend_rows(depot_tax_trend_report(world, START, END, tax_percent=10))
    assert len(rows) == 16
    assert rows[0]["depot_code"] == "NORTH"
    assert rows[0]["month"] == "2026-01"
    assert rows[0]["tax_cents"] == 2100
    assert sum(r["tax_cents"] for r in rows) == 22300
    assert sum(r["charges_total_cents"] for r in rows) == 220002
    with raises_code(ValidationError, "bad_report"):
        depot_tax_trend_rows({"depots": [{"depot_code": "X"}]})
    with raises_code(ValidationError, "bad_report"):
        depot_tax_trend_rows({})


def test_partial_months_offset_and_empty(tmp_path: Path, world: Store) -> None:
    partial = depot_tax_trend_report(
        world, "2026-01-15T00:00:00Z", "2026-02-15T00:00:00Z", tax_percent=10
    )
    assert month_field(partial["months"], "complete") == [False, False]
    # January charges fall before the window; February's count.
    assert partial["totals"]["window_taxable_base_cents"] == 56777
    assert partial["totals"]["window_tax_cents"] == 5678
    assert partial["totals"]["window_charges_total_cents"] == 56277
    assert partial["totals"]["window_charge_count"] == 5
    offset = depot_tax_trend_report(
        world, "2026-01-01T02:00:00+02:00", "2026-05-01T02:00:00+02:00", tax_percent=10
    )
    assert offset["totals"]["window_tax_cents"] == 23078

    fresh = Store.open(tmp_path / "empty.db")
    try:
        empty = depot_tax_trend_report(fresh, START, END, tax_percent=10)
    finally:
        fresh.close()
    assert empty["depots"] == []
    assert empty["totals"]["tax_cents"] == 0
    assert empty["totals"]["window_charge_count"] == 0
    assert empty["totals"]["top_depot"] is None


def test_validation(world: Store) -> None:
    assert_trend_validation(
        depot_tax_trend_report, world, "2026-01-01T00:00:00Z", "2026-05-01T00:00:00Z"
    )
    for bad_tax in (-1, 101, True, 1.5, "10", 10**5000):
        with raises_code(ValidationError, "bad_int"):
            depot_tax_trend_report(world, START, END, tax_percent=bad_tax)  # type: ignore[arg-type]
    for bad in (BrokenTz(), WideTz()):
        with raises_code(ValidationError, "bad_time"):
            depot_tax_trend_report(world, datetime(2026, 1, 1, tzinfo=bad), END)
    with raises_code(NotFoundError, "depot_not_found"):
        depot_tax_trend_report(world, START, END, depot_code="WEST")
    with raises_code(ValidationError, "blank"):
        depot_tax_trend_report(world, START, END, depot_code="  ")
    with raises_code(NotFoundError, "category_not_found"):
        depot_tax_trend_report(world, START, END, category_code="HEAVY")
