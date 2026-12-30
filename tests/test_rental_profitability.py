"""Rental profitability: exact cohort profit, costs and settlement."""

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
    insert_payment,
    insert_returned_rental,
    raises_code,
)
from kitward import rental_profitability
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

START = datetime(2026, 2, 1, tzinfo=timezone.utc)
END = datetime(2026, 3, 1, tzinfo=timezone.utc)


def _inspection(store: Store, asset_id: int, rental_id: int, damage_cents: int) -> None:
    store.connection.execute(
        "INSERT INTO inspections(asset_id, rental_id, result, damage_cents, created_at) "
        "VALUES (?, ?, 'fail', ?, '2026-02-10T09:00:00Z')",
        (asset_id, rental_id, damage_cents),
    )


@pytest.fixture()
def world(store: Store) -> Store:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    plant = insert_category(store, "PLANT")
    alpha = insert_customer(store, "ALPHA")
    beta = insert_customer(store, "BETA")
    # Replacement values chosen so ten-year depreciation is a round
    # daily figure: GEN-1 1,000/day, SAW-1 500/day, DRILL-1 200/day.
    gen = insert_asset(store, "GEN-1", north, plant, replacement_cents=3_650_000)
    saw = insert_asset(store, "SAW-1", south, plant, replacement_cents=1_825_000)
    drill = insert_asset(store, "DRILL-1", north, plant, replacement_cents=730_000)

    # Rental 1: eight days, late, damage partly credited, part written off.
    insert_returned_rental(
        store,
        1,
        alpha,
        [gen],
        checked_out_at="2026-02-02T09:00:00Z",
        due_at="2026-02-09T09:00:00Z",
        deposit_held_cents=100_000,
    )
    store.connection.execute("UPDATE rentals SET returned_at = '2026-02-10T09:00:00Z' WHERE id = 1")
    for kind, amount in [
        ("rental", 70_000),
        ("late", 10_000),
        ("damage", 30_000),
        ("damage", -5_000),
        ("cleaning", 2_000),
    ]:
        insert_charge(store, 1, kind, amount, "2026-02-10T09:00:00Z")
    _inspection(store, gen, 1, 40_000)
    insert_payment(store, alpha, 1, "payment", 90_000, "2026-02-12T09:00:00Z")
    insert_payment(store, alpha, 1, "refund", 3_000, "2026-02-12T09:00:00Z")
    insert_payment(store, alpha, 1, "writeoff", 7_000, "2026-02-20T09:00:00Z")
    insert_payment(
        store, alpha, 1, "refund", 100_000, "2026-02-12T09:00:00Z", note="deposit refund"
    )

    # Rental 2: mixed depots, delivery reversed, deposit over-refunded,
    # inspection damage never billed.
    insert_returned_rental(
        store,
        2,
        beta,
        [saw, drill],
        checked_out_at="2026-02-05T09:00:00Z",
        due_at="2026-02-07T09:00:00Z",
        deposit_held_cents=50_000,
    )
    for kind, amount in [("rental", 20_000), ("delivery", 5_000), ("delivery", -5_000)]:
        insert_charge(store, 2, kind, amount, "2026-02-07T09:00:00Z")
    _inspection(store, saw, 2, 3_000)
    insert_payment(store, beta, 2, "payment", 20_000, "2026-02-08T09:00:00Z")
    insert_payment(store, beta, 2, "refund", 55_000, "2026-02-08T09:00:00Z", note="Deposit Refund")

    # Rental 3: still out, so provisional.
    insert_returned_rental(
        store,
        3,
        alpha,
        [saw],
        checked_out_at="2026-02-20T09:00:00Z",
        due_at="2026-02-22T09:00:00Z",
        deposit_held_cents=20_000,
    )
    store.connection.execute("UPDATE rentals SET status = 'out', returned_at = NULL WHERE id = 3")
    insert_charge(store, 3, "rental", 8_000, "2026-02-20T09:00:00Z")

    # Rentals 4 and 5 fall outside the checkout window.
    insert_returned_rental(
        store,
        4,
        beta,
        [gen],
        checked_out_at="2026-01-15T09:00:00Z",
        due_at="2026-01-16T09:00:00Z",
        deposit_held_cents=0,
    )
    insert_charge(store, 4, "rental", 999_999, "2026-01-16T09:00:00Z")
    insert_returned_rental(
        store,
        5,
        beta,
        [gen],
        checked_out_at="2026-03-01T00:00:00Z",
        due_at="2026-03-02T00:00:00Z",
        deposit_held_cents=0,
    )
    insert_charge(store, 5, "rental", 888_888, "2026-03-02T00:00:00Z")

    # Rental 6: unrecovered damage makes it loss-making.
    insert_returned_rental(
        store,
        6,
        beta,
        [drill],
        checked_out_at="2026-02-10T09:00:00Z",
        due_at="2026-02-11T09:00:00Z",
        deposit_held_cents=0,
    )
    insert_charge(store, 6, "rental", 1_000, "2026-02-11T09:00:00Z")
    _inspection(store, drill, 6, 5_000)
    return store


def _by_id(report: dict[str, Any]) -> dict[int, dict[str, Any]]:
    return {entry["rental_id"]: entry for entry in report["rentals"]}


def test_cohort_profit_exact(world: Store) -> None:
    report = rental_profitability.rental_profitability_report(world, START, END)
    assert [entry["rental_id"] for entry in report["rentals"]] == [1, 2, 3, 6]
    entries = _by_id(report)

    first = entries[1]
    assert first["rank"] == 1
    assert first["customer_code"] == "ALPHA"
    assert first["depot_code"] == "NORTH"
    assert first["asset_codes"] == ["GEN-1"]
    assert first["hire_seconds"] == 8 * 86400
    assert first["late_seconds"] == 86400
    assert first["gross_revenue_cents"] == 112_000
    assert first["credits_cents"] == 5_000
    assert first["net_revenue_cents"] == 107_000
    assert first["damage_cents"] == 25_000
    assert first["inspection_damage_cents"] == 40_000
    assert first["unrecovered_damage_cents"] == 15_000
    assert first["depreciation_cents"] == 8_000
    assert first["writeoff_cents"] == 7_000
    assert first["direct_costs_cents"] == 30_000
    assert first["profit_cents"] == 77_000
    assert first["margin_percent"] == 71.96
    assert first["profit_per_hire_day_cents"] == 9_625.0
    assert first["band"] == "profitable"
    assert first["outstanding_cents"] == 13_000
    assert first["collection_percent"] == 81.31
    assert first["deposit_outstanding_cents"] == 0
    assert first["flags"] == ["writeoff_present", "unrecovered_damage", "outstanding"]

    second = entries[2]
    assert second["asset_codes"] == ["DRILL-1", "SAW-1"]
    assert second["depot_code"] == "NORTH"  # first asset by code
    assert second["net_revenue_cents"] == 20_000
    assert second["delivery_cents"] == 0
    assert second["depreciation_cents"] == 1_400
    assert second["unrecovered_damage_cents"] == 3_000
    assert second["profit_cents"] == 15_600
    assert second["margin_percent"] == 78.0
    assert second["outstanding_cents"] == 0
    assert second["collection_percent"] == 100.0
    assert second["deposit_outstanding_cents"] == -5_000
    assert second["flags"] == ["unrecovered_damage", "deposit_over_refunded"]

    third = entries[3]
    assert third["provisional"] is True
    assert third["returned_at"] is None
    assert third["late_seconds"] is None
    assert third["depreciation_cents"] == 1_000  # planned two days
    assert third["profit_cents"] == 7_000
    assert third["flags"] == ["provisional"]

    sixth = entries[6]
    assert sixth["profit_cents"] == -4_200
    assert sixth["margin_percent"] == -420.0
    assert sixth["band"] == "loss_making"
    assert sixth["flags"] == ["loss_making", "unrecovered_damage", "outstanding"]


def test_totals_and_rollups_reconcile(world: Store) -> None:
    report = rental_profitability.rental_profitability_report(world, START, END)
    totals = report["totals"]
    assert totals["rental_count"] == 4
    assert totals["returned_count"] == 3
    assert totals["out_count"] == 1
    assert totals["profitable_count"] == 3
    assert totals["loss_making_count"] == 1
    assert totals["gross_revenue_cents"] == 146_000
    assert totals["credits_cents"] == 10_000
    assert totals["net_revenue_cents"] == 136_000
    assert totals["depreciation_cents"] == 10_600
    assert totals["unrecovered_damage_cents"] == 23_000
    assert totals["direct_costs_cents"] == 40_600
    assert totals["profit_cents"] == 95_400
    assert totals["margin_percent"] == 70.15
    assert totals["outstanding_cents"] == 22_000
    assert totals["collection_percent"] == 78.68
    assert totals["deposit_held_cents"] == 170_000
    assert totals["deposit_refunded_cents"] == 155_000
    assert totals["deposit_outstanding_cents"] == 15_000
    assert totals["average_profit_cents"] == 23_850.0
    assert totals["median_profit_cents"] == 11_300.0
    # Settlement identity over the cohort.
    assert (
        totals["net_revenue_cents"]
        - totals["cash_payments_cents"]
        + totals["ordinary_refunds_cents"]
        - totals["writeoff_cents"]
        == totals["outstanding_cents"]
    )

    by_customer = {row["customer_code"]: row for row in report["by_customer"]}
    assert by_customer["ALPHA"]["net_revenue_cents"] == 115_000
    assert by_customer["ALPHA"]["profit_cents"] == 84_000
    assert by_customer["BETA"]["net_revenue_cents"] == 21_000
    assert by_customer["BETA"]["profit_cents"] == 11_400
    assert by_customer["BETA"]["loss_making_count"] == 1

    by_depot = {row["depot_code"]: row for row in report["by_depot"]}
    assert by_depot["NORTH"]["rental_count"] == 3
    assert by_depot["NORTH"]["profit_cents"] == 88_400
    assert by_depot["SOUTH"]["profit_cents"] == 7_000
    for rollup in (report["by_customer"], report["by_depot"]):
        assert sum(row["profit_cents"] for row in rollup) == totals["profit_cents"]
        assert sum(row["net_revenue_cents"] for row in rollup) == totals["net_revenue_cents"]


def test_filters_limit_and_life_years(world: Store) -> None:
    alpha = rental_profitability.rental_profitability_report(
        world, START, END, customer_code="ALPHA"
    )
    assert [entry["rental_id"] for entry in alpha["rentals"]] == [1, 3]
    assert alpha["totals"]["profit_cents"] == 84_000

    south = rental_profitability.rental_profitability_report(world, START, END, depot_code="SOUTH")
    assert [entry["rental_id"] for entry in south["rentals"]] == [3]

    out = rental_profitability.rental_profitability_report(world, START, END, status="out")
    assert [entry["rental_id"] for entry in out["rentals"]] == [3]

    limited = rental_profitability.rental_profitability_report(world, START, END, limit=2)
    assert [entry["rental_id"] for entry in limited["rentals"]] == [1, 2]
    assert limited["truncated"] is True
    assert limited["totals"]["rental_count"] == 4  # totals cover the cohort

    shorter_life = rental_profitability.rental_profitability_report(world, START, END, life_years=5)
    first = _by_id(shorter_life)[1]
    assert first["depreciation_cents"] == 16_000  # halving the life doubles it
    assert first["profit_cents"] == 69_000


def test_single_rental_and_rows(world: Store) -> None:
    entry = rental_profitability.rental_profitability(world, 2)
    assert entry["profit_cents"] == 15_600
    # Outside the February window, still answerable on its own.
    assert rental_profitability.rental_profitability(world, 4)["net_revenue_cents"] == 999_999
    with raises_code(NotFoundError, "rental_not_found"):
        rental_profitability.rental_profitability(world, 999)

    report = rental_profitability.rental_profitability_report(world, START, END)
    rows = rental_profitability.profitability_rows(report)
    assert rows[1]["asset_codes"] == "DRILL-1,SAW-1"
    assert rows[1]["flags"] == "unrecovered_damage,deposit_over_refunded"
    with raises_code(ValidationError, "bad_report"):
        rental_profitability.profitability_rows({"rentals": [{"rental_id": 1}]})
    with raises_code(ValidationError, "bad_report"):
        rental_profitability.profitability_rows({})


def test_offset_text_and_read_only(world: Store) -> None:
    before = audit_count(world)
    by_text = rental_profitability.rental_profitability_report(
        world, "2026-02-01T02:00:00+02:00", "2026-03-01T02:00:00+02:00"
    )
    assert by_text["starts_at"] == "2026-02-01T00:00:00Z"
    assert by_text["totals"]["profit_cents"] == 95_400
    assert audit_count(world) == before


def test_empty_store(store: Store) -> None:
    report = rental_profitability.rental_profitability_report(store, START, END)
    assert report["rentals"] == []
    assert report["totals"]["rental_count"] == 0
    assert report["totals"]["profit_cents"] == 0
    assert report["totals"]["margin_percent"] is None
    assert report["totals"]["average_profit_cents"] is None
    assert report["totals"]["median_profit_cents"] is None
    assert report["by_customer"] == []
    assert report["by_depot"] == []


def test_validation(world: Store) -> None:
    report = rental_profitability.rental_profitability_report
    with raises_code(ValidationError, "bad_window"):
        report(world, END, START)
    with raises_code(ValidationError, "bad_window"):
        report(world, START, START + timedelta(days=3661))
    with raises_code(ValidationError, "bad_time"):
        report(world, "2026-02-01T00:00:00.500Z", END)
    with raises_code(ValidationError, "bad_time"):
        report(world, datetime(2026, 2, 1), END)  # naive
    with raises_code(ValidationError, "bad_time"):
        report(world, START.replace(microsecond=1), END)
    with raises_code(ValidationError, "bad_int"):
        report(world, START, END, limit=10**5000)
    with raises_code(ValidationError, "bad_int"):
        report(world, START, END, limit=0)
    with raises_code(ValidationError, "bad_int"):
        report(world, START, END, life_years=True)
    with raises_code(ValidationError, "bad_int"):
        report(world, START, END, life_years=101)
    with raises_code(ValidationError, "bad_choice"):
        report(world, START, END, status="cancelled")
    with raises_code(NotFoundError, "customer_not_found"):
        report(world, START, END, customer_code="NOPE")
    with raises_code(NotFoundError, "depot_not_found"):
        report(world, START, END, depot_code="NOPE")
    with raises_code(ValidationError, "bad_int"):
        rental_profitability.rental_profitability(world, 10**5000)
    with raises_code(ValidationError, "bad_int"):
        rental_profitability.rental_profitability(world, 0)
