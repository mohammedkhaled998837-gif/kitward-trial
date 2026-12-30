"""Customer tax trend: exact taxable months, flooring, filters, reconciliation."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from conftest import (
    BrokenTz,
    WideTz,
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
from kitward.customer_tax_trend import (
    customer_tax_trend,
    customer_tax_trend_report,
    customer_tax_trend_rows,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
END = datetime(2026, 5, 1, tzinfo=timezone.utc)


def _hire(store: Store, rental_id: int, customer: int, asset_ids: list[int], month: int) -> None:
    insert_returned_rental(
        store,
        rental_id,
        customer,
        asset_ids,
        checked_out_at=f"2026-{month:02d}-02T09:00:00Z",
        due_at=f"2026-{month:02d}-10T09:00:00Z",
        deposit_held_cents=0,
    )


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

    # ALPHA: taxable base grows 10k -> 40k; February carries a taxable
    # adjustment and a non-taxable other charge beside the base.
    _hire(store, 1, alpha, [gen], 1)
    insert_charge(store, 1, "rental", 10000, "2026-01-05T09:00:00Z")
    _hire(store, 2, alpha, [gen], 2)
    insert_charge(store, 2, "rental", 20000, "2026-02-05T09:00:00Z")
    insert_charge(store, 2, "late", 1000, "2026-02-06T09:00:00Z")
    insert_charge(store, 2, "cleaning", -1000, "2026-02-07T09:00:00Z")
    insert_charge(store, 2, "other", 500, "2026-02-08T09:00:00Z")
    _hire(store, 3, alpha, [gen], 3)
    insert_charge(store, 3, "rental", 30000, "2026-03-05T09:00:00Z")
    _hire(store, 4, alpha, [gen], 4)
    insert_charge(store, 4, "rental", 40000, "2026-04-05T09:00:00Z")

    # BETA: taxable base declines 40k -> 10k, no adjustments.
    for index, (month, base) in enumerate(((1, 40000), (2, 30000), (3, 20000), (4, 10000))):
        rental_id = 11 + index
        _hire(store, rental_id, beta, [saw], month)
        insert_charge(store, rental_id, "rental", base, f"2026-{month:02d}-05T09:00:00Z")

    # Blocked GAMMA, no lines: credits outweigh taxable charges, so the
    # base floors at zero and no tax credit is owed; other stays beside.
    _hire(store, 22, gamma, [], 2)
    insert_charge(store, 22, "rental", 2000, "2026-02-05T09:00:00Z")
    insert_charge(store, 22, "cleaning", -5000, "2026-02-06T09:00:00Z")
    insert_charge(store, 22, "other", 7777, "2026-02-07T09:00:00Z")

    # Charged after the window: excluded.
    _hire(store, 23, alpha, [gen], 5)
    insert_charge(store, 23, "rental", 999999, "2026-05-05T09:00:00Z")
    return store


def test_exact_months_trend_and_ranking(world: Store) -> None:
    before = audit_count(world)
    report = customer_tax_trend_report(world, START, END, tax_percent=10)
    assert audit_count(world) == before  # read-only
    assert report["tax_percent"] == 10
    assert month_field(report["customers"], "customer_code") == [
        "ALPHA",
        "BETA",
        "EMPTY",
        "GAMMA",
    ]
    customers = by_code(report["customers"], "customer_code")

    alpha = customers["ALPHA"]
    assert alpha["rank"] == 1  # tax and base tie BETA; code breaks it
    assert alpha["blocked"] is False
    assert alpha["credit_limit_cents"] == 50000
    assert month_field(alpha["months"], "gross_taxable_cents") == [10000, 21000, 30000, 40000]
    assert month_field(alpha["months"], "taxable_adjustments_cents") == [0, -1000, 0, 0]
    assert month_field(alpha["months"], "taxable_base_cents") == [10000, 20000, 30000, 40000]
    assert month_field(alpha["months"], "non_taxable_cents") == [0, 500, 0, 0]
    assert month_field(alpha["months"], "tax_cents") == [1000, 2000, 3000, 4000]
    assert month_field(alpha["months"], "total_with_tax_cents") == [11000, 22500, 33000, 44000]
    assert month_field(alpha["months"], "charge_count") == [1, 4, 1, 1]
    assert month_field(alpha["months"], "asset_count") == [1, 1, 1, 1]
    assert month_field(alpha["months"], "cumulative_tax_cents") == [1000, 3000, 6000, 10000]
    assert month_field(alpha["months"], "change_percent") == [None, 100.0, 50.0, 33.33]
    assert month_field(alpha["months"], "effective_tax_rate_percent") == [10.0] * 4
    assert alpha["months"][0]["share_of_scope_tax_percent"] == 20.0
    assert alpha["months"][1]["share_of_scope_tax_percent"] == 40.0
    assert alpha["months"][2]["trailing_3m_average_tax_cents"] == 2000.0
    assert alpha["gross_taxable_cents"] == 101000
    assert alpha["taxable_adjustments_cents"] == -1000
    assert alpha["net_taxable_cents"] == 100000
    assert alpha["taxable_base_cents"] == 100000
    assert alpha["non_taxable_cents"] == 500
    assert alpha["charges_total_cents"] == 100500
    assert alpha["tax_cents"] == 10000
    assert alpha["total_with_tax_cents"] == 110500
    assert alpha["charge_count"] == 7
    assert alpha["taxable_charge_count"] == 6
    assert alpha["non_taxable_charge_count"] == 1
    assert alpha["adjustment_count"] == 1
    assert alpha["rental_count"] == 4
    assert alpha["direction"] == "growing"
    assert alpha["slope_cents_per_month"] == 1000.0
    assert alpha["momentum_cents"] == 4000
    assert alpha["momentum_percent"] == 133.33
    assert alpha["peak_month"] == "2026-04"
    assert alpha["share_of_scope_tax_percent"] == 50.0
    assert alpha["effective_tax_rate_percent"] == 10.0
    assert alpha["taxable_share_percent"] == 99.5
    assert alpha["average_tax_per_taxable_charge_cents"] == 1666.67
    assert alpha["reasons"] == [
        "tax_growing",
        "taxable_adjustments_present",
        "non_taxable_present",
    ]
    kinds = by_code(alpha["by_kind"], "kind")
    assert kinds["rental"]["total_cents"] == 100000
    assert kinds["rental"]["taxable"] is True
    assert kinds["late"]["total_cents"] == 1000
    assert kinds["cleaning"]["adjustments_cents"] == -1000
    assert kinds["other"]["total_cents"] == 500
    assert kinds["other"]["taxable"] is False
    assert kinds["damage"]["charge_count"] == 0

    beta = customers["BETA"]
    assert beta["rank"] == 2
    assert month_field(beta["months"], "tax_cents") == [4000, 3000, 2000, 1000]
    assert beta["tax_cents"] == 10000
    assert beta["direction"] == "declining"
    assert beta["slope_cents_per_month"] == -1000.0
    assert beta["reasons"] == ["tax_declining"]

    gamma = customers["GAMMA"]
    assert gamma["blocked"] is True
    assert gamma["net_taxable_cents"] == -3000
    assert gamma["taxable_base_cents"] == 0  # floored, no tax credit
    assert gamma["tax_cents"] == 0
    assert gamma["non_taxable_cents"] == 7777
    assert gamma["charges_total_cents"] == 4777
    assert gamma["effective_tax_rate_percent"] is None
    assert gamma["direction"] == "insufficient_data"
    assert gamma["reasons"] == [
        "single_active_month",
        "credits_exceed_taxable",
        "taxable_adjustments_present",
        "non_taxable_present",
        "zero_tax",
        "blocked_customer",
    ]
    empty = customers["EMPTY"]
    assert empty["tax_cents"] == 0
    assert empty["peak_month"] is None
    assert empty["average_tax_per_taxable_charge_cents"] is None
    assert empty["reasons"] == ["no_charges"]


def test_fleet_months_and_reconciliation(world: Store) -> None:
    report = customer_tax_trend_report(world, START, END, tax_percent=10)
    fleet = report["fleet_months"]
    assert month_field(fleet, "tax_cents") == [5000, 5000, 5000, 5000]
    assert month_field(fleet, "taxable_base_cents") == [50000] * 4
    assert month_field(fleet, "net_taxable_cents") == [50000, 47000, 50000, 50000]
    assert month_field(fleet, "rental_count") == [2, 3, 2, 2]
    assert month_field(fleet, "active_customer_count") == [2, 3, 2, 2]
    totals = report["totals"]
    assert totals["customer_count"] == 4
    assert totals["active_customer_count"] == 3
    assert totals["gross_taxable_cents"] == 203000
    assert totals["taxable_adjustments_cents"] == -6000
    assert totals["net_taxable_cents"] == 197000
    assert totals["taxable_base_cents"] == 200000
    assert totals["non_taxable_cents"] == 8277
    assert totals["charges_total_cents"] == 205277
    assert totals["tax_cents"] == 20000
    assert totals["total_with_tax_cents"] == 225277
    assert totals["charge_count"] == 14
    assert totals["window_charge_count"] == 14
    assert totals["out_of_scope_tax_cents"] == 0
    assert totals["window_tax_cents"] == 20000
    assert totals["direction_counts"] == {
        "growing": 1,
        "stable": 0,
        "declining": 1,
        "insufficient_data": 2,
    }
    kinds = by_code(totals["by_kind"], "kind")
    assert kinds["rental"]["total_cents"] == 202000
    assert kinds["other"]["total_cents"] == 8277
    untaxed = customer_tax_trend_report(world, START, END)
    assert untaxed["totals"]["tax_cents"] == 0
    assert untaxed["totals"]["total_with_tax_cents"] == 205277


def test_filters_limit_single_and_rows(world: Store) -> None:
    north = customer_tax_trend_report(world, START, END, tax_percent=10, depot_code="NORTH")
    totals = north["totals"]
    assert totals["tax_cents"] == 10000
    # BETA's southern hires and GAMMA's line-less hire are out of scope.
    assert totals["out_of_scope_tax_cents"] == 10000
    assert totals["tax_cents"] + totals["out_of_scope_tax_cents"] == 20000
    assert totals["out_of_scope_net_taxable_cents"] == 97000
    tool = customer_tax_trend_report(world, START, END, tax_percent=10, category_code="TOOL")
    assert tool["totals"]["tax_cents"] == 10000

    only = customer_tax_trend_report(world, START, END, tax_percent=10, customer_code="BETA")
    assert month_field(only["customers"], "customer_code") == ["BETA"]
    assert only["customers"][0]["rank"] == 2  # fleet rank kept
    assert only["totals"]["tax_cents"] == 20000

    limited = customer_tax_trend_report(world, START, END, tax_percent=10, limit=2)
    assert month_field(limited["customers"], "customer_code") == ["ALPHA", "BETA"]
    assert limited["truncated"] is True
    assert limited["totals"]["tax_cents"] == 20000  # totals cover all

    single = customer_tax_trend(world, "BETA", START, END, tax_percent=10)
    assert single["customer"]["customer_code"] == "BETA"
    assert single["customer"]["rank"] == 2
    assert single["tax_percent"] == 10
    with raises_code(NotFoundError, "customer_not_found"):
        customer_tax_trend(world, "NOPE", START, END)

    rows = customer_tax_trend_rows(customer_tax_trend_report(world, START, END, tax_percent=10))
    assert len(rows) == 16
    assert rows[0]["customer_code"] == "ALPHA"
    assert rows[0]["month"] == "2026-01"
    assert rows[0]["tax_cents"] == 1000
    assert sum(r["tax_cents"] for r in rows) == 20000
    assert sum(r["taxable_base_cents"] for r in rows) == 200000
    with raises_code(ValidationError, "bad_report"):
        customer_tax_trend_rows({"customers": [{"customer_code": "X"}]})
    with raises_code(ValidationError, "bad_report"):
        customer_tax_trend_rows({})


def test_partial_months_offset_and_empty(tmp_path: Path, world: Store) -> None:
    partial = customer_tax_trend_report(
        world, "2026-01-15T00:00:00Z", "2026-02-15T00:00:00Z", tax_percent=10
    )
    assert month_field(partial["months"], "complete") == [False, False]
    # January charges on the 5th fall before the window; February's count.
    assert partial["totals"]["window_tax_cents"] == 5000
    assert partial["totals"]["window_charge_count"] == 8
    offset = customer_tax_trend_report(
        world, "2026-01-01T02:00:00+02:00", "2026-05-01T02:00:00+02:00", tax_percent=10
    )
    assert offset["totals"]["window_tax_cents"] == 20000

    fresh = Store.open(tmp_path / "empty.db")
    try:
        empty = customer_tax_trend_report(fresh, START, END, tax_percent=10)
    finally:
        fresh.close()
    assert empty["customers"] == []
    assert empty["totals"]["tax_cents"] == 0
    assert month_field(empty["fleet_months"], "tax_cents") == [0, 0, 0, 0]


def test_validation(world: Store) -> None:
    assert_trend_validation(
        customer_tax_trend_report, world, "2026-01-01T00:00:00Z", "2026-05-01T00:00:00Z"
    )
    for bad_tax in (-1, 101, True, 1.5, "10", 10**5000):
        with raises_code(ValidationError, "bad_int"):
            customer_tax_trend_report(world, START, END, tax_percent=bad_tax)  # type: ignore[arg-type]
    for bad in (BrokenTz(), WideTz()):
        with raises_code(ValidationError, "bad_time"):
            customer_tax_trend_report(world, datetime(2026, 1, 1, tzinfo=bad), END)
    with raises_code(NotFoundError, "customer_not_found"):
        customer_tax_trend_report(world, START, END, customer_code="NOPE")
    with raises_code(NotFoundError, "depot_not_found"):
        customer_tax_trend_report(world, START, END, depot_code="EAST")
    with raises_code(NotFoundError, "category_not_found"):
        customer_tax_trend_report(world, START, END, category_code="HEAVY")
