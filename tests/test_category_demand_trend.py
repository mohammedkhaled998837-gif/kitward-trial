"""Category demand trend over calendar months, exact."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone, tzinfo
from typing import Any

import pytest

from conftest import (
    audit_count,
    insert_asset,
    insert_category,
    insert_customer,
    insert_depot,
    insert_reservation,
    raises_code,
)
from kitward.category_demand_trend import (
    category_demand_trend,
    category_demand_trend_report,
    category_demand_trend_rows,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

UTC = timezone.utc
DAY = 86400
START = "2026-01-01T00:00:00Z"
END = "2026-07-01T00:00:00Z"
MONTH_DAYS = (31, 28, 31, 30, 31, 30)


def seed_world(store: Store) -> None:
    """Jan-Jun 2026: POWER 2..12 demand days, LIFT 12..2, EMPTY none."""
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    lift = insert_category(store, "LIFT")
    insert_category(store, "EMPTY")
    customer = insert_customer(store, "CUST-1")
    gen = insert_asset(store, "GEN-1", north, power)
    saw = insert_asset(store, "SAW-1", south, lift)
    for month, power_days in enumerate((2, 4, 6, 8, 10, 12), start=1):
        lift_days = 14 - power_days
        insert_reservation(
            store,
            customer,
            [(gen, 10000)],
            starts_at=f"2026-{month:02d}-01T00:00:00Z",
            ends_at=f"2026-{month:02d}-{1 + power_days:02d}T00:00:00Z",
            quoted_cents=power_days * 10000,
        )
        insert_reservation(
            store,
            customer,
            [(saw, 2500)],
            starts_at=f"2026-{month:02d}-01T00:00:00Z",
            ends_at=f"2026-{month:02d}-{1 + lift_days:02d}T00:00:00Z",
            quoted_cents=lift_days * 2500,
        )
    # Drafts and cancellations never count as demand.
    insert_reservation(
        store,
        customer,
        [(gen, 10000)],
        starts_at="2026-03-01T00:00:00Z",
        ends_at="2026-03-31T00:00:00Z",
        status="draft",
        quoted_cents=300000,
    )
    insert_reservation(
        store,
        customer,
        [(saw, 2500)],
        starts_at="2026-05-01T00:00:00Z",
        ends_at="2026-05-31T00:00:00Z",
        status="cancelled",
        quoted_cents=75000,
    )


def by_code(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {str(row["category_code"]): row for row in rows}


def test_trend_exact(store: Store) -> None:
    seed_world(store)
    before = audit_count(store)
    report = category_demand_trend_report(store, START, END)
    assert audit_count(store) == before  # read-only proof
    assert report["totals"] == {
        "demand_seconds": 84 * DAY,
        "demand_asset_days": 84.0,
        "months_touched": 6,
        "complete_months": 6,
        "categories": 3,
        "categories_with_demand": 2,
        "fleet_direction": "stable",
        "fleet_slope_rate_per_month": -0.0016,
        "fleet_slope_percent_of_mean": -0.34,
        "direction_counts": {
            "strong_growth": 1,
            "growing": 0,
            "stable": 0,
            "declining": 0,
            "strong_decline": 1,
            "insufficient_data": 0,
            "no_demand": 1,
        },
        "fastest_growing_category": "POWER",
        "steepest_declining_category": "LIFT",
    }
    months = report["months"]
    assert [month["label"] for month in months] == [
        "2026-01",
        "2026-02",
        "2026-03",
        "2026-04",
        "2026-05",
        "2026-06",
    ]
    assert [month["exposure_seconds"] for month in months] == [d * DAY for d in MONTH_DAYS]
    assert all(month["complete"] for month in months)
    assert [month["demand_seconds"] for month in months] == [14 * DAY] * 6
    assert [month["reservations"] for month in months] == [2] * 6
    assert months[0]["name"] == "January"
    assert months[0]["rate"] == 0.4516  # 14/31
    assert months[1]["rate"] == 0.5  # 14/28

    entries = by_code(report["categories"])
    # Equal totals rank by code, so LIFT precedes POWER.
    assert [entry["category_code"] for entry in report["categories"]] == [
        "LIFT",
        "POWER",
        "EMPTY",
    ]
    power = entries["POWER"]
    assert power["rank"] == 2
    assert power["demand_seconds"] == 42 * DAY
    assert power["demand_asset_days"] == 42.0
    assert power["share_percent"] == 50.0
    assert power["reservations"] == 6
    assert power["mean_rate"] == 0.232  # 42/181
    assert power["slope_rate_per_month"] == 0.0654
    assert power["intercept_rate"] == 0.0681
    assert power["slope_percent_of_mean"] == 28.19
    assert power["direction"] == "strong_growth"
    assert power["active_months"] == 6
    assert power["longest_active_streak"] == 6
    assert power["longest_silent_streak"] == 0
    assert power["first_half_rate"] == 0.1333  # 12/90
    assert power["second_half_rate"] == 0.3297  # 30/91
    assert power["half_rate_change_percent"] == 147.25
    assert power["first_half_share_percent"] == 28.57  # 12/42
    assert power["second_half_share_percent"] == 71.43  # 30/42
    assert power["share_shift_points"] == 42.86
    assert power["recent_momentum_percent"] == 147.25
    assert power["volatility_rate"] == 0.1119
    assert power["coefficient_of_variation_percent"] == 48.29
    assert power["peak_month"] == "2026-06"
    assert power["peak_rate"] == 0.4  # 12/30
    assert power["trough_month"] == "2026-01"
    assert power["trough_rate"] == 0.0645  # 2/31
    assert power["reasons"] == ["demand_growing", "share_gaining", "recent_surge"]
    assert [month["demand_seconds"] for month in power["months"]] == [
        d * DAY for d in (2, 4, 6, 8, 10, 12)
    ]
    assert power["months"][0]["share_percent"] == 14.29  # 2/14
    assert power["months"][5]["share_percent"] == 85.71  # 12/14
    assert [month["reservations"] for month in power["months"]] == [1] * 6

    lift = entries["LIFT"]
    assert lift["rank"] == 1
    assert lift["demand_seconds"] == 42 * DAY
    assert lift["slope_rate_per_month"] == -0.067
    assert lift["intercept_rate"] == 0.4005
    assert lift["slope_percent_of_mean"] == -28.87
    assert lift["direction"] == "strong_decline"
    assert lift["first_half_rate"] == 0.3333  # 30/90
    assert lift["second_half_rate"] == 0.1319  # 12/91
    assert lift["half_rate_change_percent"] == -60.44
    assert lift["share_shift_points"] == -42.86
    assert lift["recent_momentum_percent"] == -60.44
    assert lift["volatility_rate"] == 0.115
    assert lift["coefficient_of_variation_percent"] == 49.36
    assert lift["peak_month"] == "2026-01"
    assert lift["peak_rate"] == 0.3871  # 12/31
    assert lift["trough_month"] == "2026-06"
    assert lift["trough_rate"] == 0.0667  # 2/30
    assert lift["reasons"] == ["demand_declining", "share_losing", "recent_drop"]

    empty = entries["EMPTY"]
    assert empty["rank"] == 3
    assert empty["demand_seconds"] == 0
    assert empty["share_percent"] == 0.0
    assert empty["direction"] == "no_demand"
    assert empty["slope_rate_per_month"] == 0.0
    assert empty["slope_percent_of_mean"] is None
    assert empty["half_rate_change_percent"] is None
    assert empty["recent_momentum_percent"] is None
    assert empty["coefficient_of_variation_percent"] is None
    assert empty["peak_month"] is None
    assert empty["reasons"] == ["no_demand"]
    # Category months reconcile to the fleet month and the total.
    for position in range(6):
        assert (
            sum(entry["months"][position]["demand_seconds"] for entry in entries.values())
            == 14 * DAY
        )
    assert sum(entry["demand_seconds"] for entry in entries.values()) == 84 * DAY


def test_depot_filter_limit_and_single(store: Store) -> None:
    seed_world(store)
    north = category_demand_trend_report(store, START, END, depot_code="NORTH")
    assert north["depot_code"] == "NORTH"
    assert north["totals"]["demand_seconds"] == 42 * DAY
    assert north["totals"]["fastest_growing_category"] == "POWER"
    entries = by_code(north["categories"])
    assert entries["POWER"]["share_percent"] == 100.0
    assert entries["POWER"]["share_shift_points"] == 0.0
    assert entries["LIFT"]["direction"] == "no_demand"
    assert entries["LIFT"]["demand_seconds"] == 0

    limited = category_demand_trend_report(store, START, END, limit=1)
    assert [entry["category_code"] for entry in limited["categories"]] == ["LIFT"]
    assert limited["totals"]["demand_seconds"] == 84 * DAY
    assert limited["totals"]["categories"] == 3

    single = category_demand_trend(store, "POWER", START, END)
    assert single["rank"] == 2
    assert single["direction"] == "strong_growth"
    assert single["fleet_demand_seconds"] == 84 * DAY
    quiet = category_demand_trend(store, "EMPTY", START, END)
    assert quiet["direction"] == "no_demand"
    with raises_code(NotFoundError, "category_not_found"):
        category_demand_trend(store, "NOPE", START, END)
    with raises_code(NotFoundError, "depot_not_found"):
        category_demand_trend_report(store, START, END, depot_code="NOPE")

    rows = category_demand_trend_rows(category_demand_trend_report(store, START, END))
    assert len(rows) == 18  # three categories by six months
    assert rows[0] == {
        "category_code": "LIFT",
        "rank": 1,
        "direction": "strong_decline",
        "label": "2026-01",
        "demand_seconds": 12 * DAY,
        "demand_asset_days": 12.0,
        "rate": 0.3871,
        "share_percent": 85.71,
        "reservations": 1,
    }
    assert sum(row["demand_seconds"] for row in rows) == 84 * DAY
    with raises_code(ValidationError, "bad_report"):
        category_demand_trend_rows({})
    with raises_code(ValidationError, "bad_report"):
        category_demand_trend_rows({"categories": [{"category_code": "X"}]})


def test_partial_months_and_insufficient_data(store: Store) -> None:
    depot = insert_depot(store, "NORTH")
    category = insert_category(store, "POWER")
    customer = insert_customer(store, "CUST-1")
    gen = insert_asset(store, "GEN-1", depot, category)
    # One hire crossing the month boundary inside a partial window.
    insert_reservation(
        store,
        customer,
        [(gen, 10000)],
        starts_at="2026-01-30T00:00:00Z",
        ends_at="2026-02-02T00:00:00Z",
        quoted_cents=30000,
    )
    report = category_demand_trend_report(store, "2026-01-15T00:00:00Z", "2026-02-15T00:00:00Z")
    assert [month["exposure_seconds"] for month in report["months"]] == [17 * DAY, 14 * DAY]
    assert [month["complete"] for month in report["months"]] == [False, False]
    assert report["totals"]["complete_months"] == 0
    assert report["totals"]["demand_seconds"] == 3 * DAY
    power = report["categories"][0]
    assert [month["demand_seconds"] for month in power["months"]] == [2 * DAY, DAY]
    assert power["months"][0]["rate"] == 0.1176  # 2/17
    assert power["months"][1]["rate"] == 0.0714  # 1/14
    assert power["direction"] == "insufficient_data"  # under three months
    assert power["recent_momentum_percent"] is None
    assert power["first_half_share_percent"] == 100.0
    assert power["second_half_share_percent"] == 100.0
    assert power["share_shift_points"] == 0.0
    assert power["peak_month"] == "2026-01"
    assert power["trough_month"] == "2026-02"


def test_empty_store(store: Store) -> None:
    report = category_demand_trend_report(store, START, "2026-04-01T00:00:00Z")
    assert report["categories"] == []
    assert report["totals"]["demand_seconds"] == 0
    assert report["totals"]["months_touched"] == 3
    assert report["totals"]["fleet_direction"] == "no_demand"
    assert report["totals"]["fastest_growing_category"] is None
    assert report["totals"]["steepest_declining_category"] is None
    assert category_demand_trend_rows(report) == []


def test_validation(store: Store) -> None:
    seed_world(store)
    with raises_code(ValidationError, "bad_time"):
        category_demand_trend_report(store, "2026-01-01T00:00:00.500Z", END)
    with raises_code(ValidationError, "bad_time"):
        category_demand_trend_report(store, datetime(2026, 1, 1), END)
    with raises_code(ValidationError, "bad_time"):
        category_demand_trend_report(store, datetime(2026, 1, 1, microsecond=1, tzinfo=UTC), END)

    class OffsetLess(tzinfo):
        def utcoffset(self, dt: datetime | None) -> timedelta | None:
            return None

        def dst(self, dt: datetime | None) -> timedelta | None:
            return None

    with raises_code(ValidationError, "bad_time"):
        category_demand_trend_report(store, datetime(2026, 1, 1, tzinfo=OffsetLess()), END)
    with raises_code(ValidationError, "bad_time"):
        category_demand_trend_report(store, 20260101, END)  # type: ignore[arg-type]
    with raises_code(ValidationError, "bad_window"):
        category_demand_trend_report(store, END, START)
    with raises_code(ValidationError, "bad_window"):
        category_demand_trend_report(store, START, START)
    with raises_code(ValidationError, "bad_window"):
        category_demand_trend_report(store, START, "2037-01-01T00:00:00Z")
    for bad_limit in (0, -1, 1001, True, 10**5000):
        with raises_code(ValidationError, "bad_int"):
            category_demand_trend_report(store, START, END, limit=bad_limit)
    # An offset instant naming the same window answers identically.
    shifted = category_demand_trend_report(
        store, "2026-01-01T02:00:00+02:00", "2026-07-01T02:00:00+02:00"
    )
    plain = category_demand_trend_report(store, START, END)
    assert shifted == plain


@pytest.mark.parametrize("limit", [1, 2, 3])
def test_limit_bounds(store: Store, limit: int) -> None:
    seed_world(store)
    report = category_demand_trend_report(store, START, END, limit=limit)
    assert len(report["categories"]) == limit
    assert report["totals"]["demand_seconds"] == 84 * DAY
