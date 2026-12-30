"""Depot demand trend over calendar months, exact."""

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
from kitward.depot_demand_trend import (
    depot_demand_trend,
    depot_demand_trend_report,
    depot_demand_trend_rows,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

UTC = timezone.utc
DAY = 86400
START = "2026-01-01T00:00:00Z"
END = "2026-07-01T00:00:00Z"
MONTH_DAYS = (31, 28, 31, 30, 31, 30)


def seed_world(store: Store) -> None:
    """Jan-Jun 2026: NORTH 2..12 demand days, SOUTH 12..2, EAST/WEST none."""
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    insert_depot(store, "EAST", active=0)
    west = insert_depot(store, "WEST")
    power = insert_category(store, "POWER")
    lift = insert_category(store, "LIFT")
    customer = insert_customer(store, "CUST-1")
    gen = insert_asset(store, "GEN-1", north, power)
    saw = insert_asset(store, "SAW-1", south, lift)
    insert_asset(store, "OLD-1", west, power, status="retired")
    for month, north_days in enumerate((2, 4, 6, 8, 10, 12), start=1):
        south_days = 14 - north_days
        insert_reservation(
            store,
            customer,
            [(gen, 10000)],
            starts_at=f"2026-{month:02d}-01T00:00:00Z",
            ends_at=f"2026-{month:02d}-{1 + north_days:02d}T00:00:00Z",
            quoted_cents=north_days * 10000,
        )
        insert_reservation(
            store,
            customer,
            [(saw, 2500)],
            starts_at=f"2026-{month:02d}-01T00:00:00Z",
            ends_at=f"2026-{month:02d}-{1 + south_days:02d}T00:00:00Z",
            quoted_cents=south_days * 2500,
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
    return {str(row["depot_code"]): row for row in rows}


def test_trend_exact(store: Store) -> None:
    seed_world(store)
    before = audit_count(store)
    report = depot_demand_trend_report(store, START, END)
    assert audit_count(store) == before  # read-only proof
    assert report["totals"] == {
        "demand_seconds": 84 * DAY,
        "demand_asset_days": 84.0,
        "months_touched": 6,
        "complete_months": 6,
        "depots": 4,
        "active_depots": 3,
        "depots_with_demand": 2,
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
            "no_demand": 2,
        },
        "fastest_growing_depot": "NORTH",
        "steepest_declining_depot": "SOUTH",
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

    entries = by_code(report["depots"])
    # Equal totals rank by code, so NORTH precedes SOUTH.
    assert [entry["depot_code"] for entry in report["depots"]] == [
        "NORTH",
        "SOUTH",
        "EAST",
        "WEST",
    ]
    north = entries["NORTH"]
    assert north["rank"] == 1
    assert north["active"] is True
    assert north["fleet_assets"] == 1
    assert north["rentable_assets"] == 1
    assert north["demand_per_rentable_asset_days"] == 42.0
    assert north["demand_seconds"] == 42 * DAY
    assert north["demand_asset_days"] == 42.0
    assert north["share_percent"] == 50.0
    assert north["reservations"] == 6
    assert north["mean_rate"] == 0.232  # 42/181
    assert north["slope_rate_per_month"] == 0.0654
    assert north["intercept_rate"] == 0.0681
    assert north["slope_percent_of_mean"] == 28.19
    assert north["direction"] == "strong_growth"
    assert north["active_months"] == 6
    assert north["longest_active_streak"] == 6
    assert north["longest_silent_streak"] == 0
    assert north["first_half_rate"] == 0.1333  # 12/90
    assert north["second_half_rate"] == 0.3297  # 30/91
    assert north["half_rate_change_percent"] == 147.25
    assert north["first_half_share_percent"] == 28.57  # 12/42
    assert north["second_half_share_percent"] == 71.43  # 30/42
    assert north["share_shift_points"] == 42.86
    assert north["recent_momentum_percent"] == 147.25
    assert north["volatility_rate"] == 0.1119
    assert north["coefficient_of_variation_percent"] == 48.29
    assert north["peak_month"] == "2026-06"
    assert north["peak_rate"] == 0.4  # 12/30
    assert north["trough_month"] == "2026-01"
    assert north["trough_rate"] == 0.0645  # 2/31
    assert north["reasons"] == ["demand_growing", "share_gaining", "recent_surge"]
    assert [month["demand_seconds"] for month in north["months"]] == [
        d * DAY for d in (2, 4, 6, 8, 10, 12)
    ]
    assert north["months"][0]["share_percent"] == 14.29  # 2/14
    assert north["months"][5]["share_percent"] == 85.71  # 12/14
    assert [month["reservations"] for month in north["months"]] == [1] * 6

    south = entries["SOUTH"]
    assert south["rank"] == 2
    assert south["demand_seconds"] == 42 * DAY
    assert south["demand_per_rentable_asset_days"] == 42.0
    assert south["slope_rate_per_month"] == -0.067
    assert south["intercept_rate"] == 0.4005
    assert south["slope_percent_of_mean"] == -28.87
    assert south["direction"] == "strong_decline"
    assert south["first_half_rate"] == 0.3333  # 30/90
    assert south["second_half_rate"] == 0.1319  # 12/91
    assert south["half_rate_change_percent"] == -60.44
    assert south["share_shift_points"] == -42.86
    assert south["recent_momentum_percent"] == -60.44
    assert south["volatility_rate"] == 0.115
    assert south["coefficient_of_variation_percent"] == 49.36
    assert south["peak_month"] == "2026-01"
    assert south["peak_rate"] == 0.3871  # 12/31
    assert south["trough_month"] == "2026-06"
    assert south["trough_rate"] == 0.0667  # 2/30
    assert south["reasons"] == ["demand_declining", "share_losing", "recent_drop"]

    east = entries["EAST"]
    assert east["rank"] == 3
    assert east["active"] is False
    assert east["fleet_assets"] == 0
    assert east["rentable_assets"] == 0
    assert east["demand_per_rentable_asset_days"] is None
    assert east["demand_seconds"] == 0
    assert east["share_percent"] == 0.0
    assert east["direction"] == "no_demand"
    assert east["slope_rate_per_month"] == 0.0
    assert east["slope_percent_of_mean"] is None
    assert east["half_rate_change_percent"] is None
    assert east["recent_momentum_percent"] is None
    assert east["coefficient_of_variation_percent"] is None
    assert east["peak_month"] is None
    assert east["reasons"] == ["inactive_depot", "no_demand", "no_rentable_assets"]

    west = entries["WEST"]
    assert west["rank"] == 4
    assert west["active"] is True
    assert west["fleet_assets"] == 1  # the retired asset still homes here
    assert west["rentable_assets"] == 0
    assert west["demand_per_rentable_asset_days"] is None
    assert west["direction"] == "no_demand"
    assert west["reasons"] == ["no_demand", "no_rentable_assets"]
    # Depot months reconcile to the fleet month and the total.
    for position in range(6):
        assert (
            sum(entry["months"][position]["demand_seconds"] for entry in entries.values())
            == 14 * DAY
        )
    assert sum(entry["demand_seconds"] for entry in entries.values()) == 84 * DAY


def test_category_filter_limit_and_single(store: Store) -> None:
    seed_world(store)
    power = depot_demand_trend_report(store, START, END, category_code="POWER")
    assert power["category_code"] == "POWER"
    assert power["totals"]["demand_seconds"] == 42 * DAY
    assert power["totals"]["fastest_growing_depot"] == "NORTH"
    entries = by_code(power["depots"])
    assert entries["NORTH"]["share_percent"] == 100.0
    assert entries["NORTH"]["share_shift_points"] == 0.0
    assert entries["SOUTH"]["direction"] == "no_demand"
    assert entries["SOUTH"]["demand_seconds"] == 0

    limited = depot_demand_trend_report(store, START, END, limit=1)
    assert [entry["depot_code"] for entry in limited["depots"]] == ["NORTH"]
    assert limited["totals"]["demand_seconds"] == 84 * DAY
    assert limited["totals"]["depots"] == 4

    single = depot_demand_trend(store, "NORTH", START, END)
    assert single["rank"] == 1
    assert single["direction"] == "strong_growth"
    assert single["fleet_demand_seconds"] == 84 * DAY
    quiet = depot_demand_trend(store, "EAST", START, END)
    assert quiet["direction"] == "no_demand"
    assert quiet["active"] is False
    with raises_code(NotFoundError, "depot_not_found"):
        depot_demand_trend(store, "NOPE", START, END)
    with raises_code(NotFoundError, "category_not_found"):
        depot_demand_trend_report(store, START, END, category_code="NOPE")

    rows = depot_demand_trend_rows(depot_demand_trend_report(store, START, END))
    assert len(rows) == 24  # four depots by six months
    assert rows[0] == {
        "depot_code": "NORTH",
        "rank": 1,
        "direction": "strong_growth",
        "label": "2026-01",
        "demand_seconds": 2 * DAY,
        "demand_asset_days": 2.0,
        "rate": 0.0645,
        "share_percent": 14.29,
        "reservations": 1,
    }
    assert sum(row["demand_seconds"] for row in rows) == 84 * DAY
    with raises_code(ValidationError, "bad_report"):
        depot_demand_trend_rows({})
    with raises_code(ValidationError, "bad_report"):
        depot_demand_trend_rows({"depots": [{"depot_code": "X"}]})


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
    report = depot_demand_trend_report(store, "2026-01-15T00:00:00Z", "2026-02-15T00:00:00Z")
    assert [month["exposure_seconds"] for month in report["months"]] == [17 * DAY, 14 * DAY]
    assert [month["complete"] for month in report["months"]] == [False, False]
    assert report["totals"]["complete_months"] == 0
    assert report["totals"]["demand_seconds"] == 3 * DAY
    north = report["depots"][0]
    assert [month["demand_seconds"] for month in north["months"]] == [2 * DAY, DAY]
    assert north["months"][0]["rate"] == 0.1176  # 2/17
    assert north["months"][1]["rate"] == 0.0714  # 1/14
    assert north["direction"] == "insufficient_data"  # under three months
    assert north["recent_momentum_percent"] is None
    assert north["first_half_share_percent"] == 100.0
    assert north["second_half_share_percent"] == 100.0
    assert north["share_shift_points"] == 0.0
    assert north["peak_month"] == "2026-01"
    assert north["trough_month"] == "2026-02"


def test_empty_store(store: Store) -> None:
    report = depot_demand_trend_report(store, START, "2026-04-01T00:00:00Z")
    assert report["depots"] == []
    assert report["totals"]["demand_seconds"] == 0
    assert report["totals"]["months_touched"] == 3
    assert report["totals"]["fleet_direction"] == "no_demand"
    assert report["totals"]["fastest_growing_depot"] is None
    assert report["totals"]["steepest_declining_depot"] is None
    assert depot_demand_trend_rows(report) == []


def test_validation(store: Store) -> None:
    seed_world(store)
    with raises_code(ValidationError, "bad_time"):
        depot_demand_trend_report(store, "2026-01-01T00:00:00.500Z", END)
    with raises_code(ValidationError, "bad_time"):
        depot_demand_trend_report(store, datetime(2026, 1, 1), END)
    with raises_code(ValidationError, "bad_time"):
        depot_demand_trend_report(store, datetime(2026, 1, 1, microsecond=1, tzinfo=UTC), END)

    class OffsetLess(tzinfo):
        def utcoffset(self, dt: datetime | None) -> timedelta | None:
            return None

        def dst(self, dt: datetime | None) -> timedelta | None:
            return None

    with raises_code(ValidationError, "bad_time"):
        depot_demand_trend_report(store, datetime(2026, 1, 1, tzinfo=OffsetLess()), END)
    with raises_code(ValidationError, "bad_time"):
        depot_demand_trend_report(store, 20260101, END)  # type: ignore[arg-type]
    with raises_code(ValidationError, "bad_window"):
        depot_demand_trend_report(store, END, START)
    with raises_code(ValidationError, "bad_window"):
        depot_demand_trend_report(store, START, START)
    with raises_code(ValidationError, "bad_window"):
        depot_demand_trend_report(store, START, "2037-01-01T00:00:00Z")
    for bad_limit in (0, -1, 1001, True, 10**5000):
        with raises_code(ValidationError, "bad_int"):
            depot_demand_trend_report(store, START, END, limit=bad_limit)
    # An offset instant naming the same window answers identically.
    shifted = depot_demand_trend_report(
        store, "2026-01-01T02:00:00+02:00", "2026-07-01T02:00:00+02:00"
    )
    plain = depot_demand_trend_report(store, START, END)
    assert shifted == plain


@pytest.mark.parametrize("limit", [1, 2, 4])
def test_limit_bounds(store: Store, limit: int) -> None:
    seed_world(store)
    report = depot_demand_trend_report(store, START, END, limit=limit)
    assert len(report["depots"]) == limit
    assert report["totals"]["demand_seconds"] == 84 * DAY
