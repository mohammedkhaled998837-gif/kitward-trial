"""Kit discount trend: exact depths, sharing, reconciliation."""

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
    insert_kit,
    month_field,
    raises_code,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.kit_discount_trend import (
    kit_discount_trend,
    kit_discount_trend_report,
    kit_discount_trend_rows,
)
from kitward.store import Store

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
END = datetime(2026, 5, 1, tzinfo=timezone.utc)


@pytest.fixture()
def world(store: Store) -> Store:
    north = insert_depot(store, "NORTH")
    power = insert_category(store, "POWER")
    tool = insert_category(store, "TOOL")
    customer = insert_customer(store, "CUST-1")
    gen = insert_asset(store, "GEN-1", north, power)
    drill = insert_asset(store, "DRILL-1", north, power)
    saw = insert_asset(store, "SAW-1", north, tool, status="retired")
    lone = insert_asset(store, "LONE-1", north, tool)
    # GEN-1 is shared: it counts in POWER-KIT and in GEN-KIT alike.
    insert_kit(store, "POWER-KIT", [gen, drill])
    insert_kit(store, "GEN-KIT", [gen])
    insert_kit(store, "SAW-KIT", [saw])
    insert_kit(store, "EMPTY-KIT", [])

    # Whole POWER-KIT bookings, list 40000; discount grows.
    book_monthly_discounts(
        store, customer, [(gen, 10000), (drill, 10000)], (36000, 32000, 24000, 16000)
    )
    # GEN-1 alone in January: whole GEN-KIT, partial POWER-KIT.
    book_discount(store, customer, [(gen, 10000)], 1, 18001)
    # SAW-KIT: discount declines 8000 -> 2000 on list 20000.
    book_monthly_discounts(store, customer, [(saw, 10000)], (12000, 14000, 16000, 18000))
    # Unkitted February premium, quoted above list.
    book_discount(store, customer, [(lone, 10000)], 2, 11000, days=1)
    # Line-less March booking: unattributed, never guessed.
    book_discount(store, customer, [], 3, 7777)
    # Created at the window end: excluded.
    book_reservation(
        store,
        customer,
        [(gen, 10000)],
        created="2026-05-01T00:00:00Z",
        starts="2026-05-05T09:00:00Z",
        ends="2026-05-07T09:00:00Z",
        quoted_cents=1,
    )
    return store


def test_exact_months_trend_and_ranking(world: Store) -> None:
    before = audit_count(world)
    report = kit_discount_trend_report(world, START, END)
    assert audit_count(world) == before  # read-only
    assert month_field(report["kits"], "kit_code") == [
        "POWER-KIT",
        "GEN-KIT",
        "SAW-KIT",
        "EMPTY-KIT",
    ]
    kits = by_code(report["kits"], "kit_code")

    power = kits["POWER-KIT"]
    assert_fields(power, rank=1, components=2, component_codes=["DRILL-1", "GEN-1"])
    months = power["months"]
    assert_month_fields(months, list_cents=[60000, 40000, 40000, 40000])
    assert_month_fields(months, quoted_cents=[54001, 32000, 24000, 16000])
    assert_month_fields(months, discount_cents=[5999, 8000, 16000, 24000])
    assert_month_fields(months, reservation_count=[3, 2, 2, 2], line_days=[6, 4, 4, 4])
    assert_month_fields(months, whole_reservation_count=[1] * 4)
    assert_month_fields(months, partial_reservation_count=[1, 0, 0, 0])
    assert power["months"][0]["shallow_count"] == 3
    assert power["months"][1]["standard_count"] == 2
    assert_fields(power, deep_count=2, extreme_count=2, discount_cents=53999)
    assert_fields(power, gross_discount_cents=53999, gross_uplift_cents=0)
    assert_fields(power, discount_percent=30.0, share_of_attributed_discount_percent=52.94)
    assert_fields(power, average_discount_per_reservation_cents=5999.89)
    assert_fields(power, discount_per_line_day_cents=2999.94, distinct_reservation_count=5)
    assert_fields(power, whole_reservation_count=4, partial_reservation_count=1)
    assert_fields(power, conversion_percent=100.0, direction="growing")
    assert_fields(power, slope_cents_per_month=6200.3, momentum_cents=26001)
    assert_fields(power, momentum_percent=185.73, peak_month="2026-04")
    assert_fields(power, peak_discount_cents=24000)
    assert_fields(
        power, reasons=["discount_growing", "deep_discounts_present", "extreme_discounts_present"]
    )

    gen = kits["GEN-KIT"]
    assert_fields(gen, rank=2, discount_cents=27999, discount_percent=28.0)
    assert_month_fields(gen["months"], list_cents=[40000, 20000, 20000, 20000])
    assert_month_fields(gen["months"], discount_cents=[3999, 4000, 8000, 12000])
    assert_fields(gen, whole_reservation_count=5, partial_reservation_count=0)
    assert_fields(gen, direction="growing", slope_cents_per_month=2800.3)

    saw = kits["SAW-KIT"]
    assert_fields(saw, rank=3, discount_cents=20000, discount_percent=25.0)
    assert_month_fields(saw["months"], discount_cents=[8000, 6000, 4000, 2000])
    assert_fields(saw, unrentable_components=1, direction="declining")
    assert_fields(saw, slope_cents_per_month=-2000.0)
    assert_fields(
        saw, reasons=["discount_declining", "deep_discounts_present", "unrentable_component"]
    )

    empty = kits["EMPTY-KIT"]
    assert empty["empty"] is True
    assert empty["discount_percent"] is None
    assert_fields(empty, reservation_count=0, direction="insufficient_data")
    assert_fields(empty, reasons=["no_reservations", "empty"])


def test_fleet_totals_and_reconciliation(world: Store) -> None:
    report = kit_discount_trend_report(world, START, END)
    fleet = report["fleet_months"]
    # Attributed figures count the shared GEN-1 in both kits.
    assert_month_fields(fleet, list_cents=[120000, 80000, 80000, 80000])
    assert_month_fields(fleet, quoted_cents=[102002, 62000, 52000, 42000])
    assert_month_fields(fleet, discount_cents=[17998, 18000, 28000, 38000])
    assert_month_fields(fleet, distinct_reservation_count=[3, 2, 2, 2])
    assert_month_fields(fleet, distinct_discount_cents=[13999, 14000, 20000, 26000])
    assert_month_fields(fleet, unkitted_discount_cents=[0, -1000, 0, 0])
    assert_month_fields(fleet, unkitted_gross_uplift_cents=[0, 1000, 0, 0])
    assert_month_fields(fleet, unattributed_quoted_cents=[0, 0, 7777, 0])
    assert_month_fields(fleet, unattributed_discount_cents=[0, 0, -7777, 0])
    assert_month_fields(fleet, unattributed_no_list_count=[0, 0, 1, 0])

    totals = report["totals"]
    assert_fields(totals, list_cents=360000, quoted_cents=258002, discount_cents=101998)
    assert_fields(totals, distinct_list_cents=260000, distinct_quoted_cents=186001)
    assert_fields(totals, distinct_discount_cents=73999, distinct_line_days=26)
    assert_fields(totals, unkitted_list_cents=10000, unkitted_discount_cents=-1000)
    assert_fields(totals, unattributed_quoted_cents=7777, window_list_cents=270000)
    assert_fields(totals, window_quoted_cents=204778, window_discount_cents=65222)
    assert_fields(totals, window_gross_discount_cents=73999, window_gross_uplift_cents=1000)
    assert_fields(totals, window_line_days=27, window_reservation_count=11)
    assert_fields(totals, window_converted_count=11, window_completed_count=0)
    assert_payment_totals_reconcile(
        totals,
        "distinct_",
        "unkitted_",
        "unattributed_",
        keys=(
            "list_cents",
            "quoted_cents",
            "discount_cents",
            "gross_discount_cents",
            "gross_uplift_cents",
            "line_days",
        ),
    )
    assert_fields(
        totals, direction_counts={"growing": 2, "stable": 0, "declining": 1, "insufficient_data": 1}
    )


def test_filter_limit_single_and_rows(world: Store) -> None:
    filtered = kit_discount_trend_report(world, START, END, kit_code="GEN-KIT")
    assert month_field(filtered["kits"], "kit_code") == ["GEN-KIT"]
    assert filtered["kits"][0]["rank"] == 2  # fleet rank kept
    assert filtered["totals"]["discount_cents"] == 101998
    assert filtered["totals"]["window_discount_cents"] == 65222
    with raises_code(NotFoundError, "kit_not_found"):
        kit_discount_trend_report(world, START, END, kit_code="NOPE-KIT")
    with raises_code(ValidationError, "blank"):
        kit_discount_trend_report(world, START, END, kit_code="  ")

    limited = kit_discount_trend_report(world, START, END, limit=2)
    assert month_field(limited["kits"], "kit_code") == ["POWER-KIT", "GEN-KIT"]
    assert limited["truncated"] is True
    assert limited["totals"]["discount_cents"] == 101998

    single = kit_discount_trend(world, "POWER-KIT", START, END)
    assert single["kit"]["rank"] == 1
    assert single["kit"]["discount_cents"] == 53999
    assert single["totals"]["window_discount_cents"] == 65222
    with raises_code(NotFoundError, "kit_not_found"):
        kit_discount_trend(world, "NOPE-KIT", START, END)

    assert_kit_trend_rows(
        kit_discount_trend_rows,
        kit_discount_trend_report(world, START, END),
        "discount_cents",
        101998,
        "POWER-KIT",
    )


def test_partial_offset_empty_and_validation(world: Store, tmp_path: Path) -> None:
    partial = assert_kit_trend_partial_offset(
        kit_discount_trend_report, world, END, "discount_cents", 101998
    )
    power = by_code(partial["kits"], "kit_code")["POWER-KIT"]
    assert month_field(power["months"], "discount_cents") == [0, 8000]

    empty = empty_trend_report(tmp_path, kit_discount_trend_report, START, END)
    assert empty["kits"] == []
    assert_fields(empty["totals"], discount_cents=0, window_reservation_count=0)

    assert_discount_trend_validation(kit_discount_trend_report, world, END)
