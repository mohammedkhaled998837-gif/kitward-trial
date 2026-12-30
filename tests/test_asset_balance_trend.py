"""Asset balance trend: exact balances, opening carry and reconciliation."""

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
from kitward.asset_balance_trend import (
    asset_balance_trend,
    asset_balance_trend_report,
    asset_balance_trend_rows,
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
    customer = insert_customer(store, "CUST-1")
    gen1 = insert_asset(store, "GEN-1", north, power)
    gen2 = insert_asset(store, "GEN-2", north, power)
    saw = insert_asset(store, "SAW-1", south, tool)
    old = insert_asset(store, "OLD-1", north, power, status="retired")
    insert_asset(store, "IDLE-1", south, tool)

    # GEN-1: opening 4,000 (6,000 charged, 2,000 paid in December), then
    # charges grow 10k..40k against part payments, a refund and a write-off.
    _hire(store, 1, customer, [gen1], 0)
    insert_charge(store, 1, "rental", 6000, "2025-12-15T09:00:00Z")
    insert_payment(store, customer, 1, "payment", 2000, "2025-12-18T09:00:00Z")
    seed_monthly_deposit_hires(store, customer, [gen1], 2, (0,) * 4, (50000,) * 4)
    for month, charged in enumerate((10000, 20000, 30000, 40000), start=1):
        insert_charge(store, month + 1, "rental", charged, f"2026-{month:02d}-05T09:00:00Z")
    insert_payment(store, customer, 2, "payment", 5000, "2026-02-06T09:00:00Z")
    insert_payment(store, customer, 3, "refund", 1000, "2026-03-06T09:00:00Z", "goodwill")
    insert_payment(store, customer, 4, "payment", 15000, "2026-04-06T09:00:00Z")
    insert_payment(store, customer, 5, "writeoff", 2000, "2026-04-07T09:00:00Z")
    # Custody never moves the balance: a deposit row and a deposit refund.
    insert_payment(store, customer, 2, "deposit", 9999, "2026-01-02T09:00:00Z")
    insert_payment(store, customer, 2, "refund", 8888, "2026-02-07T09:00:00Z", "Deposit refund")

    # SAW-1: opening 40,000, then 10k charged and 20k paid monthly to zero.
    _hire(store, 12, customer, [saw], 0)
    insert_charge(store, 12, "rental", 40000, "2025-12-15T09:00:00Z")
    seed_monthly_deposit_hires(store, customer, [saw], 6, (0,) * 4, (50000,) * 4)
    for month in range(1, 5):
        insert_charge(store, month + 5, "rental", 10000, f"2026-{month:02d}-05T09:00:00Z")
        insert_payment(
            store, customer, month + 5, "payment", 20000, f"2026-{month:02d}-06T09:00:00Z"
        )

    # Shared hire: odd cents split evenly, remainder to GEN-2 (first by code).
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
    report = asset_balance_trend_report(world, START, END)
    assert audit_count(world) == before  # read-only
    assets = by_code(report["assets"], "asset_code")

    gen = assets["GEN-1"]
    assert gen["rank"] == 1
    assert gen["opening_balance_cents"] == 4000
    assert month_field(gen["months"], "opening_balance_cents") == [4000, 14000, 29000, 60000]
    assert month_field(gen["months"], "closing_balance_cents") == [14000, 29000, 60000, 83000]
    assert month_field(gen["months"], "net_change_cents") == [10000, 15000, 31000, 23000]
    assert month_field(gen["months"], "charges_cents") == [10000, 20000, 30000, 40000]
    assert month_field(gen["months"], "settlement_rate_percent") == [0.0, 25.0, -3.33, 42.5]
    assert gen["charges_cents"] == 100000
    assert gen["payments_cents"] == 20000
    assert gen["refunds_cents"] == 1000
    assert gen["writeoffs_cents"] == 2000
    assert gen["net_change_cents"] == 79000
    assert gen["closing_balance_cents"] == 83000
    assert gen["settlement_rate_percent"] == 21.0
    assert gen["share_of_scope_closing_balance_percent"] == 93.26
    assert gen["months"][3]["trailing_3m_average_closing_balance_cents"] == 57333.33
    assert gen["direction"] == "growing"
    assert gen["slope_cents_per_month"] == 23800.0
    assert gen["momentum_cents"] == 100000
    assert gen["momentum_percent"] == 232.56
    assert gen["peak_month"] == "2026-04"
    assert gen["peak_closing_balance_cents"] == 83000
    assert gen["reasons"] == ["balance_growing", "outstanding_balance", "writeoffs_present"]

    saw = assets["SAW-1"]
    assert saw["opening_balance_cents"] == 40000
    assert month_field(saw["months"], "closing_balance_cents") == [30000, 20000, 10000, 0]
    assert saw["charges_cents"] == 40000
    assert saw["payments_cents"] == 80000
    assert saw["closing_balance_cents"] == 0
    assert saw["direction"] == "declining"
    assert saw["slope_cents_per_month"] == -10000.0
    assert saw["reasons"] == ["balance_declining", "settled_in_full"]

    # The shared hire's odd cents land on GEN-2, first line by depot/code.
    assert month_field(assets["GEN-2"]["months"], "closing_balance_cents") == [
        5001,
        3000,
        3000,
        3000,
    ]
    assert month_field(assets["OLD-1"]["months"], "closing_balance_cents") == [
        5000,
        3000,
        3000,
        3000,
    ]
    assert assets["OLD-1"]["reasons"] == [
        "balance_declining",
        "outstanding_balance",
        "balance_after_retirement",
    ]

    idle = assets["IDLE-1"]
    assert idle["closing_balance_cents"] == 0
    assert idle["direction"] == "insufficient_data"
    assert idle["reasons"] == ["no_balance_activity"]


def test_fleet_totals_and_reconciliation_are_exact(world: Store) -> None:
    report = asset_balance_trend_report(world, START, END)
    fleet = report["fleet_months"]
    assert month_field(fleet, "closing_balance_cents") == [54001, 55000, 76000, 89000]
    assert month_field(fleet, "unattributed_net_change_cents") == [7777, -777, -555, 0]
    totals = report["totals"]
    assert totals["opening_balance_cents"] == 44000
    assert totals["closing_balance_cents"] == 89000
    assert totals["charges_cents"] == 150001
    assert totals["payments_cents"] == 104001
    assert totals["refunds_cents"] == 1000
    assert totals["writeoffs_cents"] == 2000
    assert totals["net_change_cents"] == 45000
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
        "declining": 3,
        "insufficient_data": 1,
    }


def test_filters_limit_single_and_rows(world: Store) -> None:
    north = asset_balance_trend_report(world, START, END, depot_code="NORTH")
    assert [e["asset_code"] for e in north["assets"]] == ["GEN-1", "GEN-2", "OLD-1"]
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

    tool = asset_balance_trend_report(world, START, END, category_code="TOOL")
    assert {e["asset_code"] for e in tool["assets"]} == {"SAW-1", "IDLE-1"}
    assert tool["totals"]["closing_balance_cents"] == 0

    limited = asset_balance_trend_report(world, START, END, limit=2)
    assert [e["asset_code"] for e in limited["assets"]] == ["GEN-1", "GEN-2"]
    assert limited["truncated"] is True
    assert limited["totals"]["closing_balance_cents"] == 89000  # totals cover all

    single = asset_balance_trend(world, "SAW-1", START, END)
    assert single["asset"]["rank"] == 4
    assert single["asset"]["closing_balance_cents"] == 0
    with raises_code(NotFoundError, "asset_not_found"):
        asset_balance_trend(world, "NOPE-1", START, END)

    rows = asset_balance_trend_rows(asset_balance_trend_report(world, START, END))
    assert len(rows) == 20
    assert sum(int(r["net_change_cents"]) for r in rows) == 45000
    with raises_code(ValidationError, "bad_report"):
        asset_balance_trend_rows(
            {"assets": [{"asset_code": "X", "months": [{"month": "2026-01"}]}]}
        )


def test_partial_months_and_offsets(world: Store) -> None:
    partial = asset_balance_trend_report(world, "2026-01-15T00:00:00Z", END)
    assert partial["fleet_months"][0]["complete"] is False
    # Everything before 15 January folds into the opening balance.
    assert partial["totals"]["opening_balance_cents"] == 54001
    assert partial["totals"]["closing_balance_cents"] == 89000
    assert partial["totals"]["unattributed_opening_balance_cents"] == 7777

    offset = asset_balance_trend_report(
        world, "2026-01-01T05:30:00+05:30", "2026-05-01T05:30:00+05:30"
    )
    plain = asset_balance_trend_report(world, START, END)
    assert offset["totals"] == plain["totals"]
    assert offset["starts_at"] == plain["starts_at"]


def test_empty_store(store: Store) -> None:
    empty = asset_balance_trend_report(store, START, END)
    assert empty["assets"] == []
    assert empty["totals"]["closing_balance_cents"] == 0
    assert month_field(empty["fleet_months"], "closing_balance_cents") == [0, 0, 0, 0]


def test_validation_and_hostile_inputs(world: Store) -> None:
    assert_trend_validation(
        asset_balance_trend_report, world, "2026-01-01T00:00:00Z", "2026-05-01T00:00:00Z"
    )
    for tz in (BrokenTz(), WideTz()):
        with raises_code(ValidationError, "bad_time"):
            asset_balance_trend_report(world, datetime(2026, 1, 1, tzinfo=tz), END)
    with raises_code(ValidationError, "bad_time"):
        asset_balance_trend_report(
            world, START, datetime(9999, 12, 31, 23, 0, tzinfo=timezone(timedelta(hours=-14)))
        )
    with raises_code(NotFoundError, "depot_not_found"):
        asset_balance_trend_report(world, START, END, depot_code="NOWHERE")
    with raises_code(NotFoundError, "category_not_found"):
        asset_balance_trend_report(world, START, END, category_code="NOWHERE")
