"""Customer demand trend over calendar months, exact."""

from __future__ import annotations

from datetime import timezone
from typing import Any

import pytest

from conftest import TREND_JUL_END_TEXT as END
from conftest import TREND_START_TEXT as START
from conftest import (
    assert_empty_trend,
    assert_entry_month_sums,
    assert_fields,
    assert_month_fields,
    assert_rows_sum,
    assert_trend_limit_bounds,
    assert_trend_rows_refuse_foreign,
    assert_trend_validation_and_offset,
    assert_unknown_trend_filters,
    audit_count,
    direction_counts,
    insert_reservation,
    raises_code,
    seed_demand_reservations,
    seed_trend_registry,
    trend_world,
)
from kitward.customer_demand_trend import (
    customer_demand_trend,
    customer_demand_trend_report,
    customer_demand_trend_rows,
)
from kitward.errors import NotFoundError
from kitward.store import Store

UTC = timezone.utc
DAY = 86400
MONTH_DAYS = (31, 28, 31, 30, 31, 30)


def seed_world(store: Store) -> None:
    """Jan-Jun 2026: ALPHA 2..12 demand days, blocked BETA 12..2, EMPTY none."""
    ids = seed_trend_registry(
        store,
        ("NORTH", "SOUTH"),
        ("POWER", "LIFT"),
        ("ALPHA", ("BETA", 1), "EMPTY"),
        (("GEN-1", "NORTH", "POWER"), ("SAW-1", "SOUTH", "LIFT")),
    )
    _north, _lift, alpha, beta, gen, saw = (
        ids["NORTH"],
        ids["LIFT"],
        ids["ALPHA"],
        ids["BETA"],
        ids["GEN-1"],
        ids["SAW-1"],
    )
    seed_demand_reservations(store, alpha, gen, beta, saw)


world = trend_world(seed_world)


def by_code(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {str(row["customer_code"]): row for row in rows}


def test_trend_exact(world: Store) -> None:
    before = audit_count(world)
    report = customer_demand_trend_report(world, START, END)
    assert audit_count(world) == before  # read-only proof
    assert report["customer_code"] is None
    assert report["depot_code"] is None
    assert report["category_code"] is None
    assert report["totals"] == {
        "demand_seconds": 84 * DAY,
        "demand_asset_days": 84.0,
        "months_touched": 6,
        "complete_months": 6,
        "customers": 3,
        "customers_with_demand": 2,
        "blocked_customers_with_demand": 1,
        "fleet_direction": "stable",
        "fleet_slope_rate_per_month": -0.0016,
        "fleet_slope_percent_of_mean": -0.34,
        "direction_counts": direction_counts(
            strong_growth=1,
            growing=0,
            stable=0,
            declining=0,
            strong_decline=1,
            insufficient_data=0,
            no_demand=1,
        ),
        "fastest_growing_customer": "ALPHA",
        "steepest_declining_customer": "BETA",
        "top_customer": "ALPHA",
        "top_customer_share_percent": 50.0,
        "demand_concentration_hhi": 5000.0,
    }
    months = report["months"]
    assert_month_fields(
        months, label=["2026-01", "2026-02", "2026-03", "2026-04", "2026-05", "2026-06"]
    )
    assert [month["exposure_seconds"] for month in months] == [d * DAY for d in MONTH_DAYS]
    assert all(month["complete"] for month in months)
    assert [month["demand_seconds"] for month in months] == [14 * DAY] * 6
    assert [month["reservations"] for month in months] == [2] * 6
    assert [month["active_customers"] for month in months] == [2] * 6
    assert months[0]["name"] == "January"
    assert months[0]["rate"] == 0.4516  # 14/31
    assert months[1]["rate"] == 0.5  # 14/28

    entries = by_code(report["customers"])
    # Equal totals rank by code, so ALPHA precedes BETA.
    assert [entry["customer_code"] for entry in report["customers"]] == ["ALPHA", "BETA", "EMPTY"]
    alpha = entries["ALPHA"]
    assert alpha["rank"] == 1
    assert alpha["blocked"] is False
    assert alpha["demand_seconds"] == 42 * DAY
    assert alpha["demand_asset_days"] == 42.0
    assert alpha["share_percent"] == 50.0
    assert alpha["reservations"] == 6
    assert alpha["assets"] == 1
    assert alpha["reservation_lines"] == 6
    assert alpha["demand_days_per_reservation"] == 7.0
    assert alpha["mean_rate"] == 0.232  # 42/181
    assert alpha["slope_rate_per_month"] == 0.0654
    assert alpha["intercept_rate"] == 0.0681
    assert alpha["slope_percent_of_mean"] == 28.19
    assert alpha["direction"] == "strong_growth"
    assert alpha["active_months"] == 6
    assert alpha["longest_active_streak"] == 6
    assert alpha["longest_silent_streak"] == 0
    assert alpha["first_half_rate"] == 0.1333  # 12/90
    assert alpha["second_half_rate"] == 0.3297  # 30/91
    assert alpha["half_rate_change_percent"] == 147.25
    assert alpha["first_half_share_percent"] == 28.57  # 12/42
    assert alpha["second_half_share_percent"] == 71.43  # 30/42
    assert alpha["share_shift_points"] == 42.86
    assert alpha["recent_momentum_percent"] == 147.25
    assert alpha["volatility_rate"] == 0.1119
    assert alpha["coefficient_of_variation_percent"] == 48.29
    assert alpha["peak_month"] == "2026-06"
    assert alpha["peak_rate"] == 0.4  # 12/30
    assert alpha["trough_month"] == "2026-01"
    assert alpha["trough_rate"] == 0.0645  # 2/31
    assert_fields(
        alpha, reasons=["demand_growing", "share_gaining", "recent_surge", "majority_of_demand"]
    )
    assert [month["demand_seconds"] for month in alpha["months"]] == [
        d * DAY for d in (2, 4, 6, 8, 10, 12)
    ]
    assert alpha["months"][0]["share_percent"] == 14.29  # 2/14
    assert alpha["months"][5]["share_percent"] == 85.71  # 12/14
    assert [month["reservations"] for month in alpha["months"]] == [1] * 6
    assert [month["assets"] for month in alpha["months"]] == [1] * 6
    assert [month["reservation_lines"] for month in alpha["months"]] == [1] * 6

    beta = entries["BETA"]
    assert beta["rank"] == 2
    assert beta["blocked"] is True
    assert beta["demand_seconds"] == 42 * DAY
    assert beta["slope_rate_per_month"] == -0.067
    assert beta["intercept_rate"] == 0.4005
    assert beta["slope_percent_of_mean"] == -28.87
    assert beta["direction"] == "strong_decline"
    assert beta["first_half_rate"] == 0.3333  # 30/90
    assert beta["second_half_rate"] == 0.1319  # 12/91
    assert beta["half_rate_change_percent"] == -60.44
    assert beta["share_shift_points"] == -42.86
    assert beta["recent_momentum_percent"] == -60.44
    assert beta["volatility_rate"] == 0.115
    assert beta["coefficient_of_variation_percent"] == 49.36
    assert beta["peak_month"] == "2026-01"
    assert beta["peak_rate"] == 0.3871  # 12/31
    assert beta["trough_month"] == "2026-06"
    assert beta["trough_rate"] == 0.0667  # 2/30
    assert_fields(
        beta,
        reasons=[
            "blocked_customer",
            "demand_declining",
            "share_losing",
            "recent_drop",
            "majority_of_demand",
        ],
    )

    empty = entries["EMPTY"]
    assert empty["rank"] == 3
    assert empty["blocked"] is False
    assert empty["demand_seconds"] == 0
    assert empty["share_percent"] == 0.0
    assert empty["reservations"] == 0
    assert empty["demand_days_per_reservation"] is None
    assert empty["direction"] == "no_demand"
    assert empty["slope_rate_per_month"] == 0.0
    assert empty["slope_percent_of_mean"] is None
    assert empty["half_rate_change_percent"] is None
    assert empty["recent_momentum_percent"] is None
    assert empty["coefficient_of_variation_percent"] is None
    assert empty["peak_month"] is None
    assert empty["reasons"] == ["no_demand"]
    # Customer months reconcile to the fleet month and the total.
    assert_entry_month_sums(entries, "demand_seconds", 14 * DAY)
    assert sum(entry["demand_seconds"] for entry in entries.values()) == 84 * DAY


def test_filters_limit_and_single(world: Store) -> None:
    north = customer_demand_trend_report(world, START, END, depot_code="NORTH")
    assert north["depot_code"] == "NORTH"
    assert north["totals"]["demand_seconds"] == 42 * DAY
    assert north["totals"]["top_customer"] == "ALPHA"
    assert north["totals"]["top_customer_share_percent"] == 100.0
    assert north["totals"]["demand_concentration_hhi"] == 10000.0
    assert north["totals"]["blocked_customers_with_demand"] == 0
    entries = by_code(north["customers"])
    assert entries["ALPHA"]["share_percent"] == 100.0
    assert entries["ALPHA"]["share_shift_points"] == 0.0
    assert entries["BETA"]["direction"] == "no_demand"
    assert entries["BETA"]["demand_seconds"] == 0
    assert entries["BETA"]["reasons"] == ["blocked_customer", "no_demand"]

    lift = customer_demand_trend_report(world, START, END, category_code="LIFT")
    assert lift["category_code"] == "LIFT"
    assert lift["totals"]["demand_seconds"] == 42 * DAY
    assert lift["totals"]["top_customer"] == "BETA"
    assert by_code(lift["customers"])["ALPHA"]["direction"] == "no_demand"

    filtered = customer_demand_trend_report(world, START, END, customer_code="BETA")
    assert [entry["customer_code"] for entry in filtered["customers"]] == ["BETA"]
    assert filtered["customers"][0]["rank"] == 2  # fleet rank kept
    assert filtered["totals"]["demand_seconds"] == 84 * DAY
    assert filtered["totals"]["customers"] == 3

    limited = customer_demand_trend_report(world, START, END, limit=1)
    assert [entry["customer_code"] for entry in limited["customers"]] == ["ALPHA"]
    assert limited["totals"]["demand_seconds"] == 84 * DAY

    single = customer_demand_trend(world, "BETA", START, END)
    assert single["rank"] == 2
    assert single["blocked"] is True
    assert single["direction"] == "strong_decline"
    assert single["fleet_demand_seconds"] == 84 * DAY
    quiet = customer_demand_trend(world, "EMPTY", START, END)
    assert quiet["direction"] == "no_demand"
    with raises_code(NotFoundError, "customer_not_found"):
        customer_demand_trend(world, "NOPE", START, END)
    assert_unknown_trend_filters(
        customer_demand_trend_report, world, START, END, "customer", "depot", "category"
    )

    rows = customer_demand_trend_rows(customer_demand_trend_report(world, START, END))
    assert len(rows) == 18  # three customers by six months
    assert rows[0] == {
        "customer_code": "ALPHA",
        "blocked": False,
        "rank": 1,
        "direction": "strong_growth",
        "label": "2026-01",
        "demand_seconds": 2 * DAY,
        "demand_asset_days": 2.0,
        "rate": 0.0645,
        "share_percent": 14.29,
        "reservations": 1,
        "assets": 1,
        "reservation_lines": 1,
    }
    assert_rows_sum(rows, "demand_seconds", 84 * DAY)
    assert_trend_rows_refuse_foreign(customer_demand_trend_rows, "customers", "customer_code", "X")


def test_partial_months_multi_line_and_insufficient_data(store: Store) -> None:
    ids = seed_trend_registry(
        store,
        ("NORTH",),
        ("POWER",),
        ("CUST-1",),
        (("GEN-1", "NORTH", "POWER"), ("DRILL-1", "NORTH", "POWER")),
    )
    customer, gen, drill = ids["CUST-1"], ids["GEN-1"], ids["DRILL-1"]
    # One two-asset hire crossing the month boundary in a partial window.
    insert_reservation(
        store,
        customer,
        [(gen, 10000), (drill, 4000)],
        starts_at="2026-01-30T00:00:00Z",
        ends_at="2026-02-02T00:00:00Z",
        quoted_cents=84000,
    )
    report = customer_demand_trend_report(store, "2026-01-15T00:00:00Z", "2026-02-15T00:00:00Z")
    assert [month["exposure_seconds"] for month in report["months"]] == [17 * DAY, 14 * DAY]
    assert [month["complete"] for month in report["months"]] == [False, False]
    assert [month["active_customers"] for month in report["months"]] == [1, 1]
    assert report["totals"]["complete_months"] == 0
    assert report["totals"]["demand_seconds"] == 6 * DAY  # two assets, three days
    entry = report["customers"][0]
    assert [month["demand_seconds"] for month in entry["months"]] == [4 * DAY, 2 * DAY]
    assert entry["months"][0]["rate"] == 0.2353  # 4/17
    assert entry["months"][1]["rate"] == 0.1429  # 2/14
    assert [month["reservations"] for month in entry["months"]] == [1, 1]
    assert [month["assets"] for month in entry["months"]] == [2, 2]
    assert [month["reservation_lines"] for month in entry["months"]] == [2, 2]
    # The hire counts once in the window totals, not once per month.
    assert entry["reservations"] == 1
    assert entry["assets"] == 2
    assert entry["reservation_lines"] == 2
    assert entry["demand_days_per_reservation"] == 6.0
    assert entry["direction"] == "insufficient_data"  # under three months
    assert entry["recent_momentum_percent"] is None
    assert entry["first_half_share_percent"] == 100.0
    assert entry["second_half_share_percent"] == 100.0
    assert entry["share_shift_points"] == 0.0
    assert entry["peak_month"] == "2026-01"
    assert entry["trough_month"] == "2026-02"


def test_empty_store(store: Store) -> None:
    report = assert_empty_trend(
        customer_demand_trend_report,
        store,
        START,
        "2026-04-01T00:00:00Z",
        "customers",
        demand_seconds=0,
        months_touched=3,
        fleet_direction="no_demand",
        fastest_growing_customer=None,
        steepest_declining_customer=None,
        top_customer=None,
        top_customer_share_percent=None,
        demand_concentration_hhi=None,
    )
    assert customer_demand_trend_rows(report) == []


def test_validation(world: Store) -> None:
    assert_trend_validation_and_offset(customer_demand_trend_report, world, START, END)


@pytest.mark.parametrize("limit", [1, 2, 3])
def test_limit_bounds(world: Store, limit: int) -> None:
    assert_trend_limit_bounds(
        customer_demand_trend_report,
        world,
        START,
        END,
        "customers",
        limit,
        limit,
        demand_seconds=84 * DAY,
    )
