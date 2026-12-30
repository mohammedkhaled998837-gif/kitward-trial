"""Profit waterfall: exact walk, margins, depots, months and memos."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from conftest import (
    audit_count,
    insert_asset,
    insert_category,
    insert_charge,
    insert_customer,
    insert_depot,
    insert_maintenance_order,
    insert_payment,
    insert_purchase_order,
    insert_returned_rental,
    insert_vendor,
    raises_code,
)
from kitward import profit_waterfall, reports
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

START = datetime(2026, 2, 1, tzinfo=timezone.utc)
END = datetime(2026, 4, 1, tzinfo=timezone.utc)


def _rental(store: Store, rental_id: int, customer_id: int, asset_ids: list[int]) -> None:
    insert_returned_rental(
        store,
        rental_id,
        customer_id,
        asset_ids,
        checked_out_at="2026-02-02T09:00:00Z",
        due_at="2026-02-09T09:00:00Z",
        deposit_held_cents=0,
    )


@pytest.fixture()
def world(store: Store) -> Store:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    insert_depot(store, "EAST", active=0)
    power = insert_category(store, "POWER")
    lift = insert_category(store, "LIFT")
    gen = insert_asset(store, "GEN-1", north, power)
    saw = insert_asset(store, "SAW-1", south, lift)
    alpha = insert_customer(store, "ALPHA")
    beta = insert_customer(store, "BETA")

    _rental(store, 1, alpha, [gen])
    insert_charge(store, 1, "rental", 60000, "2026-02-05T09:00:00Z")
    insert_charge(store, 1, "late", 10000, "2026-02-06T09:00:00Z")
    insert_charge(store, 1, "damage", -5000, "2026-02-07T09:00:00Z")
    _rental(store, 2, beta, [saw])
    insert_charge(store, 2, "rental", 30000, "2026-02-05T09:00:00Z")
    insert_charge(store, 2, "delivery", 2000, "2026-02-05T10:00:00Z")
    insert_charge(store, 2, "delivery", -2000, "2026-02-08T09:00:00Z")
    # Outside the half-open window on both sides: never counted.
    insert_charge(store, 2, "rental", 999999, "2026-01-31T23:59:59Z")
    insert_charge(store, 2, "rental", 888888, "2026-04-01T00:00:00Z")
    # Cross-depot: 10,001 splits 5,001 to NORTH/GEN-1, 5,000 to SOUTH.
    _rental(store, 3, alpha, [gen, saw])
    insert_charge(store, 3, "rental", 10001, "2026-03-10T09:00:00Z")
    # No lines: unattributed revenue, whole in the fleet walk.
    _rental(store, 4, beta, [])
    insert_charge(store, 4, "other", 777, "2026-03-11T09:00:00Z")

    insert_maintenance_order(
        store, gen, "2026-02-10T09:00:00Z", "done", 12000, ends_at="2026-02-11T09:00:00Z"
    )
    insert_maintenance_order(
        store, saw, "2026-03-15T09:00:00Z", "done", 3000, ends_at="2026-03-16T09:00:00Z"
    )
    insert_maintenance_order(
        store, gen, "2026-02-20T09:00:00Z", "scheduled", 9999, ends_at="2026-02-21T09:00:00Z"
    )
    insert_maintenance_order(
        store, saw, "2026-03-20T09:00:00Z", "in_progress", 1111, ends_at="2026-03-21T09:00:00Z"
    )
    insert_maintenance_order(
        store, gen, "2026-01-15T09:00:00Z", "done", 7777, ends_at="2026-01-16T09:00:00Z"
    )
    insert_maintenance_order(
        store, saw, "2026-02-12T09:00:00Z", "cancelled", 5555, ends_at="2026-02-13T09:00:00Z"
    )

    insert_payment(store, alpha, 1, "writeoff", 4000, "2026-02-20T09:00:00Z")
    insert_payment(store, beta, 2, "writeoff", 1000, "2026-03-25T09:00:00Z")
    insert_payment(store, alpha, 1, "writeoff", 999, "2026-01-20T09:00:00Z")
    insert_payment(store, alpha, 1, "payment", 50000, "2026-02-15T09:00:00Z")
    insert_payment(store, beta, 2, "refund", 3000, "2026-02-16T09:00:00Z", note="goodwill cash")
    insert_payment(store, alpha, 1, "refund", 20000, "2026-02-17T09:00:00Z", note="Deposit refund")
    insert_payment(store, alpha, 1, "deposit", 50000, "2026-02-02T09:00:00Z")

    vendor = insert_vendor(store, "VEND-1", "Vendor One")
    insert_purchase_order(
        store,
        vendor,
        power,
        status="placed",
        ordered_at="2026-02-12T09:00:00Z",
        quantity=2,
        received=0,
        unit_cost_cents=25000,
    )
    insert_purchase_order(
        store,
        vendor,
        lift,
        status="received",
        ordered_at="2026-03-12T09:00:00Z",
        quantity=1,
        received=1,
        unit_cost_cents=7000,
    )
    insert_purchase_order(
        store,
        vendor,
        power,
        status="draft",
        ordered_at="2026-02-12T09:00:00Z",
        quantity=1,
        received=0,
        unit_cost_cents=999,
    )
    return store


def _by_code(rows: list[dict[str, Any]], key: str) -> dict[str, dict[str, Any]]:
    return {str(row[key]): row for row in rows}


def test_waterfall_exact(world: Store) -> None:
    report = profit_waterfall.profit_waterfall(world, START, END)
    assert report["starts_at"] == "2026-02-01T00:00:00Z"
    assert report["ends_at"] == "2026-04-01T00:00:00Z"
    assert report["band"] == "profitable"
    assert report["flags"] == ["writeoffs_present"]
    assert report["totals"] == {
        "gross_billed_revenue_cents": 112778,
        "credits_cents": 7000,
        "net_revenue_cents": 105778,
        "maintenance_cost_cents": 15000,
        "gross_profit_cents": 90778,
        "writeoff_cents": 5000,
        "operating_profit_cents": 85778,
        "total_deductions_cents": 27000,
        "credit_rate_percent": 6.21,
        "maintenance_percent_of_net_revenue": 14.18,
        "writeoff_percent_of_net_revenue": 4.73,
        "gross_margin_percent": 85.82,
        "operating_margin_percent": 81.09,
        "deductions_percent_of_gross": 23.94,
        "charge_count": 8,
        "gross_charge_count": 6,
        "credit_charge_count": 2,
        "rental_count": 4,
        "maintenance_orders": 2,
        "writeoff_count": 2,
        "unattributed_cents": 777,
        "depot_count": 3,
        "month_count": 2,
    }
    steps = report["steps"]
    assert [step["step"] for step in steps] == [
        "gross_billed_revenue",
        "credits",
        "net_revenue",
        "maintenance_cost",
        "gross_profit",
        "writeoffs",
        "operating_profit",
    ]
    assert [step["amount_cents"] for step in steps] == [
        112778,
        -7000,
        105778,
        -15000,
        90778,
        -5000,
        85778,
    ]
    assert [step["cumulative_cents"] for step in steps] == [
        112778,
        105778,
        105778,
        90778,
        90778,
        85778,
        85778,
    ]
    assert [step["percent_of_gross_billed"] for step in steps] == [
        100.0,
        -6.21,
        93.79,
        -13.3,
        80.49,
        -4.43,
        76.06,
    ]
    assert steps[0]["percent_of_net_revenue"] == 106.62
    assert steps[-1]["kind"] == "total"


def test_reconciles_with_revenue_and_depot_profit(world: Store) -> None:
    report = profit_waterfall.profit_waterfall(world, START, END)
    revenue = reports.revenue(world, START, END)
    assert report["totals"]["net_revenue_cents"] == revenue["total_cents"] == 105778
    assert report["totals"]["charge_count"] == revenue["charge_count"] == 8
    profit = reports.depot_profit(world, START, END)
    assert profit["totals"]["revenue_cents"] == 105778
    assert profit["totals"]["maintenance_cost_cents"] == 15000
    # Depot profit stops at gross profit; write-offs sit below it.
    assert profit["totals"]["profit_cents"] == report["totals"]["gross_profit_cents"] == 90778


def test_by_depot_exact_and_reconciling(world: Store) -> None:
    report = profit_waterfall.profit_waterfall(world, START, END)
    depots = _by_code(report["by_depot"], "depot_code")
    assert list(depots) == ["EAST", "NORTH", "SOUTH", "unattributed"]
    north = depots["NORTH"]
    assert north["rank"] == 1
    assert north["gross_billed_revenue_cents"] == 75001
    assert north["credits_cents"] == 5000
    assert north["net_revenue_cents"] == 70001
    assert north["maintenance_cost_cents"] == 12000
    assert north["gross_profit_cents"] == 58001
    assert north["writeoff_cents"] == 0
    assert north["operating_profit_cents"] == 58001
    assert north["credit_rate_percent"] == 6.67
    assert north["gross_margin_percent"] == 82.86
    assert north["share_of_operating_profit_percent"] == 67.62
    south = depots["SOUTH"]
    assert south["rank"] == 2
    assert south["gross_billed_revenue_cents"] == 37000
    assert south["credits_cents"] == 2000
    assert south["net_revenue_cents"] == 35000
    assert south["operating_profit_cents"] == 32000
    assert south["gross_margin_percent"] == 91.43
    assert south["share_of_operating_profit_percent"] == 37.31
    unattributed = depots["unattributed"]
    assert unattributed["active"] is None
    assert unattributed["net_revenue_cents"] == 777
    # Write-offs name a customer, not a depot: they land here whole.
    assert unattributed["writeoff_cents"] == 5000
    assert unattributed["operating_profit_cents"] == -4223
    assert unattributed["share_of_operating_profit_percent"] == -4.92
    east = depots["EAST"]
    assert east["active"] is False
    assert east["operating_profit_cents"] == 0
    assert east["operating_margin_percent"] is None
    for key in (
        "gross_billed_revenue_cents",
        "credits_cents",
        "net_revenue_cents",
        "maintenance_cost_cents",
        "gross_profit_cents",
        "writeoff_cents",
        "operating_profit_cents",
    ):
        assert sum(row[key] for row in report["by_depot"]) == report["totals"][key]


def test_by_month_and_kind_exact(world: Store) -> None:
    report = profit_waterfall.profit_waterfall(world, START, END)
    months = _by_code(report["by_month"], "month")
    assert list(months) == ["2026-02", "2026-03"]
    february = months["2026-02"]
    assert february["gross_billed_revenue_cents"] == 102000
    assert february["credits_cents"] == 7000
    assert february["net_revenue_cents"] == 95000
    assert february["maintenance_cost_cents"] == 12000
    assert february["writeoff_cents"] == 4000
    assert february["operating_profit_cents"] == 79000
    assert february["operating_margin_percent"] == 83.16
    assert february["credit_rate_percent"] == 6.86
    march = months["2026-03"]
    assert march["gross_billed_revenue_cents"] == 10778
    assert march["credits_cents"] == 0
    assert march["maintenance_cost_cents"] == 3000
    assert march["maintenance_percent_of_net_revenue"] == 27.83
    assert march["operating_profit_cents"] == 6778
    assert march["operating_margin_percent"] == 62.89
    assert (
        february["operating_profit_cents"] + march["operating_profit_cents"]
        == report["totals"]["operating_profit_cents"]
    )

    kinds = _by_code(report["by_kind"], "kind")
    assert list(kinds) == ["rental", "late", "damage", "cleaning", "delivery", "other"]
    assert kinds["rental"]["gross_cents"] == 100001
    assert kinds["rental"]["net_cents"] == 100001
    assert kinds["rental"]["share_of_gross_percent"] == 88.67
    assert kinds["rental"]["share_of_net_percent"] == 94.54
    assert kinds["late"]["share_of_gross_percent"] == 8.87
    assert kinds["damage"]["gross_cents"] == 0
    assert kinds["damage"]["credits_cents"] == 5000
    assert kinds["damage"]["net_cents"] == -5000
    assert kinds["damage"]["share_of_net_percent"] == -4.73
    assert kinds["delivery"]["gross_cents"] == 2000
    assert kinds["delivery"]["credits_cents"] == 2000
    assert kinds["delivery"]["net_cents"] == 0
    assert kinds["cleaning"]["net_cents"] == 0
    assert kinds["other"]["share_of_gross_percent"] == 0.69
    assert sum(row["net_cents"] for row in report["by_kind"]) == 105778


def test_memo_figures_never_subtracted(world: Store) -> None:
    report = profit_waterfall.profit_waterfall(world, START, END)
    assert report["memo"] == {
        "procurement_ordered_cents": 57000,
        "procurement_order_count": 2,
        "cash_payments_cents": 50000,
        "cash_refunds_cents": 3000,
        "net_cash_collected_cents": 47000,
        "maintenance_committed_cents": 11110,
        "maintenance_committed_orders": 2,
    }
    # Operating profit is the walk alone: memo money changes nothing.
    totals = report["totals"]
    assert (
        totals["gross_billed_revenue_cents"] - totals["total_deductions_cents"]
        == totals["operating_profit_cents"]
    )


def test_depot_waterfall_single_and_unknown(world: Store) -> None:
    north = profit_waterfall.depot_waterfall(world, "NORTH", START, END)
    assert north["depot_code"] == "NORTH"
    assert north["rank"] == 1
    assert north["operating_profit_cents"] == 58001
    assert north["fleet_writeoff_cents"] == 5000
    assert north["fleet_operating_profit_cents"] == 85778
    unattributed = profit_waterfall.depot_waterfall(world, "unattributed", START, END)
    assert unattributed["writeoff_cents"] == 5000
    with raises_code(NotFoundError, "depot_not_found"):
        profit_waterfall.depot_waterfall(world, "WEST", START, END)


def test_loss_break_even_and_credit_only(store: Store) -> None:
    depot = insert_depot(store, "NORTH")
    category = insert_category(store, "POWER")
    asset = insert_asset(store, "GEN-1", depot, category)
    alpha = insert_customer(store, "ALPHA")
    _rental(store, 1, alpha, [asset])
    insert_charge(store, 1, "rental", 10000, "2026-02-05T09:00:00Z")
    insert_maintenance_order(
        store, asset, "2026-02-10T09:00:00Z", "done", 10000, ends_at="2026-02-11T09:00:00Z"
    )
    report = profit_waterfall.profit_waterfall(store, START, END)
    assert report["band"] == "break_even"
    assert report["totals"]["operating_profit_cents"] == 0
    assert report["totals"]["operating_margin_percent"] == 0.0
    assert report["flags"] == []

    insert_payment(store, alpha, 1, "writeoff", 2500, "2026-02-20T09:00:00Z")
    report = profit_waterfall.profit_waterfall(store, START, END)
    assert report["band"] == "loss_making"
    assert report["totals"]["operating_profit_cents"] == -2500
    assert report["totals"]["operating_margin_percent"] == -25.0
    assert report["flags"] == ["writeoffs_present", "operating_loss"]
    # No unattributed revenue, but write-offs still get their row.
    depots = _by_code(report["by_depot"], "depot_code")
    assert depots["unattributed"]["operating_profit_cents"] == -2500
    assert depots["NORTH"]["operating_profit_cents"] == 0
    assert depots["NORTH"]["share_of_operating_profit_percent"] is None


def test_credit_only_window_margins_none(store: Store) -> None:
    depot = insert_depot(store, "NORTH")
    category = insert_category(store, "POWER")
    asset = insert_asset(store, "GEN-1", depot, category)
    alpha = insert_customer(store, "ALPHA")
    _rental(store, 1, alpha, [asset])
    insert_charge(store, 1, "damage", -5000, "2026-02-06T09:00:00Z")
    report = profit_waterfall.profit_waterfall(store, START, END)
    totals = report["totals"]
    assert totals["gross_billed_revenue_cents"] == 0
    assert totals["net_revenue_cents"] == -5000
    assert totals["operating_profit_cents"] == -5000
    assert totals["credit_rate_percent"] is None
    assert totals["gross_margin_percent"] is None
    assert totals["operating_margin_percent"] is None
    assert report["band"] == "loss_making"
    assert report["flags"] == ["no_revenue", "negative_net_revenue", "operating_loss"]
    assert report["steps"][0]["percent_of_gross_billed"] is None


def test_empty_store(store: Store) -> None:
    report = profit_waterfall.profit_waterfall(store, START, END)
    assert report["band"] == "break_even"
    assert report["flags"] == ["no_revenue"]
    assert report["totals"]["operating_profit_cents"] == 0
    assert report["by_depot"] == []
    assert [row["month"] for row in report["by_month"]] == ["2026-02", "2026-03"]
    assert all(row["operating_profit_cents"] == 0 for row in report["by_month"])
    rows = profit_waterfall.waterfall_rows(report)
    assert len(rows) == 7
    assert all(row["amount_cents"] == 0 for row in rows)


def test_rows_flatten_and_foreign_refusal(world: Store) -> None:
    report = profit_waterfall.profit_waterfall(world, START, END)
    rows = profit_waterfall.waterfall_rows(report)
    assert rows[0]["step"] == "gross_billed_revenue"
    assert rows[-1]["step"] == "operating_profit"
    assert rows[-1]["cumulative_cents"] == 85778
    with raises_code(ValidationError, "bad_report"):
        profit_waterfall.waterfall_rows({"steps": [{"nope": 1}]})
    with raises_code(ValidationError, "bad_report"):
        profit_waterfall.waterfall_rows({})


def test_offset_text_equivalence_and_read_only(world: Store) -> None:
    before = audit_count(world)
    by_datetime = profit_waterfall.profit_waterfall(world, START, END)
    by_offset = profit_waterfall.profit_waterfall(
        world, "2026-02-01T02:00:00+02:00", "2026-04-01T02:00:00+02:00"
    )
    assert by_offset == by_datetime
    assert audit_count(world) == before


def test_validation_matrix(world: Store) -> None:
    with raises_code(ValidationError, "bad_window"):
        profit_waterfall.profit_waterfall(world, END, START)
    with raises_code(ValidationError, "bad_window"):
        profit_waterfall.profit_waterfall(world, START, START)
    with raises_code(ValidationError, "bad_time"):
        profit_waterfall.profit_waterfall(world, START + timedelta(microseconds=1), END)
    with raises_code(ValidationError, "bad_time"):
        profit_waterfall.profit_waterfall(world, "2026-02-01T00:00:00.500Z", END)
    with raises_code(ValidationError, "bad_time"):
        profit_waterfall.profit_waterfall(world, datetime(2026, 2, 1), END)  # naive
