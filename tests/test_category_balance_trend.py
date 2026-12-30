"""Category balance trend: exact balances, opening carry and reconciliation."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from conftest import (
    BrokenTz,
    OffsetlessTz,
    WideTz,
    assert_payment_totals_reconcile,
    assert_trend_validation,
    audit_count,
    by_code,
    empty_trend_report,
    insert_asset,
    insert_category,
    insert_charge,
    insert_customer,
    insert_depot,
    insert_payment,
    insert_rental_less_payment,
    insert_returned_rental,
    month_field,
    raises_code,
    seed_monthly_deposit_hires,
)
from kitward.category_balance_trend import (
    category_balance_trend,
    category_balance_trend_report,
    category_balance_trend_rows,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
END = datetime(2026, 5, 1, tzinfo=timezone.utc)
RECONCILE_KEYS = ("charges_cents", "payments_cents", "net_change_cents", "event_count")


def _hire(store: Store, rental_id: int, customer: int, assets: list[int], month: int) -> None:
    """One returned hire checked out on the 2nd of a 2026 month (0 = Dec 2025)."""
    year, mon = (2025, 12) if month == 0 else (2026, month)
    insert_returned_rental(
        store,
        rental_id,
        customer,
        assets,
        checked_out_at=f"{year}-{mon:02d}-02T09:00:00Z",
        due_at=f"{year}-{mon:02d}-09T09:00:00Z",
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
    insert_asset(store, "IDLE-1", south, tool)

    # POWER: opening 4,000 (6,000 charged, 2,000 paid in December), then
    # charges grow 10k..40k against part payments, a refund and a write-off.
    _hire(store, 1, customer, [gen1], 0)
    insert_charge(store, 1, "rental", 6000, "2025-12-15T09:00:00Z")
    insert_payment(store, customer, 1, "payment", 2000, "2025-12-18T09:00:00Z")
    seed_monthly_deposit_hires(store, customer, [gen1], 2, (0,) * 4, (50000,) * 4)
    for rental_id, month, charged in ((2, 1, 10000), (3, 2, 20000), (4, 3, 30000), (5, 4, 40000)):
        insert_charge(store, rental_id, "rental", charged, f"2026-{month:02d}-05T09:00:00Z")
    insert_payment(store, customer, 2, "payment", 5000, "2026-02-06T09:00:00Z")
    insert_payment(store, customer, 3, "refund", 1000, "2026-03-06T09:00:00Z", "goodwill")
    insert_payment(store, customer, 4, "payment", 15000, "2026-04-06T09:00:00Z")
    insert_payment(store, customer, 5, "writeoff", 2000, "2026-04-07T09:00:00Z")
    # Custody never moves the balance: a deposit row and a deposit refund.
    insert_payment(store, customer, 2, "deposit", 9999, "2026-01-02T09:00:00Z")
    insert_payment(store, customer, 2, "refund", 8888, "2026-02-07T09:00:00Z", "Deposit refund")

    # TOOL: opening 40,000, then 10k charged and 20k paid monthly to zero.
    _hire(store, 12, customer, [saw], 0)
    insert_charge(store, 12, "rental", 40000, "2025-12-15T09:00:00Z")
    seed_monthly_deposit_hires(store, customer, [saw], 6, (0,) * 4, (50000,) * 4)
    for rental_id, month in ((6, 1), (7, 2), (8, 3), (9, 4)):
        insert_charge(store, rental_id, "rental", 10000, f"2026-{month:02d}-05T09:00:00Z")
        insert_payment(
            store, customer, rental_id, "payment", 20000, f"2026-{month:02d}-06T09:00:00Z"
        )

    # Shared hire inside POWER: odd cents split across its two lines,
    # one of them retired, both shares landing in the same category.
    _hire(store, 10, customer, [old, gen2], 1)
    insert_charge(store, 10, "damage", 10001, "2026-01-05T09:00:00Z")
    insert_payment(store, customer, 10, "payment", 4001, "2026-02-06T09:00:00Z")

    # Line-less rental and a rental-less payment: unattributed, never guessed.
    _hire(store, 11, customer, [], 1)
    insert_charge(store, 11, "rental", 7777, "2026-01-05T09:00:00Z")
    insert_payment(store, customer, 11, "payment", 777, "2026-02-06T09:00:00Z")
    insert_rental_less_payment(store, customer, "payment", 555, "2026-03-06T09:00:00Z")
    return store


def test_balances_opening_carry_and_trend_are_exact(world: Store) -> None:
    before = audit_count(world)
    report = category_balance_trend_report(world, START, END)
    assert audit_count(world) == before  # read-only
    assert [e["category_code"] for e in report["categories"]] == ["POWER", "TOOL", "EMPTYCAT"]
    categories = by_code(report["categories"], "category_code")

    power = categories["POWER"]
    assert power["rank"] == 1
    assert power["registered_asset_count"] == 3
    assert power["registered_depot_count"] == 1
    assert power["balance_asset_count"] == 3
    assert power["rental_count"] == 5
    assert power["retired_asset_balance"] is True
    assert power["opening_balance_cents"] == 4000
    assert month_field(power["months"], "opening_balance_cents") == [4000, 24001, 35000, 66000]
    assert month_field(power["months"], "closing_balance_cents") == [24001, 35000, 66000, 89000]
    assert month_field(power["months"], "net_change_cents") == [20001, 10999, 31000, 23000]
    assert month_field(power["months"], "charges_cents") == [20001, 20000, 30000, 40000]
    assert month_field(power["months"], "charge_count") == [3, 1, 1, 1]
    assert month_field(power["months"], "settlement_count") == [0, 3, 1, 2]
    assert month_field(power["months"], "settlement_rate_percent") == [0.0, 45.01, -3.33, 42.5]
    assert power["charges_cents"] == 110001
    assert power["payments_cents"] == 24001
    assert power["refunds_cents"] == 1000
    assert power["writeoffs_cents"] == 2000
    assert power["net_change_cents"] == 85000
    assert power["closing_balance_cents"] == 89000
    assert power["settlement_rate_percent"] == 22.73
    assert power["share_of_scope_closing_balance_percent"] == 100.0
    assert power["closing_balance_per_rental_cents"] == 17800.0
    assert power["months"][3]["trailing_3m_average_closing_balance_cents"] == 63333.33
    assert power["direction"] == "growing"
    assert power["slope_cents_per_month"] == 22599.7
    assert power["momentum_cents"] == 95999
    assert power["momentum_percent"] == 162.71
    assert power["peak_month"] == "2026-04"
    assert power["peak_closing_balance_cents"] == 89000
    assert power["reasons"] == [
        "balance_growing",
        "outstanding_balance",
        "writeoffs_present",
        "balance_after_retirement",
    ]

    tool = categories["TOOL"]
    assert tool["rank"] == 2
    assert tool["registered_asset_count"] == 2
    assert tool["balance_asset_count"] == 1
    assert tool["opening_balance_cents"] == 40000
    assert month_field(tool["months"], "closing_balance_cents") == [30000, 20000, 10000, 0]
    assert tool["charges_cents"] == 40000
    assert tool["payments_cents"] == 80000
    assert tool["closing_balance_cents"] == 0
    assert tool["direction"] == "declining"
    assert tool["slope_cents_per_month"] == -10000.0
    assert tool["reasons"] == ["balance_declining", "settled_in_full"]

    empty = categories["EMPTYCAT"]
    assert empty["closing_balance_cents"] == 0
    assert empty["direction"] == "insufficient_data"
    assert empty["reasons"] == ["no_balance_activity", "empty_category"]


def test_fleet_totals_and_reconciliation_are_exact(world: Store) -> None:
    report = category_balance_trend_report(world, START, END)
    fleet = report["fleet_months"]
    assert month_field(fleet, "closing_balance_cents") == [54001, 55000, 76000, 89000]
    assert month_field(fleet, "unattributed_net_change_cents") == [7777, -777, -555, 0]
    assert month_field(fleet, "active_category_count") == [2, 2, 2, 2]
    totals = report["totals"]
    assert totals["category_count"] == 3 and totals["active_category_count"] == 2
    assert totals["top_category"] == "POWER"
    assert totals["opening_balance_cents"] == 44000
    assert totals["closing_balance_cents"] == 89000
    assert totals["charges_cents"] == 150001
    assert totals["payments_cents"] == 104001
    assert totals["refunds_cents"] == 1000
    assert totals["writeoffs_cents"] == 2000
    assert totals["net_change_cents"] == 45000
    assert totals["event_count"] == 20  # line incidences
    assert totals["unattributed_charges_cents"] == 7777
    assert totals["unattributed_payments_cents"] == 1332
    assert totals["unattributed_closing_balance_cents"] == 6445
    assert totals["window_charges_cents"] == 157778
    assert totals["window_payments_cents"] == 105333
    assert totals["window_net_change_cents"] == 51445
    assert totals["window_opening_balance_cents"] == 44000
    assert totals["window_closing_balance_cents"] == 95445
    # Custody in the window is beside the balance, never netted into it.
    assert totals["window_excluded_deposit_cents"] == 9999
    assert totals["window_excluded_deposit_refund_cents"] == 8888
    assert totals["window_excluded_custody_count"] == 2
    assert_payment_totals_reconcile(
        totals, "", "unattributed_", "out_of_scope_", keys=RECONCILE_KEYS
    )
    assert totals["direction_counts"] == {
        "growing": 1,
        "stable": 0,
        "declining": 1,
        "insufficient_data": 1,
    }


def test_filters_limit_single_and_rows(world: Store) -> None:
    north = category_balance_trend_report(world, START, END, depot_code="NORTH")
    categories = by_code(north["categories"], "category_code")
    assert categories["POWER"]["closing_balance_cents"] == 89000  # its lines are homed NORTH
    assert categories["TOOL"]["event_count"] == 0  # SOUTH lines out of scope
    assert categories["TOOL"]["opening_balance_cents"] == 0
    totals = north["totals"]
    assert totals["opening_balance_cents"] == 4000
    assert totals["closing_balance_cents"] == 89000
    assert totals["charges_cents"] == 110001
    assert totals["out_of_scope_charges_cents"] == 40000
    assert totals["out_of_scope_payments_cents"] == 80000
    assert totals["out_of_scope_opening_balance_cents"] == 40000
    assert totals["out_of_scope_closing_balance_cents"] == 0
    assert_payment_totals_reconcile(
        totals, "", "unattributed_", "out_of_scope_", keys=RECONCILE_KEYS[:3]
    )

    only = category_balance_trend_report(world, START, END, category_code="TOOL")
    assert [e["category_code"] for e in only["categories"]] == ["TOOL"]
    assert only["categories"][0]["rank"] == 2  # fleet rank kept
    assert only["totals"]["closing_balance_cents"] == 89000  # totals cover the fleet

    limited = category_balance_trend_report(world, START, END, limit=1)
    assert [e["category_code"] for e in limited["categories"]] == ["POWER"]
    assert limited["truncated"] is True
    assert limited["totals"]["closing_balance_cents"] == 89000

    single = category_balance_trend(world, "TOOL", START, END)
    assert single["category"]["category_code"] == "TOOL"
    assert single["category"]["rank"] == 2
    assert single["totals"]["top_category"] == "POWER"
    with raises_code(NotFoundError, "category_not_found"):
        category_balance_trend(world, "NOWHERE", START, END)
    with raises_code(NotFoundError, "category_not_found"):
        category_balance_trend_report(world, START, END, category_code="NOWHERE")
    with raises_code(NotFoundError, "depot_not_found"):
        category_balance_trend_report(world, START, END, depot_code="NOWHERE")

    rows = category_balance_trend_rows(category_balance_trend_report(world, START, END))
    assert len(rows) == 12
    assert sum(int(r["net_change_cents"]) for r in rows) == 45000
    assert rows[0]["category_code"] == "POWER" and rows[0]["rank"] == 1
    with raises_code(ValidationError, "bad_report"):
        category_balance_trend_rows({"categories": [{"category_code": "X"}]})
    with raises_code(ValidationError, "bad_report"):
        category_balance_trend_rows({})


def test_partial_months_offsets_and_empty_store(world: Store, tmp_path: Path) -> None:
    partial = category_balance_trend_report(world, "2026-01-15T00:00:00Z", END)
    assert partial["fleet_months"][0]["complete"] is False
    # Everything before 15 January folds into the opening balance.
    assert partial["totals"]["opening_balance_cents"] == 54001
    assert partial["totals"]["closing_balance_cents"] == 89000
    assert partial["totals"]["unattributed_opening_balance_cents"] == 7777

    offset = category_balance_trend_report(
        world, "2026-01-01T05:30:00+05:30", "2026-05-01T05:30:00+05:30"
    )
    plain = category_balance_trend_report(world, START, END)
    assert offset["starts_at"] == plain["starts_at"] == "2026-01-01T00:00:00Z"
    assert offset["totals"] == plain["totals"]

    empty = empty_trend_report(tmp_path, category_balance_trend_report, START, END)
    assert empty["categories"] == [] and empty["category_count"] == 0
    assert empty["totals"]["top_category"] is None
    assert empty["totals"]["closing_balance_cents"] == 0
    assert month_field(empty["fleet_months"], "closing_balance_cents") == [0, 0, 0, 0]


def test_validation(world: Store) -> None:
    assert_trend_validation(
        category_balance_trend_report, world, "2026-01-01T00:00:00Z", "2026-05-01T00:00:00Z"
    )
    for bad in (
        datetime(2026, 1, 1, tzinfo=BrokenTz()),
        datetime(2026, 1, 1, tzinfo=WideTz()),
        datetime(2026, 1, 1, tzinfo=OffsetlessTz()),
    ):
        with raises_code(ValidationError, "bad_time"):
            category_balance_trend_report(world, bad, END)
    with raises_code(ValidationError, "bad_time"):
        category_balance_trend_report(
            world, START, datetime(9999, 12, 31, 23, 0, tzinfo=timezone(timedelta(hours=-14)))
        )
    with raises_code(ValidationError, "blank"):
        category_balance_trend_report(world, START, END, category_code="  ")
