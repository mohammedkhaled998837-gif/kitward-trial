"""Depot discount trend: exact depth months, split, reconciliation."""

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
    insert_customer,
    insert_depot,
    month_field,
    raises_code,
    seed_discount_registry,
    seed_discount_trend_bookings,
)
from kitward.depot_discount_trend import (
    depot_discount_trend,
    depot_discount_trend_report,
    depot_discount_trend_rows,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
END = datetime(2026, 5, 1, tzinfo=timezone.utc)


@pytest.fixture()
def world(store: Store) -> Store:
    north, south, power, tool = seed_discount_registry(store)
    east = insert_depot(store, "EAST", active=0)
    insert_depot(store, "EMPTY")
    customer = insert_customer(store, "CUST-1")
    gen1 = insert_asset(store, "GEN-1", north, power)
    gen2 = insert_asset(store, "GEN-2", north, power)
    old = insert_asset(store, "OLD-1", north, power, status="retired")
    saw = insert_asset(store, "SAW-1", south, tool)
    east_asset = insert_asset(store, "OLD-2", east, tool, status="retired")

    # NORTH grows, SOUTH declines; inactive EAST premium/no-list; line-less
    # unattributed, never guessed onto a depot (see conftest seeding).
    seed_discount_trend_bookings(
        store, customer, gen1, [(old, 5000), (gen2, 5000)], saw, east_asset
    )
    return store


def test_exact_months_trend_and_ranking(world: Store) -> None:
    before = audit_count(world)
    report = depot_discount_trend_report(world, START, END)
    assert audit_count(world) == before  # read-only
    assert month_field(report["depots"], "depot_code") == ["NORTH", "SOUTH", "EMPTY", "EAST"]
    depots = by_code(report["depots"], "depot_code")

    north = depots["NORTH"]
    assert north["active"] is True
    assert_fields(north, rank=1, registered_asset_count=3, booked_asset_count=3)
    assert_month_fields(north["months"], discount_cents=[19999, 20000, 30000, 40000])
    assert_month_fields(north["months"], list_cents=[120000, 100000, 100000, 100000])
    assert_fields(north, list_cents=420000, quoted_cents=310001, discount_cents=109999)
    assert_fields(north, gross_discount_cents=109999, gross_uplift_cents=0, discount_percent=26.19)
    assert_fields(north, share_of_scope_discount_percent=52.76, direction="growing")
    assert_fields(north, slope_cents_per_month=7000.3, momentum_cents=30001)
    assert_fields(north["band_counts"], shallow=1, standard=1, deep=4)
    # reservation_count counts line incidences, not distinct bookings.
    assert_fields(north, reservation_count=6, distinct_reservation_count=5)
    assert_reasons(north, "discount_growing", "deep_discounts_present")

    south = depots["SOUTH"]
    assert_month_fields(south["months"], discount_cents=[40000, 30000, 20000, 10000])
    assert_fields(south, rank=2, discount_cents=100000, direction="declining")
    assert_fields(south, slope_cents_per_month=-10000.0, discount_percent=25.0)

    empty = depots["EMPTY"]
    assert_fields(empty, rank=3, discount_cents=0, direction="insufficient_data")
    assert_reasons(empty, "no_bookings", "empty_depot")

    east = depots["EAST"]
    assert east["active"] is False
    assert_month_fields(east["months"], discount_cents=[-1000, -500, 0, 0])
    # No-list quoted is not uplift.
    assert_fields(east, rank=4, discount_cents=-1500, gross_discount_cents=0)
    assert_fields(east, gross_uplift_cents=1000, premium_count=1, no_list_count=1)
    assert_reasons(east, "premium_present", "no_list_present", "inactive_depot_bookings")

    assert_month_fields(report["fleet_months"], discount_cents=[58999, 49500, 50000, 50000])
    totals = report["totals"]
    assert_fields(totals, discount_cents=208499, unattributed_discount_cents=-7777)
    assert_fields(totals, unattributed_quoted_cents=7777, out_of_scope_discount_cents=0)
    assert_fields(totals, window_discount_cents=200722, window_distinct_reservation_count=12)
    assert_fields(totals, top_depot="NORTH")
    # Scope + unattributed + out-of-scope reconciles per money column.
    assert_payment_totals_reconcile(
        totals,
        "",
        "unattributed_",
        "out_of_scope_",
        keys=("list_cents", "quoted_cents", "discount_cents", "gross_discount_cents"),
    )


def test_category_filter_and_out_of_scope(world: Store) -> None:
    report = depot_discount_trend_report(world, START, END, category_code="POWER")
    # NORTH in scope, SOUTH + EAST out of scope, window unchanged.
    totals = report["totals"]
    assert_fields(totals, discount_cents=109999, out_of_scope_discount_cents=98500)
    assert totals["window_discount_cents"] == 200722
    depots = by_code(report["depots"], "depot_code")
    assert depots["SOUTH"]["discount_cents"] == 0  # still listed, zero-filled
    assert depots["NORTH"]["discount_cents"] == 109999


def test_depot_filter_limit_single_and_rows(world: Store) -> None:
    report = depot_discount_trend_report(world, START, END, depot_code="SOUTH")
    assert month_field(report["depots"], "depot_code") == ["SOUTH"]
    assert report["depots"][0]["rank"] == 2  # fleet rank kept
    assert report["totals"]["discount_cents"] == 208499  # fleet totals kept

    limited = depot_discount_trend_report(world, START, END, limit=2)
    assert month_field(limited["depots"], "depot_code") == ["NORTH", "SOUTH"]
    assert limited["truncated"] is True
    assert limited["totals"]["discount_cents"] == 208499

    single = depot_discount_trend(world, "NORTH", START, END)
    assert_fields(single["depot"], discount_cents=109999, rank=1)
    with raises_code(NotFoundError, "depot_not_found"):
        depot_discount_trend(world, "NOWHERE", START, END)

    assert_kit_trend_rows(
        depot_discount_trend_rows,
        depot_discount_trend_report(world, START, END),
        "discount_cents",
        208499,
        "NORTH",
        key="depot_code",
        collection="depots",
    )


def test_partial_months_offset_and_empty(world: Store, tmp_path: Path) -> None:
    partial = depot_discount_trend_report(world, "2026-01-15T00:00:00Z", "2026-03-15T00:00:00Z")
    assert_month_fields(partial["fleet_months"], complete=[False, True, False])
    offset = depot_discount_trend_report(world, "2026-01-01T02:00:00+02:00", END)
    assert offset["totals"]["discount_cents"] == 208499
    empty = empty_trend_report(tmp_path, depot_discount_trend_report, START, END)
    assert empty["depots"] == []
    assert empty["totals"]["discount_cents"] == 0
    assert empty["totals"]["top_depot"] is None


def test_validation(world: Store) -> None:
    assert_discount_trend_validation(depot_discount_trend_report, world, END)
    with raises_code(NotFoundError, "category_not_found"):
        depot_discount_trend_report(world, START, END, category_code="NOPE")
    with raises_code(ValidationError, "blank"):
        depot_discount_trend_report(world, START, END, depot_code="  ")
