"""Kit balance trend: exact balances, attribution and reconciliation."""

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
    insert_kit,
    insert_payment,
    insert_rental_less_payment,
    insert_returned_rental,
    month_field,
    raises_code,
    seed_monthly_deposit_hires,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.kit_balance_trend import (
    kit_balance_trend,
    kit_balance_trend_report,
    kit_balance_trend_rows,
)
from kitward.store import Store

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
END = datetime(2026, 5, 1, tzinfo=timezone.utc)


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

    # Whole POWER-KIT hires: opening 8,000 (12,000 charged, 4,000 paid in
    # December), then charges grow 20k..80k against part settlements.
    _hire(store, 1, customer, [gen, drill], 0)
    insert_charge(store, 1, "rental", 12000, "2025-12-15T09:00:00Z")
    insert_payment(store, customer, 1, "payment", 4000, "2025-12-18T09:00:00Z")
    seed_monthly_deposit_hires(store, customer, [gen, drill], 2, (0,) * 4, (50000,) * 4)
    for rental_id, month, charged in (
        (2, 1, 20000),
        (3, 2, 40000),
        (4, 3, 60000),
        (5, 4, 80000),
    ):
        insert_charge(store, rental_id, "rental", charged, f"2026-{month:02d}-05T09:00:00Z")
    insert_payment(store, customer, 2, "payment", 10000, "2026-02-06T09:00:00Z")
    insert_payment(store, customer, 3, "refund", 2000, "2026-03-06T09:00:00Z", "goodwill")
    insert_payment(store, customer, 4, "payment", 30000, "2026-04-06T09:00:00Z")
    insert_payment(store, customer, 5, "writeoff", 4000, "2026-04-07T09:00:00Z")
    # Custody never moves the balance: a deposit row and a deposit refund.
    insert_payment(store, customer, 2, "deposit", 9999, "2026-01-02T09:00:00Z")
    insert_payment(store, customer, 2, "refund", 8888, "2026-02-07T09:00:00Z", "Deposit refund")

    # SAW-KIT: opening 40,000, then 10k charged and 20k paid monthly to zero.
    _hire(store, 12, customer, [saw], 0)
    insert_charge(store, 12, "rental", 40000, "2025-12-15T09:00:00Z")
    seed_monthly_deposit_hires(store, customer, [saw], 6, (0,) * 4, (50000,) * 4)
    for rental_id, month in ((6, 1), (7, 2), (8, 3), (9, 4)):
        insert_charge(store, rental_id, "rental", 10000, f"2026-{month:02d}-05T09:00:00Z")
        insert_payment(
            store, customer, rental_id, "payment", 20000, f"2026-{month:02d}-06T09:00:00Z"
        )

    # Partial POWER-KIT hire beside an unkitted asset: odd cents split
    # evenly, the remainder to DRILL-1, first line by depot then code.
    _hire(store, 10, customer, [drill, loose], 1)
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
    report = kit_balance_trend_report(world, START, END)
    assert audit_count(world) == before  # read-only
    kits = by_code(report["kits"], "kit_code")

    power = kits["POWER-KIT"]
    assert power["rank"] == 1
    assert power["components"] == 2
    assert power["opening_balance_cents"] == 8000
    assert month_field(power["months"], "opening_balance_cents") == [
        8000,
        33001,
        61000,
        123000,
    ]
    assert month_field(power["months"], "closing_balance_cents") == [
        33001,
        61000,
        123000,
        169000,
    ]
    assert month_field(power["months"], "net_change_cents") == [25001, 27999, 62000, 46000]
    assert month_field(power["months"], "charges_cents") == [25001, 40000, 60000, 80000]
    assert power["charges_cents"] == 205001
    assert power["payments_cents"] == 42001
    assert power["refunds_cents"] == 2000
    assert power["writeoffs_cents"] == 4000
    assert power["net_change_cents"] == 161000
    assert power["closing_balance_cents"] == 169000
    assert power["settlement_rate_percent"] == 21.46
    assert power["share_of_attributed_closing_balance_percent"] == 67.06
    assert power["whole_event_count"] == 8
    assert power["partial_event_count"] == 2
    assert power["rental_count"] == 5
    assert power["closing_balance_per_rental_cents"] == 33800.0
    assert power["closing_balance_per_component_cents"] == 84500.0
    assert power["direction"] == "growing"
    assert power["slope_cents_per_month"] == 46999.7
    assert power["momentum_cents"] == 197999
    assert power["peak_month"] == "2026-04"
    assert power["peak_closing_balance_cents"] == 169000
    assert power["reasons"] == ["balance_growing", "outstanding_balance", "writeoffs_present"]

    # GEN-1 alone: exactly half the whole hires, none of the partial one.
    gen = kits["GEN-KIT"]
    assert gen["rank"] == 2
    assert gen["opening_balance_cents"] == 4000
    assert month_field(gen["months"], "closing_balance_cents") == [14000, 29000, 60000, 83000]
    assert gen["charges_cents"] == 100000
    assert gen["payments_cents"] == 20000
    assert gen["closing_balance_cents"] == 83000
    assert gen["share_of_attributed_closing_balance_percent"] == 32.94
    assert gen["whole_event_count"] == 8
    assert gen["partial_event_count"] == 0
    assert gen["direction"] == "growing"
    assert gen["slope_cents_per_month"] == 23800.0
    assert gen["momentum_cents"] == 100000
    assert gen["momentum_percent"] == 232.56

    saw = kits["SAW-KIT"]
    assert saw["opening_balance_cents"] == 40000
    assert month_field(saw["months"], "closing_balance_cents") == [30000, 20000, 10000, 0]
    assert saw["charges_cents"] == 40000
    assert saw["payments_cents"] == 80000
    assert saw["closing_balance_cents"] == 0
    assert saw["direction"] == "declining"
    assert saw["slope_cents_per_month"] == -10000.0
    assert saw["reasons"] == ["balance_declining", "settled_in_full", "unrentable_component"]

    empty = kits["EMPTY-KIT"]
    assert empty["closing_balance_cents"] == 0
    assert empty["direction"] == "insufficient_data"
    assert empty["reasons"] == ["no_balance_activity", "empty"]


def test_fleet_totals_and_reconciliation_are_exact(world: Store) -> None:
    report = kit_balance_trend_report(world, START, END)
    fleet = report["fleet_months"]
    # Attributed closings count the shared GEN-1 in both of its kits.
    assert month_field(fleet, "closing_balance_cents") == [77001, 110000, 193000, 252000]
    assert month_field(fleet, "unattributed_net_change_cents") == [7777, -777, -555, 0]
    totals = report["totals"]
    assert totals["opening_balance_cents"] == 52000
    assert totals["closing_balance_cents"] == 252000
    assert totals["charges_cents"] == 345001
    assert totals["payments_cents"] == 142001
    assert totals["net_change_cents"] == 200000
    # Distinct counts each kitted share once; unkitted is LOOSE-1 alone.
    assert totals["distinct_opening_balance_cents"] == 48000
    assert totals["distinct_charges_cents"] == 245001
    assert totals["distinct_payments_cents"] == 122001
    assert totals["distinct_closing_balance_cents"] == 169000
    assert totals["unkitted_charges_cents"] == 5000
    assert totals["unkitted_payments_cents"] == 2000
    assert totals["unkitted_closing_balance_cents"] == 3000
    assert totals["unattributed_charges_cents"] == 7777
    assert totals["unattributed_payments_cents"] == 1332
    assert totals["unattributed_closing_balance_cents"] == 6445
    assert totals["window_charges_cents"] == 257778
    assert totals["window_payments_cents"] == 125333
    assert totals["window_refunds_cents"] == 2000
    assert totals["window_writeoffs_cents"] == 4000
    assert totals["window_net_change_cents"] == 130445
    assert totals["window_opening_balance_cents"] == 48000
    assert totals["window_closing_balance_cents"] == 178445
    # Custody in the window is beside the balance, never netted into it.
    assert totals["window_excluded_deposit_cents"] == 9999
    assert totals["window_excluded_deposit_refund_cents"] == 8888
    assert totals["window_excluded_custody_count"] == 2
    assert_payment_totals_reconcile(
        totals,
        "distinct_",
        "unkitted_",
        "unattributed_",
        keys=("charges_cents", "payments_cents", "net_change_cents", "event_count"),
    )  # distinct + unkitted + unattributed = window, every column
    assert totals["direction_counts"] == {
        "growing": 2,
        "stable": 0,
        "declining": 1,
        "insufficient_data": 1,
    }
    assert totals["highest_closing_kit"] == "POWER-KIT"


def test_filter_limit_single_and_rows(world: Store) -> None:
    filtered = kit_balance_trend_report(world, START, END, kit_code="GEN-KIT")
    assert [e["kit_code"] for e in filtered["kits"]] == ["GEN-KIT"]
    assert filtered["kits"][0]["rank"] == 2  # fleet rank kept
    assert filtered["totals"]["closing_balance_cents"] == 252000  # totals cover all
    with raises_code(NotFoundError, "kit_not_found"):
        kit_balance_trend_report(world, START, END, kit_code="NOPE-KIT")

    limited = kit_balance_trend_report(world, START, END, limit=1)
    assert [e["kit_code"] for e in limited["kits"]] == ["POWER-KIT"]
    assert limited["truncated"] is True
    assert limited["totals"]["closing_balance_cents"] == 252000

    single = kit_balance_trend(world, "SAW-KIT", START, END)
    assert single["kit"]["rank"] == 3
    assert single["kit"]["closing_balance_cents"] == 0
    with raises_code(NotFoundError, "kit_not_found"):
        kit_balance_trend(world, "NOPE-KIT", START, END)

    rows = kit_balance_trend_rows(kit_balance_trend_report(world, START, END))
    assert len(rows) == 16
    assert sum(int(r["net_change_cents"]) for r in rows) == 200000
    with raises_code(ValidationError, "bad_report"):
        kit_balance_trend_rows({"kits": [{"kit_code": "X", "months": [{"month": "2026-01"}]}]})


def test_partial_months_and_offsets(world: Store) -> None:
    partial = kit_balance_trend_report(world, "2026-01-15T00:00:00Z", END)
    assert partial["fleet_months"][0]["complete"] is False
    # Everything before 15 January folds into the opening balance.
    assert partial["totals"]["opening_balance_cents"] == 77001
    assert partial["totals"]["closing_balance_cents"] == 252000
    assert partial["totals"]["unattributed_opening_balance_cents"] == 7777

    offset = kit_balance_trend_report(
        world, "2026-01-01T05:30:00+05:30", "2026-05-01T05:30:00+05:30"
    )
    plain = kit_balance_trend_report(world, START, END)
    assert offset["totals"] == plain["totals"]
    assert offset["starts_at"] == plain["starts_at"]


def test_empty_store(store: Store) -> None:
    empty = kit_balance_trend_report(store, START, END)
    assert empty["kits"] == []
    assert empty["totals"]["closing_balance_cents"] == 0
    assert month_field(empty["fleet_months"], "closing_balance_cents") == [0, 0, 0, 0]


def test_validation_and_hostile_inputs(world: Store) -> None:
    assert_trend_validation(
        kit_balance_trend_report, world, "2026-01-01T00:00:00Z", "2026-05-01T00:00:00Z"
    )
    for tz in (BrokenTz(), WideTz()):
        with raises_code(ValidationError, "bad_time"):
            kit_balance_trend_report(world, datetime(2026, 1, 1, tzinfo=tz), END)
    with raises_code(ValidationError, "bad_time"):
        kit_balance_trend_report(
            world, START, datetime(9999, 12, 31, 23, 0, tzinfo=timezone(timedelta(hours=-14)))
        )
