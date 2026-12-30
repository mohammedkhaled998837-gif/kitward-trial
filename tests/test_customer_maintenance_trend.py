"""Customer maintenance trend over calendar months, exact."""

from __future__ import annotations

from datetime import timezone
from typing import Any

import pytest

from conftest import TREND_JUL_END_TEXT as END
from conftest import TREND_START_TEXT as START
from conftest import (
    OffsetlessTz,
    assert_count_values,
    assert_empty_trend,
    assert_fields,
    assert_partial_offset_totals,
    assert_rows_sum,
    assert_trend_filter_limit_refusals,
    assert_trend_rows_refuse_foreign,
    entry_codes,
    hire_span,
    maintenance_span,
    raises_code,
    read_only,
    seed_trend_registry,
    trend_bad_windows,
    trend_world,
)
from kitward.customer_maintenance_trend import (
    customer_maintenance_trend,
    customer_maintenance_trend_report,
    customer_maintenance_trend_rows,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

UTC = timezone.utc
ALPHA_DONE = (0, 0, 1, 1, 2, 2)
BETA_DONE = (2, 2, 1, 1, 0, 0)


def seed_world(store: Store) -> None:
    ids = seed_trend_registry(
        store,
        ("NORTH", "SOUTH"),
        ("POWER", "TOOL"),
        ("ALPHA", "BETA", ("GAMMA", 1), "EMPTY"),
        (("GEN-1", "NORTH", "POWER"), ("SAW-1", "SOUTH", "TOOL"), ("IDLE-1", "NORTH", "POWER")),
    )
    _north, _power, _tool, alpha, beta, gen, saw, idle = (
        ids["NORTH"],
        ids["POWER"],
        ids["TOOL"],
        ids["ALPHA"],
        ids["BETA"],
        ids["GEN-1"],
        ids["SAW-1"],
        ids["IDLE-1"],
    )
    rental_id = 0
    for month in range(1, 7):
        for customer, asset, done_count in (
            (alpha, gen, ALPHA_DONE[month - 1]),
            (beta, saw, BETA_DONE[month - 1]),
        ):
            rental_id += 1
            hire_span(
                store,
                rental_id,
                customer,
                [asset],
                f"2026-{month:02d}-03T00:00:00Z",
                f"2026-{month:02d}-05T00:00:00Z",
                50000,
            )
            for index in range(2):
                done = index < done_count
                maintenance_span(
                    store,
                    asset,
                    f"2026-{month:02d}-10T00:00:00Z",
                    f"2026-{month:02d}-12T00:00:00Z",
                    "done" if done else "cancelled",
                    10000 if done else 3000,
                )
    # Still open past its booked end at 1 July, following ALPHA's June return.
    maintenance_span(store, gen, "2026-06-20T00:00:00Z", "2026-06-22T00:00:00Z", "scheduled", 4000)
    # Never hired: no customer to attribute to, shown beside the totals.
    maintenance_span(store, idle, "2026-01-10T00:00:00Z", "2026-01-12T00:00:00Z", "done", 7000)
    store.connection.commit()


world = trend_world(seed_world)


def by_code(report: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {entry["customer_code"]: entry for entry in report["customers"]}


def test_worsening_and_improving_customers_exact(world: Store) -> None:
    with read_only(world):
        report = customer_maintenance_trend_report(world, START, END)
    assert report["attribution_days"] == 90
    entries = by_code(report)
    alpha, beta = entries["ALPHA"], entries["BETA"]

    assert [m["done_cost_cents"] for m in alpha["months"]] == [0, 0, 10000, 10000, 20000, 20000]
    assert [m["returns"] for m in alpha["months"]] == [1] * 6
    assert alpha["orders"] == 13 and alpha["done"] == 6 and alpha["cancelled"] == 6
    assert alpha["scheduled"] == 1 and alpha["open_orders"] == 1 and alpha["resolved"] == 12
    assert alpha["completion_rate_percent"] == 50.0
    assert alpha["done_cost_cents"] == 60000 and alpha["average_done_cost_cents"] == 10000.0
    assert alpha["open_cost_cents"] == 4000 and alpha["cancelled_cost_cents"] == 18000
    assert alpha["share_of_done_cost_percent"] == 50.0 and alpha["rank"] == 1
    assert alpha["returns"] == 6 and alpha["attributed_rentals"] == 6
    assert alpha["orders_per_100_returns"] == 216.67
    assert alpha["done_cost_per_return_cents"] == 10000.0
    assert alpha["downtime_seconds"] == 7 * 2 * 86400
    assert alpha["open_overdue"] == 1 and alpha["open_overdue_max_seconds"] == 9 * 86400
    assert alpha["slope_cents_per_month"] == 4571.43
    assert alpha["intercept_cents"] == -1428.57
    assert alpha["slope_percent_of_mean"] == 45.71
    assert alpha["direction"] == "strong_worsening"
    assert alpha["half_change_cents"] == 13333.33 and alpha["half_change_percent"] == 400.0
    assert alpha["peak_month"] == "2026-05" and alpha["trough_month"] == "2026-01"
    assert_fields(
        alpha, reasons=["cost_worsening", "high_cancellation", "single_asset", "open_overdue"]
    )

    assert [m["done_cost_cents"] for m in beta["months"]] == [20000, 20000, 10000, 10000, 0, 0]
    assert beta["orders"] == 12 and beta["done_cost_cents"] == 60000 and beta["rank"] == 2
    assert beta["slope_cents_per_month"] == -4571.43
    assert beta["direction"] == "strong_improvement"
    assert beta["half_change_percent"] == -80.0
    assert beta["reasons"] == ["cost_improving", "high_cancellation", "single_asset"]

    gamma, empty = entries["GAMMA"], entries["EMPTY"]
    assert gamma["blocked"] is True and gamma["direction"] == "no_orders"
    assert gamma["reasons"] == ["blocked_customer", "no_orders"] and gamma["rank"] == 4
    assert empty["reasons"] == ["no_orders"] and empty["rank"] == 3
    assert empty["completion_rate_percent"] is None
    assert empty["done_cost_per_return_cents"] is None

    totals = report["totals"]
    assert totals["orders"] == 25 and totals["done"] == 12 and totals["cancelled"] == 12
    assert totals["done_cost_cents"] == 120000 and totals["open_cost_cents"] == 4000
    assert totals["cancelled_cost_cents"] == 36000 and totals["returns"] == 12
    assert totals["attributed_rentals"] == 12
    assert totals["unattributed_orders"] == 1 and totals["unattributed_done"] == 1
    assert totals["unattributed_done_cost_cents"] == 7000 and totals["all_orders"] == 26
    assert totals["downtime_seconds"] == 13 * 2 * 86400 and totals["open_overdue"] == 1
    assert totals["customers"] == 4 and totals["customers_with_orders"] == 2
    assert totals["fleet_direction"] == "stable"
    assert totals["fleet_slope_cents_per_month"] == 0.0
    assert totals["fastest_worsening_customer"] == "ALPHA"
    assert totals["highest_cost_customer"] == "ALPHA"
    assert_count_values(
        totals, "direction_counts", strong_worsening=1, strong_improvement=1, no_orders=2
    )
    assert [m["done_cost_cents"] for m in report["months"]] == [20000] * 6
    assert [m["returns"] for m in report["months"]] == [2] * 6
    assert all(m["complete"] for m in report["months"])


def test_filters_limit_single_and_rows(world: Store) -> None:
    north = customer_maintenance_trend_report(world, START, END, depot_code="NORTH")
    entries = by_code(north)
    assert entries["ALPHA"]["orders"] == 13 and entries["ALPHA"]["returns"] == 6
    assert entries["BETA"]["direction"] == "no_orders" and entries["BETA"]["returns"] == 0
    assert north["totals"]["orders"] == 13 and north["totals"]["done_cost_cents"] == 60000
    assert north["totals"]["unattributed_orders"] == 1
    tool = customer_maintenance_trend_report(world, START, END, category_code="TOOL")
    assert by_code(tool)["BETA"]["orders"] == 12
    assert tool["totals"]["unattributed_orders"] == 0

    only = customer_maintenance_trend_report(world, START, END, customer_code="BETA")
    assert entry_codes(only, "customers", "customer_code") == ["BETA"]
    assert only["customers"][0]["rank"] == 2
    assert only["totals"]["done_cost_cents"] == 120000
    limited = customer_maintenance_trend_report(world, START, END, limit=1)
    assert entry_codes(limited, "customers", "customer_code") == ["ALPHA"]
    assert limited["totals"]["done_cost_cents"] == 120000

    single = customer_maintenance_trend(world, "BETA", START, END)
    assert single["rank"] == 2 and single["fleet_done_cost_cents"] == 120000
    assert single["attribution_days"] == 90
    with raises_code(NotFoundError, "customer_not_found"):
        customer_maintenance_trend(world, "NOPE", START, END)

    rows = customer_maintenance_trend_rows(customer_maintenance_trend_report(world, START, END))
    assert len(rows) == 24
    assert_rows_sum(rows, "orders", 25)
    assert_rows_sum(rows, "done_cost_cents", 120000)
    assert_rows_sum(rows, "returns", 12)
    assert rows[0]["customer_code"] == "ALPHA" and rows[0]["label"] == "2026-01"
    assert_trend_rows_refuse_foreign(
        customer_maintenance_trend_rows, "customers", "customer_code", "X"
    )


def test_attribution_edges(store: Store) -> None:
    ids = seed_trend_registry(
        store,
        ("NORTH",),
        ("POWER",),
        ("EARLY", "LATE", "OTHER"),
        (
            ("EDGE-1", "NORTH", "POWER"),
            ("STALE-1", "NORTH", "POWER"),
            ("AGAIN-1", "NORTH", "POWER"),
        ),
    )
    _north, _power, early, late, other, edge, stale, again = (
        ids["NORTH"],
        ids["POWER"],
        ids["EARLY"],
        ids["LATE"],
        ids["OTHER"],
        ids["EDGE-1"],
        ids["STALE-1"],
        ids["AGAIN-1"],
    )
    # Returned 5 January; an order starting 5 April is exactly ninety
    # days later and attributes, one on 6 April does not.
    hire_span(store, 1, early, [edge], "2026-01-03T00:00:00Z", "2026-01-05T00:00:00Z")
    hire_span(store, 2, late, [stale], "2026-01-03T00:00:00Z", "2026-01-05T00:00:00Z")
    maintenance_span(store, edge, "2026-04-05T00:00:00Z", "2026-04-06T00:00:00Z", "done", 5000)
    maintenance_span(store, stale, "2026-04-06T00:00:00Z", "2026-04-07T00:00:00Z", "done", 6000)
    # EARLY returns AGAIN-1, OTHER takes it out and still holds it when
    # the order starts: the asset went out again, so unattributed.
    hire_span(store, 3, early, [again], "2026-03-03T00:00:00Z", "2026-03-05T00:00:00Z")
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO reservations(id, customer_id, starts_at, ends_at, status, "
            "created_at) VALUES (4, ?, '2026-03-06T00:00:00Z', '2026-03-20T00:00:00Z', "
            "'fulfilled', '2026-01-01T00:00:00Z')",
            (other,),
        )
        conn.execute(
            "INSERT INTO reservation_lines(reservation_id, asset_id, daily_rate_cents, "
            "deposit_cents) VALUES (4, ?, 10000, 0)",
            (again,),
        )
        conn.execute(
            "INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, returned_at, "
            "status, deposit_held_cents, created_at) VALUES (4, 4, "
            "'2026-03-06T00:00:00Z', '2026-03-20T00:00:00Z', NULL, 'out', 0, "
            "'2026-01-01T00:00:00Z')"
        )
    maintenance_span(store, again, "2026-03-10T00:00:00Z", "2026-03-11T00:00:00Z", "done", 7000)
    store.connection.commit()
    report = customer_maintenance_trend_report(store, START, END)
    entries = by_code(report)
    assert entries["EARLY"]["orders"] == 1 and entries["EARLY"]["done_cost_cents"] == 5000
    assert entries["EARLY"]["returns"] == 2
    assert entries["LATE"]["orders"] == 0 and entries["OTHER"]["orders"] == 0
    assert report["totals"]["unattributed_orders"] == 2
    assert report["totals"]["unattributed_done_cost_cents"] == 13000
    assert report["totals"]["all_orders"] == 3


def test_no_done_cost_and_open_overdue_before_window(store: Store) -> None:
    ids = seed_trend_registry(
        store, ("NORTH",), ("POWER",), ("ALPHA",), (("GEN-1", "NORTH", "POWER"),)
    )
    alpha, gen = ids["ALPHA"], ids["GEN-1"]
    hire_span(store, 1, alpha, [gen], "2025-12-10T00:00:00Z", "2025-12-12T00:00:00Z")
    # Open since December, overdue at the window end, outside the cohort.
    maintenance_span(
        store, gen, "2025-12-18T00:00:00Z", "2025-12-20T00:00:00Z", "in_progress", 9000
    )
    hire_span(store, 2, alpha, [gen], "2026-01-03T00:00:00Z", "2026-01-05T00:00:00Z")
    maintenance_span(store, gen, "2026-01-10T00:00:00Z", "2026-01-12T00:00:00Z", "cancelled", 3000)
    hire_span(store, 3, alpha, [gen], "2026-02-03T00:00:00Z", "2026-02-05T00:00:00Z")
    maintenance_span(store, gen, "2026-02-10T00:00:00Z", "2026-02-25T00:00:00Z", "scheduled", 5000)
    store.connection.commit()
    report = customer_maintenance_trend_report(store, START, "2026-03-01T00:00:00Z")
    alpha_entry = by_code(report)["ALPHA"]
    assert alpha_entry["orders"] == 2 and alpha_entry["done"] == 0
    assert alpha_entry["direction"] == "no_done_cost"
    assert alpha_entry["slope_cents_per_month"] == 0.0
    assert alpha_entry["slope_percent_of_mean"] is None
    assert alpha_entry["peak_month"] is None and alpha_entry["average_done_cost_cents"] is None
    assert alpha_entry["max_downtime_seconds"] == 15 * 86400
    assert alpha_entry["open_overdue"] == 2
    assert alpha_entry["open_overdue_max_seconds"] == 71 * 86400
    assert alpha_entry["reasons"] == ["no_done_cost", "severe_downtime", "open_overdue"]
    assert report["totals"]["highest_cost_customer"] is None


def test_partial_months_and_offset_equivalence(world: Store) -> None:
    # February and early-March starts; the January unattributed order is out.
    assert_partial_offset_totals(
        customer_maintenance_trend_report,
        world,
        START,
        END,
        orders=8,
        done=4,
        done_cost_cents=40000,
        unattributed_orders=0,
    )


def test_empty_store(store: Store) -> None:
    assert_empty_trend(
        customer_maintenance_trend_report,
        store,
        START,
        END,
        "customers",
        orders=0,
        completion_rate_percent=None,
        fastest_worsening_customer=None,
        highest_cost_customer=None,
    )


@pytest.mark.parametrize("starts,ends,code", trend_bad_windows(START, END, OffsetlessTz()))
def test_validation(store: Store, starts: Any, ends: Any, code: str) -> None:
    with raises_code(ValidationError, code):
        customer_maintenance_trend_report(store, starts, ends)


def test_validation_filters_and_limit(world: Store) -> None:
    assert_trend_filter_limit_refusals(
        customer_maintenance_trend_report, world, START, END, "customer", "depot", "category"
    )
