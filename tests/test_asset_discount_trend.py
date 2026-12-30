"""Asset discount trend: exact depths, allocation, reconciliation."""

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
    assert_payment_totals_reconcile,
    audit_count,
    book_discount,
    book_monthly_discounts,
    book_reservation,
    by_code,
    empty_trend_report,
    insert_asset,
    insert_category,
    insert_customer,
    insert_depot,
    month_field,
    raises_code,
    seed_discount_registry,
)
from kitward.asset_discount_trend import (
    asset_discount_trend,
    asset_discount_trend_report,
    asset_discount_trend_rows,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
END = datetime(2026, 5, 1, tzinfo=timezone.utc)


@pytest.fixture()
def world(store: Store) -> Store:
    north, south, power, tool = seed_discount_registry(store)
    customer = insert_customer(store, "CUST-1")
    gen1 = insert_asset(store, "GEN-1", north, power)
    gen2 = insert_asset(store, "GEN-2", north, power)
    saw = insert_asset(store, "SAW-1", south, tool)
    old = insert_asset(store, "OLD-1", north, power, status="retired")
    idle = insert_asset(store, "IDLE-1", south, tool)
    insert_asset(store, "EMPTY-1", south, tool)

    # GEN-1: two days at 10000 list 20000; discount 2000 -> 8000.
    book_monthly_discounts(store, customer, [(gen1, 10000)], (18000, 16000, 14000))
    book_discount(store, customer, [(gen1, 10000)], 4, 12000, status="draft")
    # SAW-1: discount declines 8000 -> 2000.
    book_monthly_discounts(store, customer, [(saw, 10000)], (12000, 14000, 16000, 18000))
    # Shared January day: list 10000 each, quote 18001; GEN-2 takes
    # the odd cent (earlier asset code), so its discount is 999.
    book_discount(store, customer, [(old, 10000), (gen2, 10000)], 1, 18001, days=1)
    # IDLE-1: a February premium, quoted above list.
    book_discount(store, customer, [(idle, 10000)], 2, 11000, days=1)
    # Line-less March booking: unattributed, never guessed.
    book_discount(store, customer, [], 3, 7777)
    # Created at the window end: excluded.
    book_reservation(
        store,
        customer,
        [(gen1, 10000)],
        created="2026-05-01T00:00:00Z",
        starts="2026-05-05T09:00:00Z",
        ends="2026-05-07T09:00:00Z",
        quoted_cents=1,
    )
    return store


def test_exact_months_trend_and_ranking(world: Store) -> None:
    before = audit_count(world)
    report = asset_discount_trend_report(world, START, END)
    assert audit_count(world) == before  # read-only
    assert month_field(report["assets"], "asset_code") == [
        "GEN-1",
        "SAW-1",
        "OLD-1",
        "GEN-2",
        "EMPTY-1",
        "IDLE-1",
    ]
    assets = by_code(report["assets"], "asset_code")

    gen = assets["GEN-1"]
    assert gen["rank"] == 1
    assert_month_fields(
        gen["months"],
        list_cents=[20000] * 4,
        quoted_cents=[18000, 16000, 14000, 12000],
        discount_cents=[2000, 4000, 6000, 8000],
        discount_percent=[10.0, 20.0, 30.0, 40.0],
        cumulative_discount_cents=[2000, 6000, 12000, 20000],
    )
    assert_fields(gen["months"][3], trailing_3m_average_discount_cents=6000.0)
    assert_fields(gen["months"][0], shallow_count=1)
    assert_fields(gen["months"][1], standard_count=1)
    assert_fields(gen, deep_count=2, discount_cents=20000, gross_discount_cents=20000)
    assert_fields(gen, gross_uplift_cents=0, discount_percent=25.0)
    assert_fields(gen, share_of_scope_discount_percent=48.78, converted_count=3)
    assert_fields(gen, average_discount_per_reservation_cents=5000.0)
    assert_fields(gen, discount_per_line_day_cents=2500.0)
    # April draft never converted, so conversion stays at three of four.
    assert_fields(gen, conversion_percent=75.0, direction="growing")
    assert_fields(gen, slope_cents_per_month=2000.0, mean_monthly_discount_cents=5000.0)
    assert_fields(gen, momentum_cents=8000, momentum_percent=133.33)
    assert_fields(gen, peak_month="2026-04", peak_discount_cents=8000)
    assert_fields(gen, trough_month="2026-01")
    assert gen["reasons"] == ["discount_growing", "deep_discounts_present"]

    saw = assets["SAW-1"]
    assert saw["rank"] == 2  # tied discount and list; code breaks it
    assert month_field(saw["months"], "discount_cents") == [8000, 6000, 4000, 2000]
    assert_fields(saw, direction="declining", slope_cents_per_month=-2000.0)
    assert saw["conversion_percent"] == 100.0

    assert_fields(assets["GEN-2"], discount_cents=999, quoted_cents=9001)
    assert assets["OLD-1"]["discount_cents"] == 1000
    assert assets["OLD-1"]["reasons"] == [
        "single_active_month",
        "discounts_after_retirement",
    ]
    idle = assets["IDLE-1"]
    assert_fields(idle, discount_cents=-1000, gross_discount_cents=0)
    assert_fields(idle, gross_uplift_cents=1000, premium_count=1)
    assert idle["reasons"] == ["single_active_month", "premium_present"]
    empty = assets["EMPTY-1"]
    assert_fields(empty, reservation_count=0, direction="insufficient_data")
    assert empty["discount_percent"] is None
    assert empty["reasons"] == ["no_reservations"]


def test_fleet_totals_and_reconciliation(world: Store) -> None:
    report = asset_discount_trend_report(world, START, END)
    assert_month_fields(
        report["fleet_months"],
        list_cents=[60000, 50000, 40000, 40000],
        quoted_cents=[48001, 41000, 30000, 30000],
        discount_cents=[11999, 9000, 10000, 10000],
        reservation_count=[4, 3, 2, 2],
        distinct_reservation_count=[3, 3, 2, 2],
        line_days=[6, 5, 4, 4],
        unattributed_quoted_cents=[0, 0, 7777, 0],
        unattributed_discount_cents=[0, 0, -7777, 0],
        unattributed_no_list_count=[0, 0, 1, 0],
    )

    totals = report["totals"]
    assert_fields(totals, list_cents=190000, quoted_cents=149001, discount_cents=40999)
    assert_fields(totals, gross_discount_cents=41999, gross_uplift_cents=1000)
    assert_fields(totals, reservation_count=11, discounted_count=10, premium_count=1)
    assert_fields(totals, converted_count=10, line_days=19, window_list_cents=190000)
    assert_fields(totals, window_quoted_cents=156778, window_discount_cents=33222)
    assert_fields(totals, window_gross_discount_cents=41999, window_gross_uplift_cents=1000)
    assert_fields(totals, window_line_days=19, window_reservation_count=11)
    assert_fields(totals, window_converted_count=10)
    assert_payment_totals_reconcile(
        totals,
        "",
        "unattributed_",
        "out_of_scope_",
        keys=("list_cents", "quoted_cents", "discount_cents", "line_days"),
    )
    assert_fields(
        totals, direction_counts={"growing": 1, "stable": 0, "declining": 1, "insufficient_data": 4}
    )


def test_filters_limit_single_and_rows(world: Store) -> None:
    north = asset_discount_trend_report(world, START, END, depot_code="NORTH")
    assert month_field(north["assets"], "asset_code") == ["GEN-1", "OLD-1", "GEN-2"]
    assert_fields(north["totals"], list_cents=100000, quoted_cents=78001)
    assert_fields(north["totals"], discount_cents=21999, out_of_scope_list_cents=90000)
    assert_fields(north["totals"], out_of_scope_quoted_cents=71000)
    assert_fields(north["totals"], out_of_scope_discount_cents=19000)
    assert north["totals"]["window_discount_cents"] == 33222

    tool = asset_discount_trend_report(world, START, END, category_code="TOOL")
    assert month_field(tool["assets"], "asset_code") == ["SAW-1", "EMPTY-1", "IDLE-1"]
    assert tool["totals"]["discount_cents"] == 19000

    limited = asset_discount_trend_report(world, START, END, limit=2)
    assert month_field(limited["assets"], "asset_code") == ["GEN-1", "SAW-1"]
    assert limited["truncated"] is True
    assert limited["totals"]["discount_cents"] == 40999

    single = asset_discount_trend(world, "GEN-1", START, END)
    assert single["asset"]["rank"] == 1
    assert single["asset"]["discount_cents"] == 20000
    assert single["totals"]["window_discount_cents"] == 33222
    with raises_code(NotFoundError, "asset_not_found"):
        asset_discount_trend(world, "NOPE-1", START, END)
    with raises_code(ValidationError, "blank"):
        asset_discount_trend(world, "  ", START, END)

    report = asset_discount_trend_report(world, START, END)
    assert_kit_trend_rows(
        asset_discount_trend_rows,
        report,
        "discount_cents",
        40999,
        "GEN-1",
        key="asset_code",
        count=24,
        collection="assets",
    )


def test_proportional_allocation_and_zero_list(store: Store) -> None:
    depot = insert_depot(store, "NORTH")
    category = insert_category(store, "POWER")
    customer = insert_customer(store, "CUST-1")
    big = insert_asset(store, "BIG-1", depot, category, daily_rate_cents=30000)
    small = insert_asset(store, "SMALL-1", depot, category, daily_rate_cents=10000)
    free = insert_asset(store, "FREE-1", depot, category, daily_rate_cents=0)
    # List 30000 + 10000, quote 36001: exact shares 27000.75 and
    # 9000.25, so BIG-1 takes the leftover cent. Both depths ~10%.
    book_discount(store, customer, [(big, 30000), (small, 10000)], 1, 36001, days=1)
    # A zero-rate line beside a listed one takes no quote at all.
    book_discount(store, customer, [(free, 0), (small, 10000)], 2, 9000, days=1)

    report = asset_discount_trend_report(store, START, END)
    assets = by_code(report["assets"], "asset_code")
    assert_fields(assets["BIG-1"], quoted_cents=27001, discount_cents=2999)
    assert_fields(assets["SMALL-1"]["months"][0], quoted_cents=9000, discount_cents=1000)
    assert assets["SMALL-1"]["months"][1]["quoted_cents"] == 9000
    assert_fields(assets["FREE-1"], quoted_cents=0, discount_cents=0, no_list_count=1)
    assert assets["FREE-1"]["reasons"] == ["single_active_month", "no_list_present"]
    assert report["totals"]["window_discount_cents"] == 3999 + 1000


def test_partial_offset_empty_and_validation(world: Store, tmp_path: Path) -> None:
    partial = assert_kit_trend_partial_offset(
        asset_discount_trend_report, world, END, "discount_cents", 40999
    )
    gen = by_code(partial["assets"], "asset_code")["GEN-1"]
    assert month_field(gen["months"], "discount_cents") == [0, 4000]

    empty = empty_trend_report(tmp_path, asset_discount_trend_report, START, END)
    assert empty["assets"] == []
    assert_fields(empty["totals"], discount_cents=0, window_reservation_count=0)

    assert_discount_trend_validation(asset_discount_trend_report, world, END)
    with raises_code(NotFoundError, "depot_not_found"):
        asset_discount_trend_report(world, START, END, depot_code="NOPE")
    with raises_code(NotFoundError, "category_not_found"):
        asset_discount_trend_report(world, START, END, category_code="NOPE")
