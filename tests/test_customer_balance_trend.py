"""Customer balance trend: exact owed stock, movements, trend."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from conftest import (
    BrokenTz,
    WideTz,
    assert_trend_validation,
    audit_count,
    balance_cents,
    by_code,
    empty_trend_report,
    insert_charge,
    insert_customer,
    insert_payment,
    insert_rental_less_payment,
    insert_returned_rental,
    month_field,
    raises_code,
)
from kitward.customer_balance_trend import (
    customer_balance_trend,
    customer_balance_trend_report,
    customer_balance_trend_rows,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
END = datetime(2026, 5, 1, tzinfo=timezone.utc)


@pytest.fixture()
def world(store: Store) -> Store:
    alpha = insert_customer(store, "ALPHA", credit_limit_cents=50000)
    beta = insert_customer(store, "BETA")
    gamma = insert_customer(store, "GAMMA", blocked=1)
    insert_customer(store, "EMPTY")
    for rental, customer in ((1, alpha), (2, beta), (3, gamma)):
        insert_returned_rental(
            store,
            rental,
            customer,
            [],
            checked_out_at="2025-12-20T09:00:00Z",
            due_at="2026-01-09T09:00:00Z",
            deposit_held_cents=0,
        )
    # ALPHA: 15k opening owed, growing to 55k and over the credit limit.
    insert_charge(store, 1, "rental", 20000, "2025-12-20T09:00:00Z")
    insert_payment(store, alpha, 1, "payment", 5000, "2025-12-21T09:00:00Z")
    insert_charge(store, 1, "rental", 10000, "2026-01-10T09:00:00Z")
    insert_payment(store, alpha, 1, "payment", 4000, "2026-01-15T09:00:00Z")
    insert_charge(store, 1, "late", 20000, "2026-02-10T09:00:00Z")
    insert_payment(store, alpha, 1, "refund", 1000, "2026-02-12T09:00:00Z", "goodwill")
    # Custody never moves the balance.
    insert_payment(store, alpha, 1, "deposit", 9999, "2026-02-13T09:00:00Z")
    insert_payment(store, alpha, 1, "refund", 8888, "2026-02-14T09:00:00Z", "Deposit Refund")
    insert_charge(store, 1, "other", -2000, "2026-03-10T09:00:00Z")
    insert_payment(store, alpha, 1, "writeoff", 5000, "2026-03-15T09:00:00Z")
    insert_charge(store, 1, "damage", 30000, "2026-04-10T09:00:00Z")
    insert_payment(store, alpha, 1, "payment", 10000, "2026-04-15T09:00:00Z")
    # BETA: 40k opening paid down 10k a month to zero.
    insert_charge(store, 2, "rental", 40000, "2025-12-20T09:00:00Z")
    for month in (1, 2, 3, 4):
        insert_payment(store, beta, 2, "payment", 10000, f"2026-{month:02d}-05T09:00:00Z")
    # GAMMA blocked: rental-less overpayment is credit, refunded back to zero.
    insert_rental_less_payment(store, gamma, "payment", 7777, "2026-01-05T09:00:00Z")
    insert_rental_less_payment(store, gamma, "refund", 7777, "2026-02-06T09:00:00Z", "goodwill")
    return store


def test_exact_months_trend_and_ranking(world: Store) -> None:
    before = audit_count(world)
    report = customer_balance_trend_report(world, START, END)
    assert audit_count(world) == before  # read-only
    assert month_field(report["months"], "month") == ["2026-01", "2026-02", "2026-03", "2026-04"]
    assert [e["customer_code"] for e in report["customers"]] == [
        "ALPHA",
        "BETA",
        "EMPTY",
        "GAMMA",
    ]
    customers = by_code(report["customers"], "customer_code")

    alpha = customers["ALPHA"]
    assert alpha["rank"] == 1 and alpha["opening_cents"] == 15000
    assert month_field(alpha["months"], "charged_cents") == [10000, 20000, -2000, 30000]
    assert month_field(alpha["months"], "payments_cents") == [4000, 0, 0, 10000]
    assert month_field(alpha["months"], "writeoffs_cents") == [0, 0, 5000, 0]
    assert month_field(alpha["months"], "refunds_cents") == [0, 1000, 0, 0]
    assert month_field(alpha["months"], "net_movement_cents") == [6000, 21000, -7000, 20000]
    assert month_field(alpha["months"], "opening_cents") == [15000, 21000, 42000, 35000]
    assert month_field(alpha["months"], "closing_cents") == [21000, 42000, 35000, 55000]
    assert month_field(alpha["months"], "settlement_rate_percent") == [16.0, 0.0, 12.5, 15.38]
    assert month_field(alpha["months"], "change_percent") == [None, 100.0, -16.67, 57.14]
    assert alpha["closing_cents"] == balance_cents(world, "ALPHA") == 55000
    assert alpha["direction"] == "growing"
    assert alpha["slope_cents_per_month"] == 9500
    assert alpha["momentum_cents"] == 13500 and alpha["momentum_percent"] == 42.86
    assert alpha["settlement_rate_percent"] == 25.68
    assert alpha["credit_headroom_cents"] == -5000
    assert alpha["share_of_scope_closing_percent"] == 100.0
    assert alpha["months_owed_count"] == 4 and alpha["months_in_credit_count"] == 0
    assert alpha["peak_month"] == "2026-04" and alpha["trough_month"] == "2026-01"
    assert alpha["reasons"] == [
        "balance_growing",
        "over_credit_limit",
        "balance_concentrated",
        "writeoffs_present",
    ]

    beta = customers["BETA"]
    assert beta["opening_cents"] == 40000
    assert month_field(beta["months"], "closing_cents") == [30000, 20000, 10000, 0]
    assert beta["closing_cents"] == balance_cents(world, "BETA") == 0
    assert beta["direction"] == "declining" and beta["slope_cents_per_month"] == -10000
    assert beta["settlement_rate_percent"] == 100.0
    assert beta["credit_headroom_cents"] is None
    assert beta["reasons"] == ["balance_declining"]

    gamma = customers["GAMMA"]
    assert gamma["blocked"] is True
    assert month_field(gamma["months"], "closing_cents") == [-7777, 0, 0, 0]
    assert gamma["closing_cents"] == balance_cents(world, "GAMMA") == 0
    assert gamma["months_in_credit_count"] == 1
    assert gamma["direction"] == "growing" and gamma["slope_cents_per_month"] == 2333.1

    empty = customers["EMPTY"]
    assert empty["direction"] == "insufficient_data" and empty["reasons"] == ["no_activity"]
    assert month_field(empty["months"], "closing_cents") == [0, 0, 0, 0]

    fleet = report["fleet_months"]
    assert month_field(fleet, "closing_cents") == [43223, 62000, 45000, 55000]
    assert month_field(fleet, "active_customer_count") == [3, 3, 2, 2]
    totals = report["totals"]
    assert totals["opening_cents"] == 55000 and totals["closing_cents"] == 55000
    assert totals["charged_cents"] == 58000
    assert totals["payments_cents"] == 61777
    assert totals["writeoffs_cents"] == 5000 and totals["refunds_cents"] == 8777
    assert totals["net_movement_cents"] == 0
    assert totals["window_charged_cents"] == totals["charged_cents"]
    assert totals["excluded_deposit_cents"] == 9999 and totals["excluded_deposit_count"] == 1
    assert totals["excluded_deposit_refund_cents"] == 8888
    assert totals["excluded_deposit_refund_count"] == 1
    assert totals["customers_owed_count"] == 1 and totals["customers_in_credit_count"] == 0
    assert totals["over_credit_limit_count"] == 1
    assert totals["direction_counts"] == {
        "growing": 2,
        "stable": 0,
        "declining": 1,
        "insufficient_data": 1,
    }


def test_filter_limit_single_and_rows(world: Store) -> None:
    filtered = customer_balance_trend_report(world, START, END, customer_code="BETA")
    assert [e["customer_code"] for e in filtered["customers"]] == ["BETA"]
    assert filtered["customers"][0]["rank"] == 2  # fleet rank kept
    assert filtered["totals"]["closing_cents"] == 55000  # totals cover everyone
    limited = customer_balance_trend_report(world, START, END, limit=2)
    assert [e["customer_code"] for e in limited["customers"]] == ["ALPHA", "BETA"]
    assert limited["truncated"] is True and limited["totals"]["customer_count"] == 4
    single = customer_balance_trend(world, "ALPHA", START, END)
    assert single["customer"]["closing_cents"] == 55000
    rows = customer_balance_trend_rows(customer_balance_trend_report(world, START, END))
    assert len(rows) == 16
    assert sum(int(r["net_movement_cents"]) for r in rows) == 0
    with raises_code(ValidationError, "bad_report"):
        customer_balance_trend_rows({"customers": [{"customer_code": "X"}]})
    with raises_code(NotFoundError, "customer_not_found"):
        customer_balance_trend_report(world, START, END, customer_code="NOPE")


def test_partial_months_offset_and_empty(world: Store, tmp_path: Path) -> None:
    partial = customer_balance_trend_report(world, "2026-01-15T00:00:00Z", END)
    assert month_field(partial["months"], "complete") == [False, True, True, True]
    alpha = by_code(partial["customers"], "customer_code")["ALPHA"]
    # January charge falls before the 15th, its payment after: opening carries one.
    assert alpha["opening_cents"] == 25000
    assert month_field(alpha["months"], "closing_cents") == [21000, 42000, 35000, 55000]
    offset = customer_balance_trend_report(
        world, "2026-01-01T05:30:00+05:30", "2026-05-01T05:30:00+05:30"
    )
    assert offset["totals"] == customer_balance_trend_report(world, START, END)["totals"]
    empty = empty_trend_report(tmp_path, customer_balance_trend_report, START, END)
    assert empty["customers"] == [] and empty["totals"]["closing_cents"] == 0
    assert month_field(empty["fleet_months"], "closing_cents") == [0, 0, 0, 0]


def test_validation(world: Store) -> None:
    assert_trend_validation(
        customer_balance_trend_report, world, "2026-01-01T00:00:00Z", "2026-05-01T00:00:00Z"
    )
    for bad in (BrokenTz(), WideTz()):
        with raises_code(ValidationError, "bad_time"):
            customer_balance_trend_report(world, datetime(2026, 1, 1, tzinfo=bad), END)
    with raises_code(ValidationError, "bad_time"):
        customer_balance_trend_report(
            world, datetime(9999, 12, 31, 23, 0, tzinfo=timezone(timedelta(hours=-14))), END
        )
