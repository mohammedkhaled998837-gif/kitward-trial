"""Customer charge trend: exact charge mix, slope and reconciliation."""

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
    insert_asset,
    insert_category,
    insert_charge,
    insert_customer,
    insert_depot,
    insert_returned_rental,
    month_field,
    raises_code,
    seed_monthly_charges,
)
from kitward.customer_charge_trend import (
    customer_charge_trend,
    customer_charge_trend_report,
    customer_charge_trend_rows,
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

    insert_returned_rental(
        store,
        1,
        alpha,
        [gen],
        checked_out_at="2026-01-02T09:00:00Z",
        due_at="2026-04-09T09:00:00Z",
        deposit_held_cents=50_000,
    )
    seed_monthly_charges(store, 1, "rental", (10000, 20000, 30000, 40000))
    insert_charge(store, 1, "late", 5000, "2026-02-06T09:00:00Z")
    insert_charge(store, 1, "damage", 7000, "2026-03-06T09:00:00Z")
    insert_charge(store, 1, "cleaning", -2000, "2026-03-07T09:00:00Z")
    insert_charge(store, 1, "delivery", 4000, "2026-04-06T09:00:00Z")
    insert_charge(store, 1, "rental", 999999, "2025-12-31T23:59:59Z")  # before
    insert_charge(store, 1, "rental", 888888, "2026-05-01T00:00:00Z")  # end excluded

    insert_returned_rental(
        store,
        2,
        beta,
        [saw],
        checked_out_at="2026-01-02T09:00:00Z",
        due_at="2026-04-09T09:00:00Z",
        deposit_held_cents=0,
    )
    seed_monthly_charges(store, 2, "rental", (40000, 30000, 20000, 10000))
    insert_charge(store, 2, "late", 10000, "2026-01-06T09:00:00Z")

    # Blocked, line-less: charges still count whole for the customer,
    # a credit sits beside gross, and a zero charge moves nothing.
    insert_returned_rental(
        store,
        3,
        gamma,
        [],
        checked_out_at="2026-01-02T09:00:00Z",
        due_at="2026-01-09T09:00:00Z",
        deposit_held_cents=0,
    )
    insert_charge(store, 3, "other", 10001, "2026-01-05T09:00:00Z")
    insert_charge(store, 3, "other", -7777, "2026-02-05T09:00:00Z")
    insert_charge(store, 3, "other", 0, "2026-03-05T09:00:00Z")
    return store


def test_exact_months_mix_trend_and_ranking(world: Store) -> None:
    before = audit_count(world)
    report = customer_charge_trend_report(world, START, END)
    assert audit_count(world) == before  # read-only
    assert month_field(report["months"], "month") == ["2026-01", "2026-02", "2026-03", "2026-04"]
    assert all(m["complete"] for m in report["months"])
    assert [e["customer_code"] for e in report["customers"]] == ["ALPHA", "BETA", "GAMMA", "EMPTY"]
    customers = by_code(report["customers"], "customer_code")

    alpha = customers["ALPHA"]
    assert alpha["rank"] == 1
    assert alpha["blocked"] is False
    assert alpha["credit_limit_cents"] == 200_000
    assert month_field(alpha["months"], "net_cents") == [10000, 25000, 35000, 44000]
    assert month_field(alpha["months"], "gross_cents") == [10000, 25000, 37000, 44000]
    assert month_field(alpha["months"], "credits_cents") == [0, 0, 2000, 0]
    assert month_field(alpha["months"], "core_cents") == [10000, 20000, 30000, 44000]
    assert month_field(alpha["months"], "friction_cents") == [0, 5000, 5000, 0]
    assert month_field(alpha["months"], "rental_cents") == [10000, 20000, 30000, 40000]
    assert month_field(alpha["months"], "charge_count") == [1, 2, 3, 2]
    assert month_field(alpha["months"], "rental_count") == [1, 1, 1, 1]
    assert month_field(alpha["months"], "asset_count") == [1, 1, 1, 1]
    assert month_field(alpha["months"], "cumulative_net_cents") == [10000, 35000, 70000, 114000]
    assert month_field(alpha["months"], "change_percent") == [None, 150.0, 40.0, 25.71]
    assert month_field(alpha["months"], "trailing_3m_average_net_cents") == [
        None,
        None,
        23333.33,
        34666.67,
    ]
    assert alpha["months"][2]["credit_rate_percent"] == 5.41
    assert alpha["months"][1]["friction_share_percent"] == 20.0
    assert alpha["months"][0]["share_of_scope_net_percent"] == 14.29
    assert alpha["gross_cents"] == 116000
    assert alpha["credits_cents"] == 2000
    assert alpha["net_cents"] == 114000
    assert alpha["core_cents"] == 104000
    assert alpha["friction_cents"] == 10000
    assert alpha["other_cents"] == 0
    assert alpha["charge_count"] == 8
    assert alpha["positive_charge_count"] == 7
    assert alpha["credit_charge_count"] == 1
    assert alpha["zero_charge_count"] == 0
    assert alpha["rental_count"] == 1
    assert alpha["asset_count"] == 1
    assert alpha["by_kind"]["rental"] == {
        "net_cents": 100000,
        "count": 4,
        "share_of_net_percent": 87.72,
    }
    assert alpha["by_kind"]["cleaning"]["net_cents"] == -2000
    assert alpha["dominant_kind"] == "rental"
    assert alpha["largest_charge_cents"] == 40000
    assert alpha["largest_credit_cents"] == 2000
    assert alpha["direction"] == "growing"
    assert alpha["slope_cents_per_month"] == 11200.0
    assert alpha["intercept_cents"] == 11700.0
    assert alpha["mean_monthly_net_cents"] == 28500.0
    assert alpha["active_month_count"] == 4
    assert alpha["momentum_cents"] == 44000
    assert alpha["momentum_percent"] == 125.71
    assert alpha["first_half_friction_share_percent"] == 14.29
    assert alpha["second_half_friction_share_percent"] == 6.33
    assert alpha["friction_share_change_points"] == -7.96
    assert alpha["peak_month"] == "2026-04"
    assert alpha["trough_month"] == "2026-01"
    assert alpha["share_of_scope_net_percent"] == 50.39
    assert alpha["credit_rate_percent"] == 1.72
    assert alpha["friction_share_percent"] == 8.77
    assert alpha["core_share_percent"] == 91.23
    assert alpha["average_charge_cents"] == 14250.0
    assert alpha["net_per_rental_cents"] == 114000.0
    assert alpha["charges_per_rental"] == 8.0
    assert alpha["reasons"] == ["damage_charged"]

    beta = customers["BETA"]
    assert beta["rank"] == 2
    assert month_field(beta["months"], "net_cents") == [50000, 30000, 20000, 10000]
    assert beta["net_cents"] == 110000
    assert beta["friction_cents"] == 10000
    assert beta["direction"] == "declining"
    assert beta["slope_cents_per_month"] == -13000.0
    assert beta["intercept_cents"] == 47000.0
    assert beta["momentum_percent"] == -62.5
    assert beta["friction_share_change_points"] == -12.5
    assert beta["share_of_scope_net_percent"] == 48.62
    assert beta["reasons"] == ["declining_charges"]

    gamma = customers["GAMMA"]
    assert gamma["rank"] == 3
    assert gamma["blocked"] is True
    assert month_field(gamma["months"], "net_cents") == [10001, -7777, 0, 0]
    assert month_field(gamma["months"], "charge_count") == [1, 1, 1, 0]
    assert month_field(gamma["months"], "asset_count") == [0, 0, 0, 0]
    assert gamma["net_cents"] == 2224
    assert gamma["gross_cents"] == 10001
    assert gamma["credits_cents"] == 7777
    assert gamma["zero_charge_count"] == 1
    assert gamma["other_cents"] == 2224
    assert gamma["dominant_kind"] == "other"
    assert gamma["direction"] == "declining"
    assert gamma["slope_cents_per_month"] == -2222.6
    assert gamma["intercept_cents"] == 3889.9
    assert gamma["credit_rate_percent"] == 77.76
    assert gamma["reasons"] == ["declining_charges", "credits_heavy", "blocked_customer"]

    empty = customers["EMPTY"]
    assert empty["net_cents"] == 0
    assert empty["direction"] == "insufficient_data"
    assert empty["peak_month"] is None
    assert empty["dominant_kind"] is None
    assert empty["largest_charge_cents"] is None
    assert empty["average_charge_cents"] is None
    assert empty["reasons"] == ["no_charges"]


def test_fleet_months_and_reconciliation(world: Store) -> None:
    report = customer_charge_trend_report(world, START, END)
    fleet = report["fleet_months"]
    assert month_field(fleet, "net_cents") == [70001, 47223, 55000, 54000]
    assert month_field(fleet, "rental_count") == [3, 3, 3, 2]
    assert month_field(fleet, "active_customer_count") == [3, 3, 3, 2]
    assert fleet[-1]["cumulative_net_cents"] == 226224
    totals = report["totals"]
    assert totals["customer_count"] == 4
    assert totals["active_customer_count"] == 3
    assert totals["month_count"] == 4
    assert totals["top_customer"] == "ALPHA"
    assert totals["gross_cents"] == 236001
    assert totals["credits_cents"] == 9777
    assert totals["net_cents"] == 226224
    assert totals["core_cents"] == 204000
    assert totals["friction_cents"] == 20000
    assert totals["other_cents"] == 2224
    assert totals["charge_count"] == 16
    assert totals["rental_cents"] == 200000
    assert totals["rental_charge_count"] == 8
    assert totals["late_cents"] == 15000
    assert totals["out_of_scope_net_cents"] == 0
    assert totals["window_net_cents"] == 226224
    assert totals["window_charge_count"] == 16
    assert totals["window_rental_count"] == 3
    assert_payment_totals_reconcile(
        totals,
        "",
        "out_of_scope_",
        keys=(
            "gross_cents",
            "credits_cents",
            "net_cents",
            "core_cents",
            "friction_cents",
            "other_cents",
            "charge_count",
            "rental_cents",
        ),
    )
    assert totals["direction_counts"] == {
        "growing": 1,
        "stable": 0,
        "declining": 2,
        "insufficient_data": 1,
    }


def test_filters_limit_single_and_rows(world: Store) -> None:
    north = customer_charge_trend_report(world, START, END, depot_code="NORTH")
    # Only ALPHA's first line is homed NORTH; BETA is SOUTH and GAMMA's
    # line-less charges are out of scope beside it.
    assert north["totals"]["net_cents"] == 114000
    assert north["totals"]["out_of_scope_net_cents"] == 112224
    assert north["totals"]["net_cents"] + north["totals"]["out_of_scope_net_cents"] == 226224
    assert by_code(north["customers"], "customer_code")["BETA"]["net_cents"] == 0
    tool = customer_charge_trend_report(world, START, END, category_code="TOOL")
    assert tool["totals"]["net_cents"] == 110000
    assert tool["totals"]["out_of_scope_net_cents"] == 116224

    only = customer_charge_trend_report(world, START, END, customer_code="BETA")
    assert [e["customer_code"] for e in only["customers"]] == ["BETA"]
    assert only["customers"][0]["rank"] == 2  # fleet rank kept
    assert only["totals"]["net_cents"] == 226224  # totals cover all

    limited = customer_charge_trend_report(world, START, END, limit=2)
    assert [e["customer_code"] for e in limited["customers"]] == ["ALPHA", "BETA"]
    assert limited["truncated"] is True
    assert limited["customer_count"] == 2
    assert limited["totals"]["net_cents"] == 226224

    single = customer_charge_trend(world, "GAMMA", START, END)
    assert single["customer"]["customer_code"] == "GAMMA"
    assert single["customer"]["rank"] == 3
    assert single["totals"]["net_cents"] == 226224
    with raises_code(NotFoundError, "customer_not_found"):
        customer_charge_trend(world, "NOPE", START, END)

    rows = customer_charge_trend_rows(customer_charge_trend_report(world, START, END))
    assert len(rows) == 16
    assert rows[0]["customer_code"] == "ALPHA"
    assert rows[0]["month"] == "2026-01"
    assert rows[0]["net_cents"] == 10000
    assert sum(r["net_cents"] for r in rows) == 226224
    assert sum(r["charge_count"] for r in rows) == 16
    with raises_code(ValidationError, "bad_report"):
        customer_charge_trend_rows({"customers": [{"customer_code": "X"}]})
    with raises_code(ValidationError, "bad_report"):
        customer_charge_trend_rows({})


def test_partial_months_offset_and_empty(world: Store, tmp_path: Path) -> None:
    partial = customer_charge_trend_report(world, "2026-01-15T00:00:00Z", "2026-02-15T00:00:00Z")
    assert month_field(partial["months"], "month") == ["2026-01", "2026-02"]
    assert month_field(partial["months"], "complete") == [False, False]
    # January charges on the 5th/6th fall before the window; February's count.
    assert partial["totals"]["window_gross_cents"] == 55000
    assert partial["totals"]["window_net_cents"] == 47223
    offset = customer_charge_trend_report(
        world, "2026-01-01T02:00:00+02:00", "2026-05-01T02:00:00+02:00"
    )
    assert offset["totals"]["window_net_cents"] == 226224
    fresh = Store.open(tmp_path / "empty.db")
    try:
        empty = customer_charge_trend_report(fresh, START, END)
    finally:
        fresh.close()
    assert empty["customers"] == []
    assert empty["totals"]["net_cents"] == 0
    assert empty["totals"]["top_customer"] is None
    assert month_field(empty["fleet_months"], "net_cents") == [0, 0, 0, 0]


def test_validation(world: Store) -> None:
    assert_trend_validation(
        customer_charge_trend_report, world, "2026-01-01T00:00:00Z", "2026-05-01T00:00:00Z"
    )

    for bad in (BrokenTz(), WideTz()):
        with raises_code(ValidationError, "bad_time"):
            customer_charge_trend_report(world, datetime(2026, 1, 1, tzinfo=bad), END)
    with raises_code(NotFoundError, "customer_not_found"):
        customer_charge_trend_report(world, START, END, customer_code="NOPE")
    with raises_code(NotFoundError, "depot_not_found"):
        customer_charge_trend_report(world, START, END, depot_code="EAST")
    with raises_code(NotFoundError, "category_not_found"):
        customer_charge_trend_report(world, START, END, category_code="HEAVY")
