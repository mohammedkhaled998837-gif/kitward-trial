"""Customer discount trend: exact list/discount months, bands, reconciliation."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from conftest import (
    assert_discount_trend_validation,
    assert_fields,
    assert_kit_trend_partial_offset,
    assert_kit_trend_rows,
    assert_month_fields,
    audit_count,
    book_discount,
    book_monthly_discounts,
    by_code,
    empty_trend_report,
    insert_asset,
    insert_customer,
    month_field,
    raises_code,
    seed_discount_registry,
)
from kitward.customer_discount_trend import (
    customer_discount_trend,
    customer_discount_trend_report,
    customer_discount_trend_rows,
)
from kitward.errors import NotFoundError
from kitward.store import Store

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
END = datetime(2026, 5, 1, tzinfo=timezone.utc)


@pytest.fixture()
def world(store: Store) -> Store:
    north, south, power, tool = seed_discount_registry(store)
    alpha = insert_customer(store, "ALPHA", credit_limit_cents=50000)
    beta = insert_customer(store, "BETA")
    gamma = insert_customer(store, "GAMMA", blocked=1)
    insert_customer(store, "EMPTY")
    gen = insert_asset(store, "GEN-1", north, power)
    saw = insert_asset(store, "SAW-1", south, tool)

    # Two-day bookings at a 10,000-cent rate: list is 20,000 cents.
    days = {"created_day": 3, "start_day": 10}
    # ALPHA: gross discount grows 1k -> 4k on a 20k list each month.
    book_monthly_discounts(store, alpha, [(gen, 10000)], (19000, 18000, 17000, 16000), **days)
    # BETA: gross discount declines 4k -> 1k; only January ever confirms.
    book_monthly_discounts(
        store,
        beta,
        [(saw, 10000)],
        (16000, 17000, 18000, 19000),
        statuses=("confirmed", "draft", "cancelled", "expired"),
        **days,
    )
    # Blocked GAMMA: a line-less quote (no list) and a premium booking
    # quoted above list; neither is a gross discount or netted away.
    book_discount(store, gamma, [], 2, 7777, status="draft", **days)
    book_discount(store, gamma, [(gen, 10000)], 3, 21000, **days)
    # Created after the window: excluded.
    book_discount(store, alpha, [(gen, 10000)], 5, 1, **days)
    return store


def test_exact_months_trend_and_ranking(world: Store) -> None:
    before = audit_count(world)
    report = customer_discount_trend_report(world, START, END)
    assert audit_count(world) == before  # read-only
    assert month_field(report["customers"], "customer_code") == [
        "ALPHA",
        "BETA",
        "EMPTY",
        "GAMMA",
    ]
    customers = by_code(report["customers"], "customer_code")

    alpha = customers["ALPHA"]
    assert alpha["blocked"] is False
    # Gross and net tie BETA; code breaks it.
    assert_fields(alpha, rank=1, credit_limit_cents=50000)
    months = alpha["months"]
    assert_month_fields(months, list_cents=[20000] * 4, quoted_cents=[19000, 18000, 17000, 16000])
    assert_month_fields(months, gross_discount_cents=[1000, 2000, 3000, 4000])
    assert_month_fields(months, net_discount_cents=[1000, 2000, 3000, 4000])
    assert_month_fields(months, gross_uplift_cents=[0] * 4, reservation_count=[1] * 4)
    assert_month_fields(months, line_days=[2] * 4, change_percent=[None, 100.0, 50.0, 33.33])
    assert_month_fields(months, cumulative_gross_discount_cents=[1000, 3000, 6000, 10000])
    assert_month_fields(months, gross_discount_percent=[5.0, 10.0, 15.0, 20.0])
    assert_month_fields(months, conversion_percent=[100.0] * 4)
    assert alpha["months"][0]["share_of_scope_gross_discount_percent"] == 20.0
    assert alpha["months"][1]["share_of_scope_gross_discount_percent"] == 40.0
    assert alpha["months"][2]["trailing_3m_average_gross_discount_cents"] == 2000.0
    assert_fields(alpha, list_cents=80000, quoted_cents=70000, gross_discount_cents=10000)
    assert_fields(alpha, discounted_count=4, ever_confirmed_count=4, direction="growing")
    assert_fields(alpha, slope_cents_per_month=1000.0, momentum_cents=4000)
    assert_fields(alpha, momentum_percent=133.33, peak_month="2026-04")
    assert_fields(alpha, peak_gross_discount_cents=4000, share_of_scope_gross_discount_percent=50.0)
    assert_fields(
        alpha, net_discount_percent=12.5, average_gross_discount_per_discounted_cents=2500.0
    )
    assert alpha["reasons"] == ["discount_growing"]
    bands = by_code(alpha["by_band"], "band")
    assert_fields(bands["shallow"], reservation_count=2, gross_discount_cents=3000)
    assert_fields(bands["standard"], reservation_count=2, gross_discount_cents=7000)
    assert bands["deep"]["reservation_count"] == 0

    beta = customers["BETA"]
    assert_month_fields(beta["months"], gross_discount_cents=[4000, 3000, 2000, 1000])
    assert_fields(beta, rank=2, gross_discount_cents=10000, ever_confirmed_count=1)
    assert_fields(beta, cancelled_count=2, conversion_percent=25.0, direction="declining")
    assert_fields(beta, slope_cents_per_month=-1000.0, reasons=["discount_declining"])

    gamma = customers["GAMMA"]
    assert gamma["blocked"] is True
    assert gamma["average_gross_discount_per_discounted_cents"] is None
    assert_fields(gamma, list_cents=20000, quoted_cents=28777, net_discount_cents=-8777)
    assert_fields(gamma, gross_discount_cents=0, gross_uplift_cents=1000)
    assert_fields(gamma, no_list_quoted_cents=7777, premium_count=1, no_list_count=1)
    assert_fields(
        gamma,
        direction="stable",
        reasons=["premium_present", "no_list_present", "never_discounted", "blocked_customer"],
    )
    empty = customers["EMPTY"]
    assert empty["peak_month"] is None
    assert empty["net_discount_percent"] is None
    assert_fields(empty, gross_discount_cents=0, reasons=["no_reservations"])


def test_fleet_months_and_reconciliation(world: Store) -> None:
    report = customer_discount_trend_report(world, START, END)
    fleet = report["fleet_months"]
    assert_month_fields(fleet, gross_discount_cents=[5000] * 4)
    assert_month_fields(fleet, list_cents=[40000, 40000, 60000, 40000])
    assert_month_fields(fleet, quoted_cents=[35000, 42777, 56000, 35000])
    assert_month_fields(fleet, net_discount_cents=[5000, -2777, 4000, 5000])
    assert_month_fields(fleet, reservation_count=[2, 3, 3, 2], active_customer_count=[2, 3, 3, 2])
    assert_month_fields(fleet, conversion_percent=[100.0, 33.33, 66.67, 50.0])
    totals = report["totals"]
    assert_fields(totals, customer_count=4, active_customer_count=3, list_cents=180000)
    assert_fields(totals, quoted_cents=168777, net_discount_cents=11223)
    assert_fields(totals, gross_discount_cents=20000, gross_uplift_cents=1000)
    assert_fields(totals, no_list_quoted_cents=7777, reservation_count=10)
    # Gross less uplift less no-list quoted is exactly net.
    assert (
        totals["gross_discount_cents"]
        - totals["gross_uplift_cents"]
        - totals["no_list_quoted_cents"]
        == totals["net_discount_cents"]
    )
    assert_fields(totals, window_reservation_count=10, discounted_count=8, premium_count=1)
    assert_fields(totals, no_list_count=1, ever_confirmed_count=6, cancelled_count=2)
    assert_fields(totals, line_count=9, line_days=18, out_of_scope_gross_discount_cents=0)
    assert totals["window_gross_discount_cents"] == 20000
    assert_fields(
        totals, direction_counts={"growing": 1, "stable": 1, "declining": 1, "insufficient_data": 1}
    )
    bands = by_code(totals["by_band"], "band")
    assert_fields(bands["premium"], net_discount_cents=-1000, gross_uplift_cents=1000)
    assert bands["none"]["reservation_count"] == 0
    assert_fields(bands["shallow"], reservation_count=4, gross_discount_cents=6000)
    assert_fields(bands["standard"], reservation_count=4, gross_discount_cents=14000)
    assert bands["no_list"]["quoted_cents"] == 7777


def test_filters_limit_single_and_rows(world: Store) -> None:
    north = customer_discount_trend_report(world, START, END, depot_code="NORTH")
    totals = north["totals"]
    # BETA's southern bookings carry the other half; GAMMA's line-less
    # quote is out of scope, its northern premium booking in scope.
    assert_fields(totals, gross_discount_cents=10000, out_of_scope_gross_discount_cents=10000)
    assert totals["gross_discount_cents"] + totals["out_of_scope_gross_discount_cents"] == 20000
    assert_fields(totals, list_cents=100000, out_of_scope_list_cents=80000)
    assert_fields(totals, reservation_count=5, out_of_scope_reservation_count=5)
    tool = customer_discount_trend_report(world, START, END, category_code="TOOL")
    assert tool["totals"]["gross_discount_cents"] == 10000

    only = customer_discount_trend_report(world, START, END, customer_code="BETA")
    assert month_field(only["customers"], "customer_code") == ["BETA"]
    assert only["customers"][0]["rank"] == 2  # fleet rank kept
    assert only["totals"]["gross_discount_cents"] == 20000

    limited = customer_discount_trend_report(world, START, END, limit=2)
    assert month_field(limited["customers"], "customer_code") == ["ALPHA", "BETA"]
    assert limited["truncated"] is True
    assert limited["totals"]["gross_discount_cents"] == 20000  # totals cover all

    single = customer_discount_trend(world, "BETA", START, END)
    assert single["customer"]["customer_code"] == "BETA"
    assert single["customer"]["rank"] == 2
    with raises_code(NotFoundError, "customer_not_found"):
        customer_discount_trend(world, "NOPE", START, END)

    report = customer_discount_trend_report(world, START, END)
    rows = customer_discount_trend_rows(report)
    assert rows[0]["month"] == "2026-01"
    assert rows[0]["gross_discount_cents"] == 1000
    assert sum(r["list_cents"] for r in rows) == 180000
    assert_kit_trend_rows(
        customer_discount_trend_rows,
        report,
        "gross_discount_cents",
        20000,
        "ALPHA",
        key="customer_code",
        collection="customers",
    )


def test_partial_months_offset_and_empty(tmp_path: Path, world: Store) -> None:
    partial = assert_kit_trend_partial_offset(
        customer_discount_trend_report, world, END, "window_gross_discount_cents", 20000
    )
    # January bookings on the 3rd fall before the window; February's count.
    assert_fields(partial["totals"], window_gross_discount_cents=5000, window_reservation_count=3)

    empty = empty_trend_report(tmp_path, customer_discount_trend_report, START, END)
    assert empty["customers"] == []
    assert empty["totals"]["gross_discount_cents"] == 0
    assert month_field(empty["fleet_months"], "gross_discount_cents") == [0, 0, 0, 0]


def test_validation(world: Store) -> None:
    assert_discount_trend_validation(customer_discount_trend_report, world, END)
    with raises_code(NotFoundError, "customer_not_found"):
        customer_discount_trend_report(world, START, END, customer_code="NOPE")
    with raises_code(NotFoundError, "depot_not_found"):
        customer_discount_trend_report(world, START, END, depot_code="EAST")
    with raises_code(NotFoundError, "category_not_found"):
        customer_discount_trend_report(world, START, END, category_code="HEAVY")
