"""Customer payment trend: exact cash months, slope and reconciliation."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from conftest import (
    assert_trend_validation,
    audit_count,
    by_code,
    insert_asset,
    insert_category,
    insert_customer,
    insert_depot,
    insert_payment,
    insert_returned_rental,
    month_field,
    raises_code,
    seed_cash_trend_streams,
)
from kitward.customer_payment_trend import (
    customer_payment_trend,
    customer_payment_trend_report,
    customer_payment_trend_rows,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
END = datetime(2026, 5, 1, tzinfo=timezone.utc)


@pytest.fixture()
def world(store: Store) -> Store:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    tool = insert_category(store, "TOOL")
    alpha = insert_customer(store, "ALPHA", credit_limit_cents=200_000)
    beta = insert_customer(store, "BETA")
    gamma = insert_customer(store, "GAMMA", blocked=1)
    insert_customer(store, "EMPTY")
    gen = insert_asset(store, "GEN-1", north, power)
    saw = insert_asset(store, "SAW-1", south, tool)

    seed_cash_trend_streams(store, alpha, [gen], beta, [saw])

    # Blocked, and cash with no lines / no rental still counts whole for
    # the named customer, never guessed onto anyone else.
    insert_returned_rental(
        store,
        3,
        gamma,
        [],
        checked_out_at="2026-01-02T09:00:00Z",
        due_at="2026-01-09T09:00:00Z",
        deposit_held_cents=0,
    )
    insert_payment(store, gamma, 3, "payment", 10001, "2026-01-05T09:00:00Z")
    insert_payment(store, gamma, 3, "payment", 7777, "2026-02-05T09:00:00Z")
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO payments(customer_id, rental_id, kind, amount_cents, created_at) "
            "VALUES (?, NULL, 'payment', 3333, '2026-02-07T09:00:00Z')",
            (gamma,),
        )
    return store


def test_exact_months_trend_and_ranking(world: Store) -> None:
    before = audit_count(world)
    report = customer_payment_trend_report(world, START, END)
    assert audit_count(world) == before  # read-only
    assert month_field(report["months"], "month") == ["2026-01", "2026-02", "2026-03", "2026-04"]
    assert all(month_field(report["months"], "complete"))
    assert [e["customer_code"] for e in report["customers"]] == [
        "BETA",
        "ALPHA",
        "GAMMA",
        "EMPTY",
    ]
    customers = by_code(report["customers"], "customer_code")

    alpha = customers["ALPHA"]
    assert alpha["rank"] == 2
    assert alpha["blocked"] is False
    assert alpha["credit_limit_cents"] == 200_000
    assert month_field(alpha["months"], "net_cash_cents") == [10000, 15000, 30000, 40000]
    assert month_field(alpha["months"], "payments_cents") == [10000, 20000, 30000, 40000]
    assert month_field(alpha["months"], "refunds_cents") == [0, 5000, 0, 0]
    # Write-off and deposit custody sit beside cash, never inside it.
    assert month_field(alpha["months"], "writeoff_cents") == [0, 0, 7000, 0]
    assert month_field(alpha["months"], "deposit_cents") == [50000, 0, 0, 0]
    assert month_field(alpha["months"], "deposit_refund_cents") == [0, 0, 0, 50000]
    assert month_field(alpha["months"], "settlement_count") == [1, 2, 1, 1]
    assert month_field(alpha["months"], "rental_count") == [1, 1, 1, 1]
    assert month_field(alpha["months"], "asset_count") == [1, 1, 1, 1]
    assert month_field(alpha["months"], "cumulative_net_cash_cents") == [10000, 25000, 55000, 95000]
    assert month_field(alpha["months"], "change_percent") == [None, 50.0, 100.0, 33.33]
    assert month_field(alpha["months"], "trailing_3m_average_net_cash_cents") == [
        None,
        None,
        18333.33,
        28333.33,
    ]
    assert alpha["months"][1]["refund_rate_percent"] == 25.0
    assert alpha["months"][0]["share_of_scope_net_cash_percent"] == 16.67
    assert alpha["payments_cents"] == 100000
    assert alpha["net_cash_cents"] == 95000
    assert alpha["settlement_count"] == 5
    assert alpha["rental_count"] == 1
    assert alpha["methods"] == {"": 75000, "card": 20000}
    assert alpha["direction"] == "growing"
    assert alpha["slope_cents_per_month"] == 10500.0
    assert alpha["intercept_cents"] == 8000.0
    assert alpha["mean_monthly_net_cash_cents"] == 23750.0
    assert alpha["momentum_cents"] == 45000
    assert alpha["momentum_percent"] == 180.0
    assert alpha["peak_month"] == "2026-04"
    assert alpha["trough_month"] == "2026-01"
    assert alpha["share_of_scope_net_cash_percent"] == 43.96
    assert alpha["refund_rate_percent"] == 5.0
    assert alpha["net_cash_per_rental_cents"] == 95000.0
    assert alpha["net_cash_per_settlement_cents"] == 19000.0
    assert alpha["reasons"] == ["writeoffs_present"]

    beta = customers["BETA"]
    assert beta["rank"] == 1
    assert beta["net_cash_cents"] == 100000
    assert beta["methods"] == {"": 100000}
    assert beta["direction"] == "declining"
    assert beta["slope_cents_per_month"] == -10000.0
    assert beta["momentum_percent"] == -57.14
    assert beta["share_of_scope_net_cash_percent"] == 46.27
    assert beta["reasons"] == ["declining_cash"]

    gamma = customers["GAMMA"]
    assert gamma["rank"] == 3
    assert gamma["blocked"] is True
    assert month_field(gamma["months"], "net_cash_cents") == [10001, 11110, 0, 0]
    assert month_field(gamma["months"], "rental_count") == [1, 1, 0, 0]
    assert month_field(gamma["months"], "asset_count") == [0, 0, 0, 0]
    assert gamma["net_cash_cents"] == 21111
    assert gamma["settlement_count"] == 3
    assert gamma["rental_count"] == 1
    assert gamma["methods"] == {"": 21111}
    assert gamma["direction"] == "declining"
    assert gamma["slope_cents_per_month"] == -4111.3
    assert gamma["intercept_cents"] == 11444.7
    assert gamma["momentum_cents"] == -21111
    assert gamma["momentum_percent"] == -100.0
    assert gamma["peak_month"] == "2026-02"
    assert gamma["trough_month"] == "2026-03"
    assert gamma["share_of_scope_net_cash_percent"] == 9.77
    assert gamma["reasons"] == ["declining_cash", "blocked_customer"]

    empty = customers["EMPTY"]
    assert empty["net_cash_cents"] == 0
    assert empty["direction"] == "insufficient_data"
    assert empty["peak_month"] is None
    assert empty["net_cash_per_rental_cents"] is None
    assert empty["methods"] == {}
    assert empty["reasons"] == ["no_cash_collected"]


def test_fleet_months_and_reconciliation(world: Store) -> None:
    report = customer_payment_trend_report(world, START, END)
    fleet = report["fleet_months"]
    assert month_field(fleet, "net_cash_cents") == [60001, 56110, 50000, 50000]
    assert month_field(fleet, "rental_count") == [3, 3, 2, 2]
    assert month_field(fleet, "active_customer_count") == [3, 3, 2, 2]
    assert fleet[-1]["cumulative_net_cash_cents"] == 216111
    totals = report["totals"]
    assert totals["customer_count"] == 4
    assert totals["active_customer_count"] == 3
    assert totals["month_count"] == 4
    assert totals["payments_cents"] == 221111
    assert totals["refunds_cents"] == 5000
    assert totals["net_cash_cents"] == 216111
    assert totals["writeoff_cents"] == 7000
    assert totals["deposit_cents"] == 50000
    assert totals["deposit_refund_cents"] == 50000
    assert totals["settlement_count"] == 12
    assert totals["out_of_scope_net_cash_cents"] == 0
    assert totals["window_payments_cents"] == 221111
    assert totals["window_net_cash_cents"] == 216111
    assert totals["window_settlement_count"] == 12
    assert totals["window_rental_count"] == 3
    for key in (
        "payments_cents",
        "refunds_cents",
        "net_cash_cents",
        "writeoff_cents",
        "deposit_cents",
        "deposit_refund_cents",
    ):
        assert totals[key] + totals[f"out_of_scope_{key}"] == totals[f"window_{key}"]
    assert totals["direction_counts"] == {
        "growing": 1,
        "stable": 0,
        "declining": 2,
        "insufficient_data": 1,
    }


def test_filters_limit_single_and_rows(world: Store) -> None:
    north = customer_payment_trend_report(world, START, END, depot_code="NORTH")
    # Only ALPHA's first line is homed NORTH; BETA is SOUTH and GAMMA's
    # line-less / unallocated cash is out of scope beside it.
    assert north["totals"]["net_cash_cents"] == 95000
    assert north["totals"]["out_of_scope_net_cash_cents"] == 121111
    assert (
        north["totals"]["net_cash_cents"] + north["totals"]["out_of_scope_net_cash_cents"]
        == north["totals"]["window_net_cash_cents"]
        == 216111
    )
    assert by_code(north["customers"], "customer_code")["BETA"]["net_cash_cents"] == 0
    tool = customer_payment_trend_report(world, START, END, category_code="TOOL")
    assert tool["totals"]["net_cash_cents"] == 100000
    assert tool["totals"]["out_of_scope_net_cash_cents"] == 116111

    only = customer_payment_trend_report(world, START, END, customer_code="ALPHA")
    assert [e["customer_code"] for e in only["customers"]] == ["ALPHA"]
    assert only["customers"][0]["rank"] == 2  # fleet rank kept
    assert only["totals"]["net_cash_cents"] == 216111  # totals cover all

    limited = customer_payment_trend_report(world, START, END, limit=2)
    assert [e["customer_code"] for e in limited["customers"]] == ["BETA", "ALPHA"]
    assert limited["truncated"] is True
    assert limited["customer_count"] == 2
    assert limited["totals"]["net_cash_cents"] == 216111

    single = customer_payment_trend(world, "GAMMA", START, END)
    assert single["customer"]["customer_code"] == "GAMMA"
    assert single["customer"]["rank"] == 3
    assert single["totals"]["net_cash_cents"] == 216111
    with raises_code(NotFoundError, "customer_not_found"):
        customer_payment_trend(world, "NOPE", START, END)

    rows = customer_payment_trend_rows(customer_payment_trend_report(world, START, END))
    assert len(rows) == 16
    assert rows[0]["customer_code"] == "BETA"
    assert rows[0]["month"] == "2026-01"
    assert rows[0]["net_cash_cents"] == 40000
    assert sum(r["net_cash_cents"] for r in rows) == 216111
    with raises_code(ValidationError, "bad_report"):
        customer_payment_trend_rows({"customers": [{"customer_code": "X"}]})
    with raises_code(ValidationError, "bad_report"):
        customer_payment_trend_rows({})


def test_partial_months_offset_and_empty(world: Store, tmp_path: Path) -> None:
    partial = customer_payment_trend_report(world, "2026-01-15T00:00:00Z", "2026-02-15T00:00:00Z")
    assert month_field(partial["months"], "month") == ["2026-01", "2026-02"]
    assert month_field(partial["months"], "complete") == [False, False]
    # January settlements on the 5th fall before the window; February's count.
    assert partial["totals"]["window_payments_cents"] == 61110
    assert partial["totals"]["window_net_cash_cents"] == 56110
    offset = customer_payment_trend_report(
        world, "2026-01-01T02:00:00+02:00", "2026-05-01T02:00:00+02:00"
    )
    assert offset["totals"]["window_net_cash_cents"] == 216111
    fresh = Store.open(tmp_path / "empty.db")
    try:
        empty = customer_payment_trend_report(fresh, START, END)
    finally:
        fresh.close()
    assert empty["customers"] == []
    assert empty["totals"]["net_cash_cents"] == 0
    assert month_field(empty["fleet_months"], "net_cash_cents") == [0, 0, 0, 0]


def test_validation(world: Store) -> None:
    assert_trend_validation(
        customer_payment_trend_report, world, "2026-01-01T00:00:00Z", "2026-05-01T00:00:00Z"
    )
    with raises_code(NotFoundError, "customer_not_found"):
        customer_payment_trend_report(world, START, END, customer_code="NOPE")
    with raises_code(NotFoundError, "depot_not_found"):
        customer_payment_trend_report(world, START, END, depot_code="EAST")
    with raises_code(NotFoundError, "category_not_found"):
        customer_payment_trend_report(world, START, END, category_code="HEAVY")
