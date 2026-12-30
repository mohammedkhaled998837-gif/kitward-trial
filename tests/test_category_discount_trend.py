"""Category discount trend: exact depth months, split, reconciliation."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from conftest import (
    assert_discount_trend_validation,
    assert_fields,
    assert_kit_trend_rows,
    assert_month_fields,
    assert_payment_totals_reconcile,
    assert_reasons,
    audit_count,
    by_code,
    empty_trend_report,
    insert_asset,
    insert_category,
    insert_customer,
    month_field,
    raises_code,
    seed_discount_registry,
    seed_discount_trend_bookings,
)
from kitward.category_discount_trend import (
    category_discount_trend,
    category_discount_trend_report,
    category_discount_trend_rows,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
END = datetime(2026, 5, 1, tzinfo=timezone.utc)


@pytest.fixture()
def world(store: Store) -> Store:
    north, south, power, tool = seed_discount_registry(store)
    insert_category(store, "EMPTYCAT")
    customer = insert_customer(store, "CUST-1")
    gen1 = insert_asset(store, "GEN-1", north, power)
    gen2 = insert_asset(store, "GEN-2", north, power)
    old = insert_asset(store, "OLD-1", north, power, status="retired")
    saw = insert_asset(store, "SAW-1", south, tool)
    old2 = insert_asset(store, "OLD-2", south, tool, status="retired")

    # POWER grows, TOOL declines; retired TOOL premium/no-list; line-less
    # unattributed, never guessed onto a category (see conftest seeding).
    seed_discount_trend_bookings(store, customer, gen1, [(old, 5000), (gen2, 5000)], saw, old2)
    return store


def test_exact_months_trend_and_ranking(world: Store) -> None:
    before = audit_count(world)
    report = category_discount_trend_report(world, START, END)
    assert audit_count(world) == before  # read-only
    assert month_field(report["categories"], "category_code") == ["POWER", "TOOL", "EMPTYCAT"]
    categories = by_code(report["categories"], "category_code")

    power = categories["POWER"]
    assert_fields(power, rank=1, registered_asset_count=3, booked_asset_count=3)
    assert_fields(power, registered_depot_count=1)
    assert_month_fields(power["months"], discount_cents=[19999, 20000, 30000, 40000])
    assert_month_fields(power["months"], list_cents=[120000, 100000, 100000, 100000])
    assert_fields(power, list_cents=420000, quoted_cents=310001, discount_cents=109999)
    assert_fields(power, gross_discount_cents=109999, gross_uplift_cents=0, discount_percent=26.19)
    assert_fields(power, share_of_scope_discount_percent=52.76, direction="growing")
    assert_fields(power, slope_cents_per_month=7000.3, momentum_cents=30001)
    assert_fields(power["band_counts"], shallow=1, standard=1, deep=4)
    # reservation_count counts line incidences, not distinct bookings.
    assert_fields(power, reservation_count=6, distinct_reservation_count=5)
    assert_reasons(
        power, "discount_growing", "deep_discounts_present", "discounts_after_retirement"
    )

    tool = categories["TOOL"]
    assert_fields(tool, rank=2, registered_asset_count=2, booked_asset_count=2)
    assert_month_fields(tool["months"], discount_cents=[39000, 29500, 20000, 10000])
    # No-list quoted is not uplift.
    assert_fields(tool, list_cents=410000, quoted_cents=311500, discount_cents=98500)
    assert_fields(
        tool, gross_discount_cents=100000, gross_uplift_cents=1000, discount_percent=24.02
    )
    assert_fields(tool, share_of_scope_discount_percent=47.24, direction="declining")
    assert_fields(tool, slope_cents_per_month=-9650.0, momentum_cents=-38500)
    assert_fields(tool, premium_count=1, no_list_count=1, reservation_count=6)
    assert_fields(tool, distinct_reservation_count=6)
    assert_reasons(tool, "discount_declining", "premium_present", "no_list_present")

    empty = categories["EMPTYCAT"]
    assert_fields(empty, rank=3, discount_cents=0, direction="insufficient_data")
    assert_reasons(empty, "no_bookings", "empty_category")

    assert_month_fields(report["fleet_months"], discount_cents=[58999, 49500, 50000, 50000])
    totals = report["totals"]
    assert_fields(totals, discount_cents=208499, unattributed_discount_cents=-7777)
    assert_fields(totals, unattributed_quoted_cents=7777, out_of_scope_discount_cents=0)
    assert_fields(totals, window_discount_cents=200722, window_distinct_reservation_count=12)
    assert_fields(totals, top_category="POWER")
    # Scope + unattributed + out-of-scope reconciles per money column.
    assert_payment_totals_reconcile(
        totals,
        "",
        "unattributed_",
        "out_of_scope_",
        keys=("list_cents", "quoted_cents", "discount_cents", "gross_discount_cents"),
    )


def test_depot_filter_and_out_of_scope(world: Store) -> None:
    report = category_discount_trend_report(world, START, END, depot_code="NORTH")
    # POWER in scope, TOOL at SOUTH out of scope, window unchanged.
    totals = report["totals"]
    assert_fields(totals, discount_cents=109999, out_of_scope_discount_cents=98500)
    assert_fields(totals, window_discount_cents=200722)
    categories = by_code(report["categories"], "category_code")
    # TOOL still listed, zero-filled.
    assert_fields(categories["TOOL"], discount_cents=0)
    assert_fields(categories["POWER"], discount_cents=109999)


def test_category_filter_limit_single_and_rows(world: Store) -> None:
    report = category_discount_trend_report(world, START, END, category_code="TOOL")
    assert month_field(report["categories"], "category_code") == ["TOOL"]
    assert_fields(report["categories"][0], rank=2)  # fleet rank kept
    assert_fields(report["totals"], discount_cents=208499)  # fleet totals kept

    limited = category_discount_trend_report(world, START, END, limit=2)
    assert month_field(limited["categories"], "category_code") == ["POWER", "TOOL"]
    assert limited["truncated"] is True
    assert_fields(limited["totals"], discount_cents=208499)

    single = category_discount_trend(world, "POWER", START, END)
    assert_fields(single["category"], discount_cents=109999, rank=1)
    with raises_code(NotFoundError, "category_not_found"):
        category_discount_trend(world, "NOWHERE", START, END)

    assert_kit_trend_rows(
        category_discount_trend_rows,
        category_discount_trend_report(world, START, END),
        "discount_cents",
        208499,
        "POWER",
        key="category_code",
        count=12,
    )


def test_partial_months_offset_and_empty(world: Store, tmp_path: Path) -> None:
    partial = category_discount_trend_report(world, "2026-01-15T00:00:00Z", "2026-03-15T00:00:00Z")
    assert_month_fields(partial["fleet_months"], complete=[False, True, False])
    offset = category_discount_trend_report(
        world, "2026-01-01T02:00:00+02:00", "2026-05-01T02:00:00+02:00"
    )
    assert_fields(offset["totals"], discount_cents=208499)
    empty = empty_trend_report(tmp_path, category_discount_trend_report, START, END)
    assert empty["categories"] == []
    assert_fields(empty["totals"], discount_cents=0)
    assert empty["totals"]["top_category"] is None


def test_validation(world: Store) -> None:
    assert_discount_trend_validation(category_discount_trend_report, world, END)
    with raises_code(NotFoundError, "depot_not_found"):
        category_discount_trend_report(world, START, END, depot_code="NOPE")
    with raises_code(ValidationError, "blank"):
        category_discount_trend_report(world, START, END, category_code="  ")
