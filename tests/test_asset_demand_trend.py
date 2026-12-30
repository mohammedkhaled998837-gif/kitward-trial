"""Asset demand trend over calendar months, exact."""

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
from kitward.asset_demand_trend import (
    asset_demand_trend,
    asset_demand_trend_report,
    asset_demand_trend_rows,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

UTC = timezone.utc
DAY = 86400
START = "2026-01-01T00:00:00Z"
END = "2026-07-01T00:00:00Z"
MONTH_DAYS = (31, 28, 31, 30, 31, 30)


def seed_world(store: Store) -> None:
    """Jan-Jun 2026: GEN-1 2..12 demand days, SAW-1 12..2, IDLE-1 none."""
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    lift = insert_category(store, "LIFT")
    customer = insert_customer(store, "CUST-1")
    gen = insert_asset(store, "GEN-1", north, power)
    saw = insert_asset(store, "SAW-1", south, lift)
    insert_asset(store, "IDLE-1", north, power)
    for month, gen_days in enumerate((2, 4, 6, 8, 10, 12), start=1):
        saw_days = 14 - gen_days
        insert_reservation(
            store,
            customer,
            [(gen, 10000)],
            starts_at=f"2026-{month:02d}-01T00:00:00Z",
            ends_at=f"2026-{month:02d}-{1 + gen_days:02d}T00:00:00Z",
            quoted_cents=gen_days * 10000,
        )
        insert_reservation(
            store,
            customer,
            [(saw, 2500)],
            starts_at=f"2026-{month:02d}-01T00:00:00Z",
            ends_at=f"2026-{month:02d}-{1 + saw_days:02d}T00:00:00Z",
            quoted_cents=saw_days * 2500,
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
    return {str(row["asset_code"]): row for row in rows}


def test_trend_exact(store: Store) -> None:
    seed_world(store)
    before = audit_count(store)
    report = asset_demand_trend_report(store, START, END)
    assert audit_count(store) == before  # read-only proof
    assert report["depot_code"] is None
    assert report["category_code"] is None
    assert report["totals"] == {
        "demand_seconds": 84 * DAY,
        "demand_asset_days": 84.0,
        "months_touched": 6,
        "complete_months": 6,
        "assets": 3,
        "assets_with_demand": 2,
        "overbooked_assets": 0,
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
        "fastest_growing_asset": "GEN-1",
        "steepest_declining_asset": "SAW-1",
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

    entries = by_code(report["assets"])
    # Equal totals rank by code, so GEN-1 precedes SAW-1.
    assert [entry["asset_code"] for entry in report["assets"]] == [
        "GEN-1",
        "SAW-1",
        "IDLE-1",
    ]
    gen = entries["GEN-1"]
    assert gen["rank"] == 1
    assert gen["depot_code"] == "NORTH"
    assert gen["category_code"] == "POWER"
    assert gen["status"] == "available"
    assert gen["demand_seconds"] == 42 * DAY
    assert gen["demand_asset_days"] == 42.0
    assert gen["share_percent"] == 50.0
    assert gen["reservations"] == 6
    assert gen["overbooked_months"] == 0
    assert gen["mean_rate"] == 0.232  # 42/181
    assert gen["slope_rate_per_month"] == 0.0654
    assert gen["intercept_rate"] == 0.0681
    assert gen["slope_percent_of_mean"] == 28.19
    assert gen["direction"] == "strong_growth"
    assert gen["active_months"] == 6
    assert gen["longest_active_streak"] == 6
    assert gen["longest_silent_streak"] == 0
    assert gen["first_half_rate"] == 0.1333  # 12/90
    assert gen["second_half_rate"] == 0.3297  # 30/91
    assert gen["half_rate_change_percent"] == 147.25
    assert gen["first_half_share_percent"] == 28.57  # 12/42
    assert gen["second_half_share_percent"] == 71.43  # 30/42
    assert gen["share_shift_points"] == 42.86
    assert gen["recent_momentum_percent"] == 147.25
    assert gen["volatility_rate"] == 0.1119
    assert gen["coefficient_of_variation_percent"] == 48.29
    assert gen["peak_month"] == "2026-06"
    assert gen["peak_rate"] == 0.4  # 12/30
    assert gen["trough_month"] == "2026-01"
    assert gen["trough_rate"] == 0.0645  # 2/31
    assert gen["reasons"] == ["demand_growing", "share_gaining", "recent_surge"]
    assert [month["demand_seconds"] for month in gen["months"]] == [
        d * DAY for d in (2, 4, 6, 8, 10, 12)
    ]
    assert gen["months"][0]["share_percent"] == 14.29  # 2/14
    assert gen["months"][5]["share_percent"] == 85.71  # 12/14
    assert [month["reservations"] for month in gen["months"]] == [1] * 6
    assert not any(month["overbooked"] for month in gen["months"])

    saw = entries["SAW-1"]
    assert saw["rank"] == 2
    assert saw["depot_code"] == "SOUTH"
    assert saw["category_code"] == "LIFT"
    assert saw["demand_seconds"] == 42 * DAY
    assert saw["slope_rate_per_month"] == -0.067
    assert saw["intercept_rate"] == 0.4005
    assert saw["slope_percent_of_mean"] == -28.87
    assert saw["direction"] == "strong_decline"
    assert saw["first_half_rate"] == 0.3333  # 30/90
    assert saw["second_half_rate"] == 0.1319  # 12/91
    assert saw["half_rate_change_percent"] == -60.44
    assert saw["share_shift_points"] == -42.86
    assert saw["recent_momentum_percent"] == -60.44
    assert saw["volatility_rate"] == 0.115
    assert saw["coefficient_of_variation_percent"] == 49.36
    assert saw["peak_month"] == "2026-01"
    assert saw["peak_rate"] == 0.3871  # 12/31
    assert saw["trough_month"] == "2026-06"
    assert saw["trough_rate"] == 0.0667  # 2/30
    assert saw["reasons"] == ["demand_declining", "share_losing", "recent_drop"]

    idle = entries["IDLE-1"]
    assert idle["rank"] == 3
    assert idle["demand_seconds"] == 0
    assert idle["share_percent"] == 0.0
    assert idle["direction"] == "no_demand"
    assert idle["slope_rate_per_month"] == 0.0
    assert idle["slope_percent_of_mean"] is None
    assert idle["half_rate_change_percent"] is None
    assert idle["recent_momentum_percent"] is None
    assert idle["coefficient_of_variation_percent"] is None
    assert idle["peak_month"] is None
    assert idle["reasons"] == ["no_demand"]
    # Asset months reconcile to the fleet month and the total.
    for position in range(6):
        assert (
            sum(entry["months"][position]["demand_seconds"] for entry in entries.values())
            == 14 * DAY
        )
    assert sum(entry["demand_seconds"] for entry in entries.values()) == 84 * DAY


def test_filters_limit_and_single(store: Store) -> None:
    seed_world(store)
    north = asset_demand_trend_report(store, START, END, depot_code="NORTH")
    assert north["depot_code"] == "NORTH"
    assert north["totals"]["demand_seconds"] == 42 * DAY
    assert north["totals"]["assets"] == 2
    assert north["totals"]["fastest_growing_asset"] == "GEN-1"
    entries = by_code(north["assets"])
    assert set(entries) == {"GEN-1", "IDLE-1"}
    assert entries["GEN-1"]["share_percent"] == 100.0
    assert entries["GEN-1"]["share_shift_points"] == 0.0

    power = asset_demand_trend_report(store, START, END, category_code="POWER")
    assert power["category_code"] == "POWER"
    assert power["totals"]["demand_seconds"] == 42 * DAY
    assert [entry["asset_code"] for entry in power["assets"]] == ["GEN-1", "IDLE-1"]

    both = asset_demand_trend_report(store, START, END, depot_code="SOUTH", category_code="POWER")
    assert both["assets"] == []
    assert both["totals"]["demand_seconds"] == 0
    assert both["totals"]["fleet_direction"] == "no_demand"

    limited = asset_demand_trend_report(store, START, END, limit=1)
    assert [entry["asset_code"] for entry in limited["assets"]] == ["GEN-1"]
    assert limited["totals"]["demand_seconds"] == 84 * DAY
    assert limited["totals"]["assets"] == 3

    single = asset_demand_trend(store, "SAW-1", START, END)
    assert single["rank"] == 2
    assert single["direction"] == "strong_decline"
    assert single["fleet_demand_seconds"] == 84 * DAY
    quiet = asset_demand_trend(store, "IDLE-1", START, END)
    assert quiet["direction"] == "no_demand"
    with raises_code(NotFoundError, "asset_not_found"):
        asset_demand_trend(store, "NOPE", START, END)
    with raises_code(NotFoundError, "depot_not_found"):
        asset_demand_trend_report(store, START, END, depot_code="NOPE")
    with raises_code(NotFoundError, "category_not_found"):
        asset_demand_trend_report(store, START, END, category_code="NOPE")

    rows = asset_demand_trend_rows(asset_demand_trend_report(store, START, END))
    assert len(rows) == 18  # three assets by six months
    assert rows[0] == {
        "asset_code": "GEN-1",
        "depot_code": "NORTH",
        "category_code": "POWER",
        "status": "available",
        "rank": 1,
        "direction": "strong_growth",
        "label": "2026-01",
        "demand_seconds": 2 * DAY,
        "demand_asset_days": 2.0,
        "rate": 0.0645,
        "share_percent": 14.29,
        "reservations": 1,
        "overbooked": False,
    }
    assert sum(row["demand_seconds"] for row in rows) == 84 * DAY
    with raises_code(ValidationError, "bad_report"):
        asset_demand_trend_rows({})
    with raises_code(ValidationError, "bad_report"):
        asset_demand_trend_rows({"assets": [{"asset_code": "X"}]})


def test_overbooked_and_retired(store: Store) -> None:
    depot = insert_depot(store, "NORTH")
    category = insert_category(store, "POWER")
    customer = insert_customer(store, "CUST-1")
    old = insert_asset(store, "OLD-1", depot, category, status="retired")
    # Two overlapping 20-day lines in January: gross demand is 40 days,
    # more than the month holds. Overlaps both count, never capped.
    for _ in range(2):
        insert_reservation(
            store,
            customer,
            [(old, 10000)],
            starts_at="2026-01-01T00:00:00Z",
            ends_at="2026-01-21T00:00:00Z",
            quoted_cents=200000,
        )
    report = asset_demand_trend_report(store, START, "2026-04-01T00:00:00Z")
    assert report["totals"]["demand_seconds"] == 40 * DAY
    assert report["totals"]["overbooked_assets"] == 1
    entry = report["assets"][0]
    assert entry["status"] == "retired"
    assert entry["demand_seconds"] == 40 * DAY
    assert entry["reservations"] == 2
    assert entry["overbooked_months"] == 1
    assert entry["months"][0]["demand_seconds"] == 40 * DAY
    assert entry["months"][0]["rate"] == 1.2903  # 40/31, above a full month
    assert entry["months"][0]["overbooked"] is True
    assert entry["months"][1]["overbooked"] is False
    assert entry["mean_rate"] == 0.4444  # 40/90
    assert entry["slope_rate_per_month"] == -0.6452
    assert entry["direction"] == "strong_decline"
    assert entry["reasons"] == [
        "demand_declining",
        "volatile",
        "sparse",
        "overbooked",
        "retired",
    ]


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
    report = asset_demand_trend_report(store, "2026-01-15T00:00:00Z", "2026-02-15T00:00:00Z")
    assert [month["exposure_seconds"] for month in report["months"]] == [17 * DAY, 14 * DAY]
    assert [month["complete"] for month in report["months"]] == [False, False]
    assert report["totals"]["complete_months"] == 0
    assert report["totals"]["demand_seconds"] == 3 * DAY
    gen_entry = report["assets"][0]
    assert [month["demand_seconds"] for month in gen_entry["months"]] == [2 * DAY, DAY]
    assert gen_entry["months"][0]["rate"] == 0.1176  # 2/17
    assert gen_entry["months"][1]["rate"] == 0.0714  # 1/14
    assert gen_entry["direction"] == "insufficient_data"  # under three months
    assert gen_entry["recent_momentum_percent"] is None
    assert gen_entry["first_half_share_percent"] == 100.0
    assert gen_entry["second_half_share_percent"] == 100.0
    assert gen_entry["share_shift_points"] == 0.0
    assert gen_entry["peak_month"] == "2026-01"
    assert gen_entry["trough_month"] == "2026-02"


def test_empty_store(store: Store) -> None:
    report = asset_demand_trend_report(store, START, "2026-04-01T00:00:00Z")
    assert report["assets"] == []
    assert report["totals"]["demand_seconds"] == 0
    assert report["totals"]["months_touched"] == 3
    assert report["totals"]["fleet_direction"] == "no_demand"
    assert report["totals"]["fastest_growing_asset"] is None
    assert report["totals"]["steepest_declining_asset"] is None
    assert asset_demand_trend_rows(report) == []


def test_validation(store: Store) -> None:
    seed_world(store)
    with raises_code(ValidationError, "bad_time"):
        asset_demand_trend_report(store, "2026-01-01T00:00:00.500Z", END)
    with raises_code(ValidationError, "bad_time"):
        asset_demand_trend_report(store, datetime(2026, 1, 1), END)
    with raises_code(ValidationError, "bad_time"):
        asset_demand_trend_report(store, datetime(2026, 1, 1, microsecond=1, tzinfo=UTC), END)

    class OffsetLess(tzinfo):
        def utcoffset(self, dt: datetime | None) -> timedelta | None:
            return None

        def dst(self, dt: datetime | None) -> timedelta | None:
            return None

    with raises_code(ValidationError, "bad_time"):
        asset_demand_trend_report(store, datetime(2026, 1, 1, tzinfo=OffsetLess()), END)
    with raises_code(ValidationError, "bad_time"):
        asset_demand_trend_report(store, 20260101, END)  # type: ignore[arg-type]
    with raises_code(ValidationError, "bad_window"):
        asset_demand_trend_report(store, END, START)
    with raises_code(ValidationError, "bad_window"):
        asset_demand_trend_report(store, START, START)
    with raises_code(ValidationError, "bad_window"):
        asset_demand_trend_report(store, START, "2037-01-01T00:00:00Z")
    for bad_limit in (0, -1, 1001, True, 10**5000):
        with raises_code(ValidationError, "bad_int"):
            asset_demand_trend_report(store, START, END, limit=bad_limit)
    # An offset instant naming the same window answers identically.
    shifted = asset_demand_trend_report(
        store, "2026-01-01T02:00:00+02:00", "2026-07-01T02:00:00+02:00"
    )
    plain = asset_demand_trend_report(store, START, END)
    assert shifted == plain


@pytest.mark.parametrize("limit", [1, 2, 3])
def test_limit_bounds(store: Store, limit: int) -> None:
    seed_world(store)
    report = asset_demand_trend_report(store, START, END, limit=limit)
    assert len(report["assets"]) == limit
    assert report["totals"]["demand_seconds"] == 84 * DAY
