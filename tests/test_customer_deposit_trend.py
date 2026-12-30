"""Customer deposit trend: exact custody flow, closing stock, trend."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from conftest import (
    BrokenTz,
    assert_trend_validation,
    audit_count,
    by_code,
    empty_trend_report,
    insert_asset,
    insert_category,
    insert_customer,
    insert_depot,
    insert_payment,
    insert_rental_less_payment,
    insert_returned_rental,
    month_field,
    raises_code,
)
from kitward.customer_deposit_trend import (
    customer_deposit_trend,
    customer_deposit_trend_report,
    customer_deposit_trend_rows,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
END = datetime(2026, 5, 1, tzinfo=timezone.utc)


@pytest.fixture()
def world(store: Store) -> Store:
    north, south = insert_depot(store, "NORTH"), insert_depot(store, "SOUTH")
    power, tool = insert_category(store, "POWER"), insert_category(store, "TOOL")
    alpha = insert_customer(store, "ALPHA", credit_limit_cents=200_000)
    beta = insert_customer(store, "BETA")
    gamma = insert_customer(store, "GAMMA", blocked=1)
    insert_customer(store, "EMPTY")
    gen = insert_asset(store, "GEN-1", north, power)
    saw = insert_asset(store, "SAW-1", south, tool)

    def hire(rental: int, customer: int, assets: list[int], out: str, due: str, held: int) -> None:
        insert_returned_rental(
            store, rental, customer, assets, checked_out_at=out, due_at=due, deposit_held_cents=held
        )
        insert_payment(store, customer, rental, "deposit", held, out)

    # ALPHA: 20k opening, then 10k/20k/30k taken, 5k + 10k handed back.
    hire(1, alpha, [gen], "2025-12-20T09:00:00Z", "2026-01-09T09:00:00Z", 20000)
    hire(5, alpha, [gen], "2026-01-10T09:00:00Z", "2026-04-09T09:00:00Z", 10000)
    hire(6, alpha, [gen], "2026-02-10T09:00:00Z", "2026-04-09T09:00:00Z", 20000)
    hire(7, alpha, [gen], "2026-03-10T09:00:00Z", "2026-05-09T09:00:00Z", 30000)
    insert_payment(store, alpha, 1, "refund", 5000, "2026-02-05T09:00:00Z", "Deposit Refund part")
    insert_payment(store, alpha, 5, "refund", 10000, "2026-04-10T09:00:00Z", "deposit refund")
    # Ordinary cash/write-offs never move custody.
    insert_payment(store, alpha, 1, "payment", 99999, "2026-01-06T09:00:00Z")
    insert_payment(store, alpha, 1, "refund", 8888, "2026-02-06T09:00:00Z", "goodwill")
    insert_payment(store, alpha, 1, "writeoff", 7777, "2026-03-06T09:00:00Z")

    # BETA: 40k opening handed back 10k a month to zero.
    hire(2, beta, [saw], "2025-12-20T09:00:00Z", "2026-01-09T09:00:00Z", 40000)
    for month in (1, 2, 3, 4):
        insert_payment(
            store, beta, 2, "refund", 10000, f"2026-{month:02d}-05T09:00:00Z", "deposit refund"
        )

    # GAMMA blocked: custody with no rental still counts whole for them.
    insert_returned_rental(
        store,
        3,
        gamma,
        [],
        checked_out_at="2026-01-02T09:00:00Z",
        due_at="2026-01-09T09:00:00Z",
        deposit_held_cents=0,
    )
    insert_rental_less_payment(store, gamma, "deposit", 7777, "2026-01-05T09:00:00Z")
    insert_rental_less_payment(
        store, gamma, "refund", 7777, "2026-02-06T09:00:00Z", "deposit refund"
    )
    return store


def test_exact_months_trend_stock_and_ranking(world: Store) -> None:
    before = audit_count(world)
    report = customer_deposit_trend_report(world, START, END)
    assert audit_count(world) == before  # read-only
    assert month_field(report["months"], "month") == ["2026-01", "2026-02", "2026-03", "2026-04"]
    assert all(month_field(report["months"], "complete"))
    assert [e["customer_code"] for e in report["customers"]] == ["ALPHA", "GAMMA", "BETA", "EMPTY"]
    customers = by_code(report["customers"], "customer_code")

    alpha = customers["ALPHA"]
    assert alpha["rank"] == 1 and alpha["blocked"] is False
    assert alpha["opening_cents"] == 20000
    assert month_field(alpha["months"], "taken_cents") == [10000, 20000, 30000, 0]
    assert month_field(alpha["months"], "refunded_cents") == [0, 5000, 0, 10000]
    assert month_field(alpha["months"], "net_flow_cents") == [10000, 15000, 30000, -10000]
    assert month_field(alpha["months"], "opening_cents") == [20000, 30000, 45000, 75000]
    assert month_field(alpha["months"], "closing_cents") == [30000, 45000, 75000, 65000]
    assert month_field(alpha["months"], "taken_count") == [1, 1, 1, 0]
    assert month_field(alpha["months"], "refund_count") == [0, 1, 0, 1]
    assert month_field(alpha["months"], "rental_count") == [1, 2, 1, 1]
    assert month_field(alpha["months"], "change_percent") == [None, 50.0, 66.67, -13.33]
    assert month_field(alpha["months"], "refund_rate_percent") == [0.0, 25.0, 0.0, None]
    assert month_field(alpha["months"], "trailing_3m_average_net_flow_cents") == [
        None,
        None,
        18333.33,
        11666.67,
    ]
    assert alpha["taken_cents"] == 60000 and alpha["refunded_cents"] == 15000
    assert alpha["net_flow_cents"] == 45000 and alpha["closing_cents"] == 65000
    assert alpha["custody_event_count"] == 5 and alpha["rental_count"] == 4
    assert alpha["direction"] == "growing"
    assert alpha["slope_cents_per_month"] == 13500.0
    assert alpha["mean_monthly_closing_cents"] == 53750.0
    assert alpha["first_half_average_closing_cents"] == 37500.0
    assert alpha["second_half_average_closing_cents"] == 70000.0
    assert alpha["momentum_cents"] == 32500.0 and alpha["momentum_percent"] == 86.67
    assert alpha["peak_month"] == "2026-03" and alpha["peak_closing_cents"] == 75000
    assert alpha["trough_month"] == "2026-01" and alpha["trough_closing_cents"] == 30000
    assert alpha["share_of_scope_closing_percent"] == 100.0
    assert alpha["refund_rate_percent"] == 25.0 and alpha["return_rate_percent"] == 18.75
    assert alpha["average_taken_cents"] == 20000.0 and alpha["average_refund_cents"] == 7500.0
    # Stock at ends_at reconciles with flow closing exactly.
    assert alpha["held_rental_count"] == 4
    assert alpha["awaiting_refund_count"] == 2 and alpha["awaiting_refund_cents"] == 35000
    assert alpha["oldest_awaiting_returned_at"] == "2026-01-09T09:00:00Z"
    assert alpha["still_out_count"] == 1 and alpha["still_out_cents"] == 30000
    assert alpha["stock_remaining_cents"] == 65000 and alpha["custody_difference_cents"] == 0
    assert alpha["reasons"] == ["custody_growing", "awaiting_refund", "custody_concentrated"]

    beta = customers["BETA"]
    assert beta["rank"] == 3 and beta["opening_cents"] == 40000
    assert month_field(beta["months"], "closing_cents") == [30000, 20000, 10000, 0]
    assert beta["taken_cents"] == 0 and beta["refunded_cents"] == 40000
    assert beta["direction"] == "declining" and beta["slope_cents_per_month"] == -10000.0
    assert beta["momentum_cents"] == -20000.0 and beta["momentum_percent"] == -80.0
    assert beta["refund_rate_percent"] is None and beta["return_rate_percent"] == 100.0
    assert beta["average_taken_cents"] is None and beta["average_refund_cents"] == 10000.0
    assert beta["held_rental_count"] == 1 and beta["awaiting_refund_count"] == 0
    assert beta["stock_remaining_cents"] == 0 and beta["custody_difference_cents"] == 0
    assert beta["reasons"] == ["refunds_exceed_taken"]

    gamma = customers["GAMMA"]
    assert gamma["rank"] == 2 and gamma["blocked"] is True
    assert month_field(gamma["months"], "closing_cents") == [7777, 0, 0, 0]
    assert gamma["taken_cents"] == 7777 and gamma["refunded_cents"] == 7777
    assert gamma["direction"] == "declining" and gamma["slope_cents_per_month"] == -2333.1
    assert gamma["rental_count"] == 0 and gamma["held_rental_count"] == 0
    assert gamma["reasons"] == ["blocked_customer"]

    empty = customers["EMPTY"]
    assert empty["closing_cents"] == 0 and empty["direction"] == "insufficient_data"
    assert empty["peak_month"] is None and empty["reasons"] == ["no_deposits"]


def test_fleet_months_and_reconciliation(world: Store) -> None:
    report = customer_deposit_trend_report(world, START, END)
    fleet = report["fleet_months"]
    assert month_field(fleet, "taken_cents") == [17777, 20000, 30000, 0]
    assert month_field(fleet, "refunded_cents") == [10000, 22777, 10000, 20000]
    assert month_field(fleet, "closing_cents") == [67777, 65000, 85000, 65000]
    assert month_field(fleet, "active_customer_count") == [3, 3, 2, 2]
    totals = report["totals"]
    assert totals["opening_cents"] == 60000 and totals["closing_cents"] == 65000
    assert totals["taken_cents"] == 67777 and totals["refunded_cents"] == 62777
    assert totals["net_flow_cents"] == 5000 and totals["custody_event_count"] == 11
    assert totals["out_of_scope_opening_cents"] == 0 and totals["all_opening_cents"] == 60000
    assert totals["window_taken_cents"] == 67777 and totals["window_refunded_cents"] == 62777
    assert totals["held_rental_count"] == 5 and totals["awaiting_refund_cents"] == 35000
    assert totals["still_out_cents"] == 30000 and totals["stock_remaining_cents"] == 65000
    assert totals["custody_difference_cents"] == 0
    assert totals["direction_counts"] == {
        "growing": 1,
        "stable": 0,
        "declining": 2,
        "insufficient_data": 1,
    }
    for key in ("taken_cents", "refunded_cents", "net_flow_cents", "custody_event_count"):
        assert totals[key] + totals[f"out_of_scope_{key}"] == totals[f"window_{key}"]
    assert totals["opening_cents"] + totals["net_flow_cents"] == totals["closing_cents"]


def test_filters_limit_single_and_rows(world: Store) -> None:
    north = customer_deposit_trend_report(world, START, END, depot_code="NORTH")
    assert north["totals"]["opening_cents"] == 20000
    assert north["totals"]["closing_cents"] == 65000
    assert north["totals"]["out_of_scope_opening_cents"] == 40000
    assert north["totals"]["out_of_scope_taken_cents"] == 7777
    assert north["totals"]["out_of_scope_refunded_cents"] == 47777
    assert north["totals"]["out_of_scope_closing_cents"] == 0
    assert by_code(north["customers"], "customer_code")["BETA"]["closing_cents"] == 0
    tool = customer_deposit_trend_report(world, START, END, category_code="TOOL")
    assert tool["totals"]["opening_cents"] == 40000 and tool["totals"]["closing_cents"] == 0
    assert tool["totals"]["out_of_scope_closing_cents"] == 65000

    only = customer_deposit_trend_report(world, START, END, customer_code="GAMMA")
    assert [e["customer_code"] for e in only["customers"]] == ["GAMMA"]
    assert only["customers"][0]["rank"] == 2 and only["totals"]["closing_cents"] == 65000
    limited = customer_deposit_trend_report(world, START, END, limit=2)
    assert [e["customer_code"] for e in limited["customers"]] == ["ALPHA", "GAMMA"]
    assert limited["truncated"] is True and limited["totals"]["closing_cents"] == 65000

    single = customer_deposit_trend(world, "BETA", START, END)
    assert single["customer"]["customer_code"] == "BETA" and single["customer"]["rank"] == 3
    with raises_code(NotFoundError, "customer_not_found"):
        customer_deposit_trend(world, "NOPE", START, END)

    rows = customer_deposit_trend_rows(customer_deposit_trend_report(world, START, END))
    assert len(rows) == 16 and rows[0]["customer_code"] == "ALPHA"
    assert sum(r["taken_cents"] for r in rows) == 67777
    assert sum(r["closing_cents"] for r in rows) == 282777
    with raises_code(ValidationError, "bad_report"):
        customer_deposit_trend_rows({"customers": [{"customer_code": "X"}]})
    with raises_code(ValidationError, "bad_report"):
        customer_deposit_trend_rows({})


def test_partial_months_offset_and_empty(world: Store, tmp_path: Path) -> None:
    partial = customer_deposit_trend_report(world, "2026-01-15T00:00:00Z", "2026-02-15T00:00:00Z")
    assert month_field(partial["months"], "complete") == [False, False]
    assert partial["totals"]["opening_cents"] == 67777
    assert partial["totals"]["taken_cents"] == 20000
    assert partial["totals"]["refunded_cents"] == 22777
    assert partial["totals"]["closing_cents"] == 65000
    offset = customer_deposit_trend_report(
        world, "2026-01-01T02:00:00+02:00", "2026-05-01T02:00:00+02:00"
    )
    assert offset["totals"]["closing_cents"] == 65000
    empty = empty_trend_report(tmp_path, customer_deposit_trend_report, START, END)
    assert empty["customers"] == [] and empty["totals"]["closing_cents"] == 0
    assert month_field(empty["fleet_months"], "closing_cents") == [0, 0, 0, 0]


def test_validation(world: Store) -> None:
    assert_trend_validation(
        customer_deposit_trend_report, world, "2026-01-01T00:00:00Z", "2026-05-01T00:00:00Z"
    )
    with raises_code(ValidationError, "bad_time"):
        customer_deposit_trend_report(world, datetime(2026, 1, 1, tzinfo=BrokenTz()), END)
    with raises_code(NotFoundError, "customer_not_found"):
        customer_deposit_trend_report(world, START, END, customer_code="NOPE")
    with raises_code(NotFoundError, "depot_not_found"):
        customer_deposit_trend_report(world, START, END, depot_code="EAST")
    with raises_code(NotFoundError, "category_not_found"):
        customer_deposit_trend_report(world, START, END, category_code="HEAVY")
