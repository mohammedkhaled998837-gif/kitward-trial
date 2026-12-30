"""Kit deposit trend: exact custody months, attribution and reconciliation."""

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
    empty_trend_report,
    insert_asset,
    insert_category,
    insert_customer,
    insert_depot,
    insert_kit,
    insert_payment,
    insert_rental_less_payment,
    insert_returned_rental,
    month_field,
    raises_code,
    seed_monthly_deposit_hires,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.kit_deposit_trend import (
    kit_deposit_trend,
    kit_deposit_trend_report,
    kit_deposit_trend_rows,
)
from kitward.store import Store

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
END = datetime(2026, 5, 1, tzinfo=timezone.utc)


@pytest.fixture()
def world(store: Store) -> Store:
    north = insert_depot(store, "NORTH")
    power = insert_category(store, "POWER")
    tool = insert_category(store, "TOOL")
    customer = insert_customer(store, "CUST-1")
    gen = insert_asset(store, "GEN-1", north, power)
    drill = insert_asset(store, "DRILL-1", north, tool)
    saw = insert_asset(store, "SAW-1", north, tool, status="retired")
    loose = insert_asset(store, "LOOSE-1", north, tool)
    insert_kit(store, "POWER-KIT", [gen, drill])
    insert_kit(store, "GEN-KIT", [gen])  # GEN-1 shared between two kits
    insert_kit(store, "SAW-KIT", [saw])
    insert_kit(store, "EMPTY-KIT", [])

    # Custody taken before the window, partly refunded before and inside it.
    insert_returned_rental(
        store,
        1,
        customer,
        [gen, drill],
        checked_out_at="2025-12-15T09:00:00Z",
        due_at="2025-12-20T09:00:00Z",
        deposit_held_cents=12000,
        line_deposit_cents=6000,
    )
    insert_payment(store, customer, 1, "refund", 2000, "2025-12-18T09:00:00Z", "deposit refund")
    insert_payment(
        store, customer, 1, "refund", 3000, "2026-01-10T09:00:00Z", "Deposit refund partial"
    )

    # Whole POWER-KIT hires: taken grows 20k to 60k against required snapshots.
    seed_monthly_deposit_hires(
        store,
        customer,
        [gen, drill],
        2,
        (20000, 30000, 40000, 60000),
        (10000, 15000, 20000, 25000),
    )
    insert_payment(store, customer, 2, "refund", 4000, "2026-02-06T09:00:00Z", "deposit refund")
    insert_payment(store, customer, 4, "refund", 10000, "2026-04-10T09:00:00Z", "deposit refund")
    # Neither moves custody: an ordinary refund and a deposit payment row.
    insert_payment(store, customer, 2, "refund", 8888, "2026-02-07T09:00:00Z", "goodwill")
    insert_payment(store, customer, 2, "deposit", 9999, "2026-01-02T09:00:00Z")

    # SAW-KIT: taken declines 40k to 10k, fully covered, one refund.
    seed_monthly_deposit_hires(store, customer, [saw], 6, (40000, 30000, 20000, 10000))
    insert_payment(store, customer, 9, "refund", 10000, "2026-04-12T09:00:00Z", "deposit refund")

    # Partial POWER-KIT hire beside an unkitted asset, split by line weight.
    insert_returned_rental(
        store,
        10,
        customer,
        [gen, loose],
        checked_out_at="2026-01-03T09:00:00Z",
        due_at="2026-01-09T09:00:00Z",
        deposit_held_cents=10001,
    )
    store.connection.execute(
        "UPDATE reservation_lines SET deposit_cents = 30000 "
        "WHERE reservation_id = 10 AND asset_id = ?",
        (gen,),
    )
    store.connection.execute(
        "UPDATE reservation_lines SET deposit_cents = 10000 "
        "WHERE reservation_id = 10 AND asset_id = ?",
        (loose,),
    )
    insert_payment(store, customer, 10, "refund", 4001, "2026-02-08T09:00:00Z", "deposit refund")

    # No lines, and a rental-less refund: unattributed, never guessed.
    insert_returned_rental(
        store,
        11,
        customer,
        [],
        checked_out_at="2026-02-02T09:00:00Z",
        due_at="2026-02-09T09:00:00Z",
        deposit_held_cents=7777,
    )
    insert_payment(store, customer, 11, "refund", 777, "2026-03-05T09:00:00Z", "deposit refund")
    insert_rental_less_payment(
        store, customer, "refund", 3333, "2026-03-07T09:00:00Z", "deposit refund"
    )

    # An unkitted checkout that took no deposit at all.
    insert_returned_rental(
        store,
        13,
        customer,
        [loose],
        checked_out_at="2026-03-02T09:00:00Z",
        due_at="2026-03-09T09:00:00Z",
        deposit_held_cents=0,
        line_deposit_cents=5000,
    )

    # After the window: excluded at both ends of the custody flow.
    insert_returned_rental(
        store,
        12,
        customer,
        [gen, drill],
        checked_out_at="2026-05-02T09:00:00Z",
        due_at="2026-05-09T09:00:00Z",
        deposit_held_cents=888888,
    )
    insert_payment(store, customer, 12, "refund", 777777, "2026-05-03T09:00:00Z", "deposit refund")
    return store


def test_exact_months_trend_and_ranking(world: Store) -> None:
    before = audit_count(world)
    report = kit_deposit_trend_report(world, START, END)
    assert audit_count(world) == before  # read-only
    assert month_field(report["months"], "month") == ["2026-01", "2026-02", "2026-03", "2026-04"]
    assert all(m["complete"] for m in report["months"])
    assert [e["kit_code"] for e in report["kits"]] == [
        "POWER-KIT",
        "SAW-KIT",
        "GEN-KIT",
        "EMPTY-KIT",
    ]
    kits = by_code(report["kits"], "kit_code")

    power = kits["POWER-KIT"]
    assert power["rank"] == 1
    assert power["components"] == 2
    assert power["component_codes"] == ["DRILL-1", "GEN-1"]
    assert power["opening_custody_cents"] == 10000  # 12000 taken, 2000 refunded, pre-window
    assert month_field(power["months"], "taken_cents") == [27501, 30000, 40000, 60000]
    assert month_field(power["months"], "refunded_cents") == [3000, 7001, 0, 10000]
    assert month_field(power["months"], "net_custody_cents") == [24501, 22999, 40000, 50000]
    assert month_field(power["months"], "custody_balance_cents") == [34501, 57500, 97500, 147500]
    assert month_field(power["months"], "required_cents") == [50000, 30000, 40000, 50000]
    assert month_field(power["months"], "coverage_percent") == [55.0, 100.0, 100.0, 120.0]
    assert month_field(power["months"], "refund_rate_percent") == [10.91, 23.34, 0.0, 16.67]
    assert month_field(power["months"], "change_cents") == [None, 2499, 10000, 20000]
    assert month_field(power["months"], "change_percent") == [None, 9.09, 33.33, 50.0]
    assert month_field(power["months"], "trailing_3m_average_taken_cents") == [
        None,
        None,
        32500.33,
        43333.33,
    ]
    assert month_field(power["months"], "whole_event_count") == [2, 2, 1, 2]
    assert month_field(power["months"], "partial_event_count") == [1, 1, 0, 0]
    assert power["taken_cents"] == 157501
    assert power["refunded_cents"] == 20001
    assert power["net_custody_cents"] == 137500
    assert power["closing_custody_cents"] == 147500
    assert power["required_cents"] == 170000
    assert power["shortfall_cents"] == 12499
    assert power["coverage_percent"] == 92.65
    assert power["refund_rate_percent"] == 12.7
    assert power["checkout_count"] == 9  # component incidences, whole hire counts twice
    assert power["deposit_checkout_count"] == 9
    assert power["refund_count"] == 7
    assert power["whole_event_count"] == 7
    assert power["partial_event_count"] == 2
    assert power["rental_count"] == 6  # the pre-window rental refunds inside it
    assert power["direction"] == "growing"
    assert power["slope_cents_per_month"] == 10749.7
    assert power["intercept_cents"] == 23250.7
    assert power["mean_monthly_taken_cents"] == 39375.25
    assert power["momentum_cents"] == 42499
    assert power["momentum_percent"] == 73.91
    assert power["peak_month"] == "2026-04"
    assert power["peak_taken_cents"] == 60000
    assert power["growth_streak_months"] == 3
    assert power["share_of_attributed_taken_percent"] == 46.32
    assert power["taken_per_component_cents"] == 78750.5
    assert power["reasons"] == ["custody_taken_growing", "under_held", "custody_still_held"]

    saw = kits["SAW-KIT"]
    assert saw["rank"] == 2
    assert saw["unrentable_components"] == 1
    assert month_field(saw["months"], "taken_cents") == [40000, 30000, 20000, 10000]
    assert saw["taken_cents"] == 100000
    assert saw["refunded_cents"] == 10000
    assert saw["closing_custody_cents"] == 90000
    assert saw["coverage_percent"] == 100.0
    assert saw["direction"] == "declining"
    assert saw["slope_cents_per_month"] == -10000.0
    assert saw["momentum_percent"] == -57.14
    assert saw["share_of_attributed_taken_percent"] == 29.41
    assert saw["reasons"] == [
        "custody_taken_declining",
        "custody_still_held",
        "unrentable_component",
    ]

    gen = kits["GEN-KIT"]  # the shared component counts here in full too
    assert gen["rank"] == 3
    assert gen["opening_custody_cents"] == 5000
    assert month_field(gen["months"], "taken_cents") == [17501, 15000, 20000, 30000]
    assert month_field(gen["months"], "refunded_cents") == [1500, 5001, 0, 5000]
    assert gen["taken_cents"] == 82501
    assert gen["refunded_cents"] == 11501
    assert gen["closing_custody_cents"] == 76000
    assert gen["required_cents"] == 100000
    assert gen["coverage_percent"] == 82.5
    assert gen["whole_event_count"] == 9
    assert gen["partial_event_count"] == 0
    assert gen["direction"] == "growing"
    assert gen["slope_cents_per_month"] == 4249.7
    assert gen["share_of_attributed_taken_percent"] == 24.26
    assert gen["reasons"] == ["custody_taken_growing", "under_held", "custody_still_held"]

    empty = kits["EMPTY-KIT"]
    assert empty["empty"] is True
    assert empty["taken_cents"] == 0
    assert empty["direction"] == "insufficient_data"
    assert empty["peak_month"] is None
    assert empty["taken_per_component_cents"] is None
    assert empty["reasons"] == ["no_deposits_taken", "empty"]


def test_fleet_months_and_reconciliation(world: Store) -> None:
    report = kit_deposit_trend_report(world, START, END)
    fleet = report["fleet_months"]
    # Attributed fleet double-counts the shared GEN-1 by design.
    assert month_field(fleet, "taken_cents") == [85002, 75000, 80000, 100000]
    assert month_field(fleet, "refunded_cents") == [4500, 12002, 0, 25000]
    assert month_field(fleet, "custody_balance_cents") == [95502, 158500, 238500, 313500]
    assert month_field(fleet, "distinct_taken_cents") == [67501, 60000, 60000, 70000]
    assert month_field(fleet, "distinct_refunded_cents") == [3000, 7001, 0, 20000]
    assert month_field(fleet, "unkitted_taken_cents") == [2500, 0, 0, 0]
    assert month_field(fleet, "unkitted_refunded_cents") == [0, 1000, 0, 0]
    assert month_field(fleet, "unattributed_taken_cents") == [0, 7777, 0, 0]
    assert month_field(fleet, "unattributed_refunded_cents") == [0, 0, 4110, 0]
    assert month_field(fleet, "rental_count") == [4, 4, 2, 3]
    assert month_field(fleet, "active_kit_count") == [3, 3, 3, 3]
    totals = report["totals"]
    assert totals["kit_count"] == 4
    assert totals["active_kit_count"] == 3
    assert totals["empty_kits"] == 1
    assert totals["month_count"] == 4
    assert totals["highest_taken_kit"] == "POWER-KIT"
    assert totals["opening_custody_cents"] == 15000
    assert totals["taken_cents"] == 340002
    assert totals["refunded_cents"] == 41502
    assert totals["net_custody_cents"] == 298500
    assert totals["closing_custody_cents"] == 313500
    assert totals["required_cents"] == 370000
    assert totals["distinct_opening_custody_cents"] == 10000
    assert totals["distinct_taken_cents"] == 257501
    assert totals["distinct_refunded_cents"] == 30001
    assert totals["distinct_closing_custody_cents"] == 237500
    assert totals["unkitted_taken_cents"] == 2500
    assert totals["unkitted_closing_custody_cents"] == 1500
    assert totals["unattributed_taken_cents"] == 7777
    assert totals["unattributed_closing_custody_cents"] == 3667
    assert totals["window_opening_custody_cents"] == 10000
    assert totals["window_taken_cents"] == 267778
    assert totals["window_refunded_cents"] == 35111
    assert totals["window_net_custody_cents"] == 232667
    assert totals["window_closing_custody_cents"] == 242667
    assert totals["window_required_cents"] == 285000
    assert totals["window_checkout_count"] == 16
    assert totals["window_deposit_checkout_count"] == 15
    assert totals["window_refund_count"] == 11
    assert_payment_totals_reconcile(
        totals,
        "distinct_",
        "unkitted_",
        "unattributed_",
        keys=(
            "taken_cents",
            "refunded_cents",
            "net_custody_cents",
            "required_cents",
            "checkout_count",
            "deposit_checkout_count",
            "refund_count",
            "opening_custody_cents",
            "closing_custody_cents",
        ),
    )
    assert totals["direction_counts"] == {
        "growing": 2,
        "stable": 0,
        "declining": 1,
        "insufficient_data": 1,
    }


def test_filter_limit_single_and_rows(world: Store) -> None:
    filtered = kit_deposit_trend_report(world, START, END, kit_code="GEN-KIT")
    assert [e["kit_code"] for e in filtered["kits"]] == ["GEN-KIT"]
    assert filtered["kits"][0]["rank"] == 3  # fleet rank kept
    assert filtered["totals"]["taken_cents"] == 340002  # totals cover all

    limited = kit_deposit_trend_report(world, START, END, limit=2)
    assert [e["kit_code"] for e in limited["kits"]] == ["POWER-KIT", "SAW-KIT"]
    assert limited["truncated"] is True
    assert limited["kit_count"] == 2
    assert limited["totals"]["taken_cents"] == 340002

    single = kit_deposit_trend(world, "SAW-KIT", START, END)
    assert single["kit"]["kit_code"] == "SAW-KIT"
    assert single["kit"]["rank"] == 2
    assert single["totals"]["taken_cents"] == 340002
    with raises_code(NotFoundError, "kit_not_found"):
        kit_deposit_trend(world, "NOPE-KIT", START, END)

    rows = kit_deposit_trend_rows(kit_deposit_trend_report(world, START, END))
    assert len(rows) == 16
    assert rows[0]["kit_code"] == "POWER-KIT"
    assert rows[0]["month"] == "2026-01"
    assert rows[0]["taken_cents"] == 27501
    assert sum(r["taken_cents"] for r in rows) == 340002
    assert sum(r["net_custody_cents"] for r in rows) == 298500
    with raises_code(ValidationError, "bad_report"):
        kit_deposit_trend_rows({"kits": [{"kit_code": "X"}]})
    with raises_code(ValidationError, "bad_report"):
        kit_deposit_trend_rows({})


def test_partial_months_offset_and_empty(world: Store, tmp_path: Path) -> None:
    partial = kit_deposit_trend_report(world, "2026-01-15T00:00:00Z", "2026-02-15T00:00:00Z")
    assert month_field(partial["months"], "month") == ["2026-01", "2026-02"]
    assert month_field(partial["months"], "complete") == [False, False]
    # January events fall before the window and into the opening balance.
    assert partial["totals"]["opening_custody_cents"] == 95502
    assert partial["totals"]["taken_cents"] == 75000
    assert partial["totals"]["refunded_cents"] == 12002
    assert partial["totals"]["window_opening_custody_cents"] == 77001
    assert partial["totals"]["window_taken_cents"] == 67777
    offset = kit_deposit_trend_report(
        world, "2026-01-01T02:00:00+02:00", "2026-05-01T02:00:00+02:00"
    )
    assert offset["totals"]["window_taken_cents"] == 267778
    empty = empty_trend_report(tmp_path, kit_deposit_trend_report, START, END)
    assert empty["kits"] == []
    assert empty["totals"]["taken_cents"] == 0
    assert empty["totals"]["window_closing_custody_cents"] == 0
    assert empty["totals"]["highest_taken_kit"] is None
    assert month_field(empty["fleet_months"], "taken_cents") == [0, 0, 0, 0]


def test_validation(world: Store) -> None:
    assert_trend_validation(
        kit_deposit_trend_report, world, "2026-01-01T00:00:00Z", "2026-05-01T00:00:00Z"
    )
    for bad in (BrokenTz(), WideTz()):
        with raises_code(ValidationError, "bad_time"):
            kit_deposit_trend_report(world, datetime(2026, 1, 1, tzinfo=bad), END)
    with raises_code(NotFoundError, "kit_not_found"):
        kit_deposit_trend_report(world, START, END, kit_code="NOPE-KIT")
