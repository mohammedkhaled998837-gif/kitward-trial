"""Depot balance trend: exact balances, opening carry and reconciliation."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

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
    insert_payment,
    insert_rental_less_payment,
    insert_returned_rental,
    month_field,
    raises_code,
    seed_monthly_deposit_hires,
)
from kitward.depot_balance_trend import (
    depot_balance_trend,
    depot_balance_trend_report,
    depot_balance_trend_rows,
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
    east = insert_depot(store, "EAST", active=0)
    insert_depot(store, "EMPTY")
    power = insert_category(store, "POWER")
    tool = insert_category(store, "TOOL")
    customer = insert_customer(store, "CUST-1")
    gen1 = insert_asset(store, "GEN-1", north, power)
    gen2 = insert_asset(store, "GEN-2", north, power)
    saw = insert_asset(store, "SAW-1", south, tool)
    old = insert_asset(store, "OLD-1", north, power, status="retired")
    insert_asset(store, "IDLE-1", south, tool)
    east_asset = insert_asset(store, "EAST-1", east, tool)

    # NORTH/GEN-1: opening 4,000, charges grow 10k..40k against part
    # payments, an ordinary refund and a write-off; custody beside.
    _hire(store, 1, customer, [gen1], 0)
    insert_charge(store, 1, "rental", 6000, "2025-12-15T09:00:00Z")
    insert_payment(store, customer, 1, "payment", 2000, "2025-12-18T09:00:00Z")
    seed_monthly_deposit_hires(store, customer, [gen1], 2, (0,) * 4, required=(50000,) * 4)
    for rental_id, month, charged in ((2, 1, 10000), (3, 2, 20000), (4, 3, 30000), (5, 4, 40000)):
        insert_charge(store, rental_id, "rental", charged, f"2026-{month:02d}-05T09:00:00Z")
    insert_payment(store, customer, 2, "payment", 5000, "2026-02-06T09:00:00Z")
    insert_payment(store, customer, 3, "refund", 1000, "2026-03-06T09:00:00Z", "goodwill")
    insert_payment(store, customer, 4, "payment", 15000, "2026-04-06T09:00:00Z")
    insert_payment(store, customer, 5, "writeoff", 2000, "2026-04-07T09:00:00Z")
    insert_payment(store, customer, 2, "deposit", 9999, "2026-01-02T09:00:00Z")
    insert_payment(store, customer, 2, "refund", 8888, "2026-02-07T09:00:00Z", "Deposit refund")

    # SOUTH/SAW-1: opening 40,000, 10k charged and 20k paid monthly to zero.
    _hire(store, 12, customer, [saw], 0)
    insert_charge(store, 12, "rental", 40000, "2025-12-15T09:00:00Z")
    seed_monthly_deposit_hires(store, customer, [saw], 6, (0,) * 4, required=(50000,) * 4)
    for rental_id, month in ((6, 1), (7, 2), (8, 3), (9, 4)):
        insert_charge(store, rental_id, "rental", 10000, f"2026-{month:02d}-05T09:00:00Z")
        insert_payment(
            store, customer, rental_id, "payment", 20000, f"2026-{month:02d}-06T09:00:00Z"
        )

    # Shared NORTH hire: odd cents split evenly, remainder to GEN-2.
    _hire(store, 10, customer, [old, gen2], 1)
    insert_charge(store, 10, "damage", 10001, "2026-01-05T09:00:00Z")
    insert_payment(store, customer, 10, "payment", 4001, "2026-02-06T09:00:00Z")

    # Inactive EAST: one January charge, never settled.
    _hire(store, 13, customer, [east_asset], 1)
    insert_charge(store, 13, "other", 777, "2026-01-05T09:00:00Z")

    # Line-less rental and a rental-less payment: unattributed.
    _hire(store, 11, customer, [], 1)
    insert_charge(store, 11, "rental", 7777, "2026-01-05T09:00:00Z")
    insert_payment(store, customer, 11, "payment", 777, "2026-02-06T09:00:00Z")
    insert_rental_less_payment(store, customer, "payment", 555, "2026-03-06T09:00:00Z")
    return store


def test_balances_opening_carry_and_trend_are_exact(world: Store) -> None:
    before = audit_count(world)
    report = depot_balance_trend_report(world, START, END)
    assert audit_count(world) == before  # read-only
    depots = by_code(report["depots"], "depot_code")

    north = depots["NORTH"]
    assert north["rank"] == 1
    assert north["registered_asset_count"] == 3
    assert north["balance_asset_count"] == 3
    assert north["opening_balance_cents"] == 4000
    assert month_field(north["months"], "opening_balance_cents") == [4000, 24001, 35000, 66000]
    assert month_field(north["months"], "closing_balance_cents") == [24001, 35000, 66000, 89000]
    assert month_field(north["months"], "net_change_cents") == [20001, 10999, 31000, 23000]
    assert north["charges_cents"] == 110001
    assert north["payments_cents"] == 24001
    assert north["refunds_cents"] == 1000
    assert north["writeoffs_cents"] == 2000
    assert north["net_change_cents"] == 85000
    assert north["closing_balance_cents"] == 89000
    assert north["share_of_scope_closing_balance_percent"] == 99.13
    assert north["direction"] == "growing"
    assert north["momentum_cents"] == 95999
    assert north["momentum_percent"] == 162.71
    assert north["peak_month"] == "2026-04"
    assert north["peak_closing_balance_cents"] == 89000
    assert north["reasons"] == ["balance_growing", "outstanding_balance", "writeoffs_present"]

    south = depots["SOUTH"]
    assert south["opening_balance_cents"] == 40000
    assert month_field(south["months"], "closing_balance_cents") == [30000, 20000, 10000, 0]
    assert south["charges_cents"] == 40000
    assert south["payments_cents"] == 80000
    assert south["closing_balance_cents"] == 0
    assert south["direction"] == "declining"
    assert south["slope_cents_per_month"] == -10000.0
    assert south["reasons"] == ["balance_declining", "settled_in_full"]

    east = depots["EAST"]
    assert east["active"] is False
    assert east["closing_balance_cents"] == 777
    assert east["direction"] == "insufficient_data"
    assert east["reasons"] == [
        "single_active_month",
        "outstanding_balance",
        "inactive_depot_balance",
    ]

    empty = depots["EMPTY"]
    assert empty["closing_balance_cents"] == 0
    assert empty["direction"] == "insufficient_data"
    assert empty["reasons"] == ["no_balance_activity"]


def test_fleet_totals_and_reconciliation_are_exact(world: Store) -> None:
    report = depot_balance_trend_report(world, START, END)
    fleet = report["fleet_months"]
    assert month_field(fleet, "closing_balance_cents") == [54778, 55777, 76777, 89777]
    assert month_field(fleet, "unattributed_net_change_cents") == [7777, -777, -555, 0]
    totals = report["totals"]
    assert totals["opening_balance_cents"] == 44000
    assert totals["closing_balance_cents"] == 89777
    assert totals["charges_cents"] == 150778
    assert totals["payments_cents"] == 104001
    assert totals["refunds_cents"] == 1000
    assert totals["writeoffs_cents"] == 2000
    assert totals["net_change_cents"] == 45777
    assert totals["unattributed_charges_cents"] == 7777
    assert totals["unattributed_payments_cents"] == 1332
    assert totals["unattributed_closing_balance_cents"] == 6445
    assert totals["window_charges_cents"] == 158555
    assert totals["window_payments_cents"] == 105333
    assert totals["window_net_change_cents"] == 52222
    assert totals["window_opening_balance_cents"] == 44000
    assert totals["window_closing_balance_cents"] == 96222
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
        "insufficient_data": 2,
    }


def test_filters_limit_single_and_rows(world: Store) -> None:
    power = depot_balance_trend_report(world, START, END, category_code="POWER")
    totals = power["totals"]
    assert totals["opening_balance_cents"] == 4000
    assert totals["closing_balance_cents"] == 89000
    assert totals["charges_cents"] == 110001
    assert totals["out_of_scope_charges_cents"] == 40777
    assert totals["out_of_scope_payments_cents"] == 80000
    assert totals["out_of_scope_opening_balance_cents"] == 40000
    assert totals["out_of_scope_closing_balance_cents"] == 777
    assert_payment_totals_reconcile(
        totals, "", "unattributed_", "out_of_scope_", keys=RECONCILE_KEYS[:3]
    )

    limited = depot_balance_trend_report(world, START, END, limit=2)
    assert [e["depot_code"] for e in limited["depots"]] == ["NORTH", "EAST"]
    assert limited["truncated"] is True
    assert limited["totals"]["closing_balance_cents"] == 89777  # totals cover all

    single = depot_balance_trend(world, "SOUTH", START, END)
    assert single["depot"]["rank"] == 3
    assert single["depot"]["closing_balance_cents"] == 0
    with raises_code(NotFoundError, "depot_not_found"):
        depot_balance_trend(world, "NOWHERE", START, END)

    rows = depot_balance_trend_rows(depot_balance_trend_report(world, START, END))
    assert len(rows) == 16
    assert sum(int(r["net_change_cents"]) for r in rows) == 45777
    with raises_code(ValidationError, "bad_report"):
        depot_balance_trend_rows(
            {"depots": [{"depot_code": "X", "months": [{"month": "2026-01"}]}]}
        )


def test_partial_months_and_offsets(world: Store) -> None:
    partial = depot_balance_trend_report(world, "2026-01-15T00:00:00Z", END)
    assert partial["fleet_months"][0]["complete"] is False
    assert partial["totals"]["opening_balance_cents"] == 54778
    assert partial["totals"]["closing_balance_cents"] == 89777
    assert partial["totals"]["unattributed_opening_balance_cents"] == 7777

    offset = depot_balance_trend_report(
        world, "2026-01-01T05:30:00+05:30", "2026-05-01T05:30:00+05:30"
    )
    plain = depot_balance_trend_report(world, START, END)
    assert offset["totals"] == plain["totals"]
    assert offset["starts_at"] == plain["starts_at"]


def test_empty_store(store: Store) -> None:
    empty = depot_balance_trend_report(store, START, END)
    assert empty["depots"] == []
    assert empty["totals"]["closing_balance_cents"] == 0
    assert month_field(empty["fleet_months"], "closing_balance_cents") == [0, 0, 0, 0]


def test_validation_and_hostile_inputs(world: Store) -> None:
    assert_trend_validation(
        depot_balance_trend_report, world, "2026-01-01T00:00:00Z", "2026-05-01T00:00:00Z"
    )
    for tz in (BrokenTz(), WideTz()):
        with raises_code(ValidationError, "bad_time"):
            depot_balance_trend_report(world, datetime(2026, 1, 1, tzinfo=tz), END)
    with raises_code(ValidationError, "bad_time"):
        depot_balance_trend_report(
            world, START, datetime(9999, 12, 31, 23, 0, tzinfo=timezone(timedelta(hours=-14)))
        )
    with raises_code(NotFoundError, "depot_not_found"):
        depot_balance_trend_report(world, START, END, depot_code="NOWHERE")
    with raises_code(NotFoundError, "category_not_found"):
        depot_balance_trend_report(world, START, END, category_code="NOWHERE")
