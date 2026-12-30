"""Customer demand trend over calendar months, exact."""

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
from kitward.customer_demand_trend import (
    customer_demand_trend,
    customer_demand_trend_report,
    customer_demand_trend_rows,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

UTC = timezone.utc
DAY = 86400
START = "2026-01-01T00:00:00Z"
END = "2026-07-01T00:00:00Z"
MONTH_DAYS = (31, 28, 31, 30, 31, 30)


def seed_world(store: Store) -> None:
    """Jan-Jun 2026: ALPHA 2..12 demand days, blocked BETA 12..2, EMPTY none."""
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    lift = insert_category(store, "LIFT")
    alpha = insert_customer(store, "ALPHA")
    beta = insert_customer(store, "BETA", blocked=1)
    insert_customer(store, "EMPTY")
    gen = insert_asset(store, "GEN-1", north, power)
    saw = insert_asset(store, "SAW-1", south, lift)
    for month, alpha_days in enumerate((2, 4, 6, 8, 10, 12), start=1):
        beta_days = 14 - alpha_days
        insert_reservation(
            store,
            alpha,
            [(gen, 10000)],
            starts_at=f"2026-{month:02d}-01T00:00:00Z",
            ends_at=f"2026-{month:02d}-{1 + alpha_days:02d}T00:00:00Z",
            quoted_cents=alpha_days * 10000,
        )
        insert_reservation(
            store,
            beta,
            [(saw, 2500)],
            starts_at=f"2026-{month:02d}-01T00:00:00Z",
            ends_at=f"2026-{month:02d}-{1 + beta_days:02d}T00:00:00Z",
            quoted_cents=beta_days * 2500,
        )
    # Drafts and cancellations never count as demand.
    insert_reservation(
        store,
        alpha,
        [(gen, 10000)],
        starts_at="2026-03-01T00:00:00Z",
        ends_at="2026-03-31T00:00:00Z",
        status="draft",
        quoted_cents=300000,
    )
    insert_reservation(
        store,
        beta,
        [(saw, 2500)],
        starts_at="2026-05-01T00:00:00Z",
        ends_at="2026-05-31T00:00:00Z",
        status="cancelled",
        quoted_cents=75000,
    )


def by_code(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {str(row["customer_code"]): row for row in rows}


def test_trend_exact(store: Store) -> None:
    seed_world(store)
    before = audit_count(store)
    report = customer_demand_trend_report(store, START, END)
    assert audit_count(store) == before  # read-only proof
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
        "direction_counts": {
            "strong_growth": 1,
            "growing": 0,
            "stable": 0,
            "declining": 0,
            "strong_decline": 1,
            "insufficient_data": 0,
            "no_demand": 1,
        },
        "fastest_growing_customer": "ALPHA",
        "steepest_declining_customer": "BETA",
        "top_customer": "ALPHA",
        "top_customer_share_percent": 50.0,
        "demand_concentration_hhi": 5000.0,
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
    assert [month["active_customers"] for month in months] == [2] * 6
    assert months[0]["name"] == "January"
    assert months[0]["rate"] == 0.4516  # 14/31
    assert months[1]["rate"] == 0.5  # 14/28

    entries = by_code(report["customers"])
    # Equal totals rank by code, so ALPHA precedes BETA.
    assert [entry["customer_code"] for entry in report["customers"]] == [
        "ALPHA",
        "BETA",
        "EMPTY",
    ]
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
    assert alpha["reasons"] == [
        "demand_growing",
        "share_gaining",
        "recent_surge",
        "majority_of_demand",
    ]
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
    assert beta["reasons"] == [
        "blocked_customer",
        "demand_declining",
        "share_losing",
        "recent_drop",
        "majority_of_demand",
    ]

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
    for position in range(6):
        assert (
            sum(entry["months"][position]["demand_seconds"] for entry in entries.values())
            == 14 * DAY
        )
    assert sum(entry["demand_seconds"] for entry in entries.values()) == 84 * DAY


def test_filters_limit_and_single(store: Store) -> None:
    seed_world(store)
    north = customer_demand_trend_report(store, START, END, depot_code="NORTH")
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

    lift = customer_demand_trend_report(store, START, END, category_code="LIFT")
    assert lift["category_code"] == "LIFT"
    assert lift["totals"]["demand_seconds"] == 42 * DAY
    assert lift["totals"]["top_customer"] == "BETA"
    assert by_code(lift["customers"])["ALPHA"]["direction"] == "no_demand"

    filtered = customer_demand_trend_report(store, START, END, customer_code="BETA")
    assert [entry["customer_code"] for entry in filtered["customers"]] == ["BETA"]
    assert filtered["customers"][0]["rank"] == 2  # fleet rank kept
    assert filtered["totals"]["demand_seconds"] == 84 * DAY
    assert filtered["totals"]["customers"] == 3

    limited = customer_demand_trend_report(store, START, END, limit=1)
    assert [entry["customer_code"] for entry in limited["customers"]] == ["ALPHA"]
    assert limited["totals"]["demand_seconds"] == 84 * DAY

    single = customer_demand_trend(store, "BETA", START, END)
    assert single["rank"] == 2
    assert single["blocked"] is True
    assert single["direction"] == "strong_decline"
    assert single["fleet_demand_seconds"] == 84 * DAY
    quiet = customer_demand_trend(store, "EMPTY", START, END)
    assert quiet["direction"] == "no_demand"
    with raises_code(NotFoundError, "customer_not_found"):
        customer_demand_trend(store, "NOPE", START, END)
    with raises_code(NotFoundError, "customer_not_found"):
        customer_demand_trend_report(store, START, END, customer_code="NOPE")
    with raises_code(NotFoundError, "depot_not_found"):
        customer_demand_trend_report(store, START, END, depot_code="NOPE")
    with raises_code(NotFoundError, "category_not_found"):
        customer_demand_trend_report(store, START, END, category_code="NOPE")

    rows = customer_demand_trend_rows(customer_demand_trend_report(store, START, END))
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
    assert sum(row["demand_seconds"] for row in rows) == 84 * DAY
    with raises_code(ValidationError, "bad_report"):
        customer_demand_trend_rows({})
    with raises_code(ValidationError, "bad_report"):
        customer_demand_trend_rows({"customers": [{"customer_code": "X"}]})


def test_partial_months_multi_line_and_insufficient_data(store: Store) -> None:
    depot = insert_depot(store, "NORTH")
    category = insert_category(store, "POWER")
    customer = insert_customer(store, "CUST-1")
    gen = insert_asset(store, "GEN-1", depot, category)
    drill = insert_asset(store, "DRILL-1", depot, category)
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
    report = customer_demand_trend_report(store, START, "2026-04-01T00:00:00Z")
    assert report["customers"] == []
    assert report["totals"]["demand_seconds"] == 0
    assert report["totals"]["months_touched"] == 3
    assert report["totals"]["fleet_direction"] == "no_demand"
    assert report["totals"]["fastest_growing_customer"] is None
    assert report["totals"]["steepest_declining_customer"] is None
    assert report["totals"]["top_customer"] is None
    assert report["totals"]["top_customer_share_percent"] is None
    assert report["totals"]["demand_concentration_hhi"] is None
    assert customer_demand_trend_rows(report) == []


def test_validation(store: Store) -> None:
    seed_world(store)
    with raises_code(ValidationError, "bad_time"):
        customer_demand_trend_report(store, "2026-01-01T00:00:00.500Z", END)
    with raises_code(ValidationError, "bad_time"):
        customer_demand_trend_report(store, datetime(2026, 1, 1), END)
    with raises_code(ValidationError, "bad_time"):
        customer_demand_trend_report(store, datetime(2026, 1, 1, microsecond=1, tzinfo=UTC), END)

    class OffsetLess(tzinfo):
        def utcoffset(self, dt: datetime | None) -> timedelta | None:
            return None

        def dst(self, dt: datetime | None) -> timedelta | None:
            return None

    with raises_code(ValidationError, "bad_time"):
        customer_demand_trend_report(store, datetime(2026, 1, 1, tzinfo=OffsetLess()), END)
    with raises_code(ValidationError, "bad_time"):
        customer_demand_trend_report(store, 20260101, END)  # type: ignore[arg-type]
    with raises_code(ValidationError, "bad_window"):
        customer_demand_trend_report(store, END, START)
    with raises_code(ValidationError, "bad_window"):
        customer_demand_trend_report(store, START, START)
    with raises_code(ValidationError, "bad_window"):
        customer_demand_trend_report(store, START, "2037-01-01T00:00:00Z")
    for bad_limit in (0, -1, 1001, True, 10**5000):
        with raises_code(ValidationError, "bad_int"):
            customer_demand_trend_report(store, START, END, limit=bad_limit)
    # An offset instant naming the same window answers identically.
    shifted = customer_demand_trend_report(
        store, "2026-01-01T02:00:00+02:00", "2026-07-01T02:00:00+02:00"
    )
    plain = customer_demand_trend_report(store, START, END)
    assert shifted == plain


@pytest.mark.parametrize("limit", [1, 2, 3])
def test_limit_bounds(store: Store, limit: int) -> None:
    seed_world(store)
    report = customer_demand_trend_report(store, START, END, limit=limit)
    assert len(report["customers"]) == limit
    assert report["totals"]["demand_seconds"] == 84 * DAY
