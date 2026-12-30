"""Kit tax trend: exact taxable months, flooring, sharing, reconciliation."""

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
    insert_kit,
    insert_returned_rental,
    month_field,
    raises_code,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.kit_tax_trend import kit_tax_trend, kit_tax_trend_report, kit_tax_trend_rows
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
    power = insert_category(store, "POWER")
    tool = insert_category(store, "TOOL")
    customer = insert_customer(store, "CUST-1")
    gen = insert_asset(store, "GEN-1", north, power)
    drill = insert_asset(store, "DRILL-1", north, power)
    saw = insert_asset(store, "SAW-1", north, tool, status="retired")
    lone = insert_asset(store, "LONE-1", north, tool)
    # GEN-1 is shared: it counts in POWER-KIT and in GEN-KIT alike.
    insert_kit(store, "POWER-KIT", [gen, drill])
    insert_kit(store, "GEN-KIT", [gen])
    insert_kit(store, "SAW-KIT", [saw])
    insert_kit(store, "EMPTY-KIT", [])

    # Whole POWER-KIT hire, split half and half; tax grows.
    _hire(store, 1, customer, [gen, drill])
    insert_charge(store, 1, "rental", 20000, "2026-01-05T09:00:00Z")
    insert_charge(store, 1, "other", 1000, "2026-01-06T09:00:00Z")
    insert_charge(store, 1, "rental", 40000, "2026-02-05T09:00:00Z")
    insert_charge(store, 1, "cleaning", -2000, "2026-02-06T09:00:00Z")
    insert_charge(store, 1, "rental", 60000, "2026-03-05T09:00:00Z")
    insert_charge(store, 1, "rental", 80000, "2026-04-05T09:00:00Z")
    # At the window end: excluded.
    insert_charge(store, 1, "rental", 999999, "2026-05-01T00:00:00Z")

    # GEN-1 alone: whole GEN-KIT, partial POWER-KIT, odd cents whole.
    _hire(store, 2, customer, [gen])
    insert_charge(store, 2, "rental", 10001, "2026-01-07T09:00:00Z")

    # SAW-KIT: modelled tax declines 4000 -> 1000.
    _hire(store, 3, customer, [saw])
    for month, amount in ((1, 40000), (2, 30000), (3, 20000), (4, 10000)):
        insert_charge(store, 3, "rental", amount, f"2026-{month:02d}-05T09:00:00Z")

    # Unkitted credit-only March: base floors at zero, no tax credit.
    _hire(store, 4, customer, [lone])
    insert_charge(store, 4, "cleaning", -5000, "2026-03-05T09:00:00Z")
    insert_charge(store, 4, "other", 1000, "2026-03-06T09:00:00Z")

    # No lines: unattributed, never guessed onto a kit.
    _hire(store, 5, customer, [])
    insert_charge(store, 5, "rental", 7777, "2026-02-05T09:00:00Z")
    insert_charge(store, 5, "other", 223, "2026-02-06T09:00:00Z")
    return store


def test_exact_months_trend_and_ranking(world: Store) -> None:
    before = audit_count(world)
    report = kit_tax_trend_report(world, START, END, tax_percent=10)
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
    assert month_field(power["months"], "gross_taxable_cents") == [30001, 40000, 60000, 80000]
    assert month_field(power["months"], "taxable_adjustments_cents") == [0, -2000, 0, 0]
    assert month_field(power["months"], "net_taxable_cents") == [30001, 38000, 60000, 80000]
    assert month_field(power["months"], "taxable_base_cents") == [30001, 38000, 60000, 80000]
    assert month_field(power["months"], "non_taxable_cents") == [1000, 0, 0, 0]
    assert month_field(power["months"], "charges_total_cents") == [31001, 38000, 60000, 80000]
    assert month_field(power["months"], "tax_cents") == [3000, 3800, 6000, 8000]
    assert month_field(power["months"], "total_with_tax_cents") == [34001, 41800, 66000, 88000]
    # Incidences: each whole-kit charge counts once per component.
    assert month_field(power["months"], "charge_count") == [5, 4, 2, 2]
    assert month_field(power["months"], "whole_charge_count") == [2, 2, 1, 1]
    assert month_field(power["months"], "partial_charge_count") == [1, 0, 0, 0]
    assert month_field(power["months"], "cumulative_tax_cents") == [3000, 6800, 12800, 20800]
    assert month_field(power["months"], "change_percent") == [None, 26.67, 57.89, 33.33]
    assert power["months"][0]["share_of_attributed_tax_percent"] == 33.33
    assert power["gross_taxable_cents"] == 210001
    assert power["taxable_adjustments_cents"] == -2000
    assert power["net_taxable_cents"] == 208001
    assert power["taxable_base_cents"] == 208001
    assert power["non_taxable_cents"] == 1000
    assert power["charges_total_cents"] == 209001
    assert power["tax_cents"] == 20800
    assert power["total_with_tax_cents"] == 229801
    assert power["charge_count"] == 13
    assert power["taxable_charge_count"] == 11
    assert power["whole_charge_count"] == 6
    assert power["partial_charge_count"] == 1
    assert power["rental_cents"] == 210001
    assert power["cleaning_cents"] == -2000
    assert power["other_cents"] == 1000
    assert power["direction"] == "growing"
    assert power["slope_cents_per_month"] == 1720.0
    assert power["momentum_cents"] == 7200
    assert power["momentum_percent"] == 105.88
    assert power["peak_month"] == "2026-04"
    assert power["peak_tax_cents"] == 8000
    assert power["share_of_attributed_tax_percent"] == 49.88
    assert power["effective_tax_rate_percent"] == 10.0
    assert power["average_tax_per_taxable_charge_cents"] == 1890.91
    assert power["tax_per_rental_cents"] == 10400.0
    assert power["reasons"] == ["tax_growing", "adjustments_present", "non_taxable_present"]

    gen = kits["GEN-KIT"]
    assert gen["rank"] == 2
    # The shared component's share lands here in full as well.
    assert month_field(gen["months"], "net_taxable_cents") == [20001, 19000, 30000, 40000]
    assert month_field(gen["months"], "tax_cents") == [2000, 1900, 3000, 4000]
    # Every hire naming GEN-1 includes the whole one-component kit.
    assert month_field(gen["months"], "whole_charge_count") == [3, 2, 1, 1]
    assert month_field(gen["months"], "partial_charge_count") == [0, 0, 0, 0]
    assert gen["taxable_base_cents"] == 109001
    assert gen["tax_cents"] == 10900
    assert gen["charges_total_cents"] == 109501
    assert gen["direction"] == "growing"
    assert gen["slope_cents_per_month"] == 710.0
    assert gen["momentum_cents"] == 3100
    assert gen["momentum_percent"] == 79.49
    assert gen["share_of_attributed_tax_percent"] == 26.14
    assert gen["reasons"] == ["tax_growing", "adjustments_present", "non_taxable_present"]

    saw = kits["SAW-KIT"]
    assert saw["rank"] == 3
    assert month_field(saw["months"], "tax_cents") == [4000, 3000, 2000, 1000]
    assert saw["taxable_base_cents"] == 100000
    assert saw["tax_cents"] == 10000
    assert saw["direction"] == "declining"
    assert saw["slope_cents_per_month"] == -1000.0
    assert saw["momentum_cents"] == -4000
    assert saw["momentum_percent"] == -57.14
    assert saw["unrentable_components"] == 1
    assert saw["reasons"] == ["tax_declining", "unrentable_component"]

    empty = kits["EMPTY-KIT"]
    assert empty["rank"] == 4
    assert empty["empty"] is True
    assert empty["tax_cents"] == 0
    assert empty["direction"] == "insufficient_data"
    assert empty["reasons"] == ["no_charges", "empty"]


def test_fleet_months_and_reconciliation(world: Store) -> None:
    report = kit_tax_trend_report(world, START, END, tax_percent=10)
    fleet = report["fleet_months"]
    # Attributed months double-count the shared component by design.
    assert month_field(fleet, "taxable_base_cents") == [90002, 87000, 110000, 130000]
    assert month_field(fleet, "tax_cents") == [9000, 8700, 11000, 13000]
    assert month_field(fleet, "distinct_tax_cents") == [7000, 6800, 8000, 9000]
    assert month_field(fleet, "unkitted_tax_cents") == [0, 0, 0, 0]
    assert month_field(fleet, "unattributed_tax_cents") == [0, 778, 0, 0]
    assert month_field(fleet, "rental_count") == [3, 2, 2, 2]
    assert month_field(fleet, "active_kit_count") == [3, 3, 3, 3]
    totals = report["totals"]
    assert totals["kit_count"] == 4
    assert totals["active_kit_count"] == 3
    assert totals["empty_kits"] == 1
    assert totals["gross_taxable_cents"] == 420002
    assert totals["taxable_adjustments_cents"] == -3000
    assert totals["net_taxable_cents"] == 417002
    assert totals["taxable_base_cents"] == 417002
    assert totals["non_taxable_cents"] == 1500
    assert totals["charges_total_cents"] == 418502
    assert totals["tax_cents"] == 41700
    assert totals["total_with_tax_cents"] == 460202
    assert totals["charge_count"] == 24  # component incidences
    assert totals["window_charge_count"] == 15  # charge rows
    assert totals["window_rental_count"] == 5
    # Beside figures floor per asset-month, so they partition the
    # window even though attributed kit figures overlap.
    assert totals["distinct_taxable_base_cents"] == 308001
    assert totals["distinct_tax_cents"] == 30800
    assert totals["distinct_charges_total_cents"] == 309001
    assert totals["unkitted_net_taxable_cents"] == -5000
    assert totals["unkitted_taxable_base_cents"] == 0  # floored, no credit
    assert totals["unkitted_tax_cents"] == 0
    assert totals["unkitted_charges_total_cents"] == -4000
    assert totals["unattributed_taxable_base_cents"] == 7777
    assert totals["unattributed_tax_cents"] == 778
    assert totals["unattributed_charges_total_cents"] == 8000
    assert totals["window_gross_taxable_cents"] == 317778
    assert totals["window_taxable_adjustments_cents"] == -7000
    assert totals["window_net_taxable_cents"] == 310778
    assert totals["window_taxable_base_cents"] == 315778
    assert totals["window_non_taxable_cents"] == 2223
    assert totals["window_charges_total_cents"] == 313001
    assert totals["window_tax_cents"] == 31578
    assert totals["window_total_with_tax_cents"] == 344579
    assert totals["rental_cents"] == 420002
    assert totals["cleaning_cents"] == -3000
    assert totals["other_cents"] == 1500
    assert totals["rental_charge_count"] == 18
    assert totals["cleaning_charge_count"] == 3
    assert totals["other_charge_count"] == 3
    assert_payment_totals_reconcile(
        totals,
        "distinct_",
        "unkitted_",
        "unattributed_",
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
        "growing": 2,
        "stable": 0,
        "declining": 1,
        "insufficient_data": 1,
    }
    # Zero tax: totals with tax are the charges themselves.
    untaxed = kit_tax_trend_report(world, START, END)
    assert untaxed["totals"]["tax_cents"] == 0
    assert untaxed["totals"]["total_with_tax_cents"] == 418502
    assert untaxed["totals"]["window_tax_cents"] == 0


def test_filter_limit_single_and_rows(world: Store) -> None:
    filtered = kit_tax_trend_report(world, START, END, tax_percent=10, kit_code="GEN-KIT")
    assert month_field(filtered["kits"], "kit_code") == ["GEN-KIT"]
    assert filtered["kits"][0]["rank"] == 2  # fleet rank kept
    assert filtered["totals"]["tax_cents"] == 41700  # totals cover all

    limited = kit_tax_trend_report(world, START, END, tax_percent=10, limit=2)
    assert month_field(limited["kits"], "kit_code") == ["POWER-KIT", "GEN-KIT"]
    assert limited["truncated"] is True
    assert limited["totals"]["tax_cents"] == 41700

    single = kit_tax_trend(world, "SAW-KIT", START, END, tax_percent=10)
    assert single["kit"]["kit_code"] == "SAW-KIT"
    assert single["kit"]["rank"] == 3
    assert single["tax_percent"] == 10
    with raises_code(NotFoundError, "kit_not_found"):
        kit_tax_trend(world, "NOPE-KIT", START, END)
    with raises_code(NotFoundError, "kit_not_found"):
        kit_tax_trend_report(world, START, END, kit_code="NOPE-KIT")
    with raises_code(ValidationError, "blank"):
        kit_tax_trend_report(world, START, END, kit_code="  ")

    rows = kit_tax_trend_rows(kit_tax_trend_report(world, START, END, tax_percent=10))
    assert len(rows) == 16
    assert rows[0]["kit_code"] == "POWER-KIT"
    assert rows[0]["month"] == "2026-01"
    assert rows[0]["tax_cents"] == 3000
    assert sum(r["tax_cents"] for r in rows) == 41700
    assert sum(r["charges_total_cents"] for r in rows) == 418502
    with raises_code(ValidationError, "bad_report"):
        kit_tax_trend_rows({"kits": [{"kit_code": "X"}]})
    with raises_code(ValidationError, "bad_report"):
        kit_tax_trend_rows({})


def test_partial_months_offset_and_empty(tmp_path: Path, world: Store) -> None:
    partial = kit_tax_trend_report(
        world, "2026-01-15T00:00:00Z", "2026-02-15T00:00:00Z", tax_percent=10
    )
    assert month_field(partial["months"], "complete") == [False, False]
    # January charges fall before the window; February's count.
    assert partial["totals"]["window_taxable_base_cents"] == 75777
    assert partial["totals"]["window_tax_cents"] == 7578
    assert partial["totals"]["window_charges_total_cents"] == 76000
    assert partial["totals"]["window_charge_count"] == 5
    offset = kit_tax_trend_report(
        world, "2026-01-01T02:00:00+02:00", "2026-05-01T02:00:00+02:00", tax_percent=10
    )
    assert offset["totals"]["window_tax_cents"] == 31578

    fresh = Store.open(tmp_path / "empty.db")
    try:
        empty = kit_tax_trend_report(fresh, START, END, tax_percent=10)
    finally:
        fresh.close()
    assert empty["kits"] == []
    assert empty["totals"]["tax_cents"] == 0
    assert empty["totals"]["window_charge_count"] == 0


def test_validation(world: Store) -> None:
    assert_trend_validation(
        kit_tax_trend_report, world, "2026-01-01T00:00:00Z", "2026-05-01T00:00:00Z"
    )
    for bad_tax in (-1, 101, True, 1.5, "10", 10**5000):
        with raises_code(ValidationError, "bad_int"):
            kit_tax_trend_report(world, START, END, tax_percent=bad_tax)  # type: ignore[arg-type]
    for bad in (BrokenTz(), WideTz()):
        with raises_code(ValidationError, "bad_time"):
            kit_tax_trend_report(world, datetime(2026, 1, 1, tzinfo=bad), END)
