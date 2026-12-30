"""Seasonal demand profile across years and categories, exact."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone, tzinfo
from typing import Any

import pytest

from conftest import (
    insert_asset,
    insert_category,
    insert_customer,
    insert_depot,
    insert_reservation,
    raises_code,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.seasonal_demand import (
    category_seasonal_demand,
    seasonal_demand_report,
    seasonal_demand_rows,
)
from kitward.store import Store

UTC = timezone.utc
DAY = 86400
START = "2025-01-01T00:00:00Z"
END = "2027-01-01T00:00:00Z"


def seed_world(store: Store) -> None:
    """Two years: POWER 60 demand days (Jan/Jul), LIFT 20 (April)."""
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    lift = insert_category(store, "LIFT")
    insert_category(store, "EMPTY")
    customer = insert_customer(store, "CUST-1")
    gen = insert_asset(store, "GEN-1", north, power)
    saw = insert_asset(store, "SAW-1", south, lift)
    for starts, ends in (
        ("2025-01-01T00:00:00Z", "2025-01-11T00:00:00Z"),  # 10 January days
        ("2026-01-01T00:00:00Z", "2026-01-21T00:00:00Z"),  # 20, doubled
        ("2025-07-01T00:00:00Z", "2025-07-16T00:00:00Z"),  # 15 July days
        ("2026-07-01T00:00:00Z", "2026-07-16T00:00:00Z"),  # 15, flat
    ):
        insert_reservation(
            store, customer, [(gen, 10000)], starts_at=starts, ends_at=ends, quoted_cents=100000
        )
    for year in (2025, 2026):
        insert_reservation(
            store,
            customer,
            [(saw, 2500)],
            starts_at=f"{year}-04-01T00:00:00Z",
            ends_at=f"{year}-04-11T00:00:00Z",
            quoted_cents=25000,
        )
    # Drafts and cancellations never count as demand.
    insert_reservation(
        store,
        customer,
        [(gen, 10000)],
        starts_at="2025-03-01T00:00:00Z",
        ends_at="2025-03-31T00:00:00Z",
        status="draft",
        quoted_cents=300000,
    )
    insert_reservation(
        store,
        customer,
        [(saw, 2500)],
        starts_at="2026-08-01T00:00:00Z",
        ends_at="2026-08-31T00:00:00Z",
        status="cancelled",
        quoted_cents=75000,
    )


def by_code(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {str(row["category_code"]): row for row in rows}


def by_name(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {str(row["name"]): row for row in rows}


def test_fleet_profile_exact(store: Store) -> None:
    seed_world(store)
    report = seasonal_demand_report(store, START, END)
    assert report["window_seconds"] == 730 * DAY
    assert report["totals"] == {
        "demand_seconds": 80 * DAY,
        "demand_asset_days": 80.0,
        "complete_year": True,
        "amplitude_index_points": 441.53,
        "peak_to_trough_ratio": None,
        "top_three_month_share_percent": 100.0,
        "seasonal_strength": "strong",
        "year_over_year_comparisons": 3,
        "categories_with_demand": 2,
    }
    months = by_name(report["months"])
    assert len(report["months"]) == 12
    january = months["January"]
    assert january["years_observed"] == 2
    assert january["exposure_seconds"] == 62 * DAY
    assert january["demand_seconds"] == 30 * DAY
    assert january["demand_asset_days"] == 30.0
    assert january["demand_share_percent"] == 37.5
    # (30/62) / (80/730) * 100
    assert january["demand_index"] == 441.53
    assert months["April"]["demand_seconds"] == 20 * DAY
    assert months["April"]["exposure_seconds"] == 60 * DAY
    assert months["April"]["demand_index"] == 304.17
    assert months["July"]["demand_index"] == 441.53
    assert months["February"]["demand_seconds"] == 0
    assert months["February"]["demand_index"] == 0.0
    assert months["February"]["exposure_seconds"] == 56 * DAY
    # January and July tie on index; the earliest month peaks.
    assert report["peak_month"] == "January"
    assert report["trough_month"] == "February"
    seasons = {str(row["season"]): row for row in report["seasons"]}
    assert seasons["winter"]["months"] == [12, 1, 2]
    assert seasons["winter"]["exposure_seconds"] == 180 * DAY
    assert seasons["winter"]["demand_seconds"] == 30 * DAY
    assert seasons["winter"]["demand_index"] == 152.08
    assert seasons["spring"]["demand_seconds"] == 20 * DAY
    assert seasons["spring"]["demand_index"] == 99.18
    assert seasons["summer"]["demand_seconds"] == 30 * DAY
    assert seasons["summer"]["demand_index"] == 148.78
    assert seasons["autumn"]["demand_seconds"] == 0
    assert seasons["autumn"]["demand_index"] == 0.0
    assert report["peak_season"] == "winter"
    assert report["trough_season"] == "autumn"
    # Every view reconciles to the same demand seconds.
    assert sum(row["demand_seconds"] for row in report["months"]) == 80 * DAY
    assert sum(row["demand_seconds"] for row in report["seasons"]) == 80 * DAY
    assert sum(row["exposure_seconds"] for row in report["months"]) == 730 * DAY


def test_monthly_series_and_year_over_year(store: Store) -> None:
    seed_world(store)
    report = seasonal_demand_report(store, START, END)
    series = {str(row["label"]): row for row in report["monthly_series"]}
    assert len(report["monthly_series"]) == 24
    assert series["2025-01"]["demand_seconds"] == 10 * DAY
    assert series["2025-01"]["demand_share_percent"] == 12.5
    assert series["2025-01"]["demand_index"] == 294.35
    assert series["2025-01"]["year_over_year_change_percent"] is None
    assert series["2026-01"]["demand_seconds"] == 20 * DAY
    assert series["2026-01"]["demand_index"] == 588.71
    # Daily rate doubled against January 2025.
    assert series["2026-01"]["year_over_year_change_percent"] == 100.0
    assert series["2026-04"]["year_over_year_change_percent"] == 0.0
    assert series["2026-07"]["year_over_year_change_percent"] == 0.0
    # A month with no demand either year has no change figure.
    assert series["2026-02"]["demand_seconds"] == 0
    assert series["2026-02"]["year_over_year_change_percent"] is None
    assert sum(row["demand_seconds"] for row in report["monthly_series"]) == 80 * DAY


def test_category_profiles_exact(store: Store) -> None:
    seed_world(store)
    report = seasonal_demand_report(store, START, END)
    categories = by_code(report["by_category"])
    assert [row["category_code"] for row in report["by_category"]] == ["POWER", "LIFT", "EMPTY"]
    power = categories["POWER"]
    assert power["rank"] == 1
    assert power["demand_seconds"] == 60 * DAY
    assert power["demand_share_percent"] == 75.0
    assert power["peak_month"] == "January"
    assert power["peak_season"] == "winter"
    assert power["amplitude_index_points"] == 588.71
    # Trough months demanded nothing, so no ratio is invented.
    assert power["peak_to_trough_ratio"] is None
    assert power["top_three_month_share_percent"] == 100.0
    assert power["seasonal_strength"] == "strong"
    power_months = by_name(power["months"])
    assert power_months["January"]["demand_share_percent"] == 50.0
    assert power_months["January"]["demand_index"] == 588.71
    power_seasons = {str(row["season"]): row for row in power["seasons"]}
    assert power_seasons["winter"]["demand_index"] == 202.78
    assert power_seasons["summer"]["demand_index"] == 198.37
    lift = categories["LIFT"]
    assert lift["rank"] == 2
    assert lift["demand_seconds"] == 20 * DAY
    assert lift["demand_share_percent"] == 25.0
    assert lift["peak_month"] == "April"
    assert lift["peak_season"] == "spring"
    assert lift["amplitude_index_points"] == 1216.67
    empty = categories["EMPTY"]
    assert empty["rank"] == 3
    assert empty["demand_seconds"] == 0
    assert empty["demand_share_percent"] == 0.0
    assert empty["peak_month"] is None
    assert empty["amplitude_index_points"] is None
    assert empty["seasonal_strength"] == "no_demand"
    assert all(row["demand_index"] is None for row in empty["months"])
    assert sum(row["demand_seconds"] for row in report["by_category"]) == 80 * DAY


def test_filters_limit_and_single_category(store: Store) -> None:
    seed_world(store)
    south = seasonal_demand_report(store, START, END, depot_code="SOUTH")
    assert south["totals"]["demand_seconds"] == 20 * DAY
    south_categories = by_code(south["by_category"])
    assert south_categories["POWER"]["demand_seconds"] == 0
    assert south_categories["LIFT"]["demand_share_percent"] == 100.0
    limited = seasonal_demand_report(store, START, END, limit=1)
    assert [row["category_code"] for row in limited["by_category"]] == ["POWER"]
    assert limited["totals"]["demand_seconds"] == 80 * DAY
    single = category_seasonal_demand(store, "LIFT", START, END)
    assert single["category"]["category_code"] == "LIFT"
    assert single["category"]["rank"] == 2
    assert single["category"]["demand_share_percent"] == 25.0
    assert single["totals"]["demand_seconds"] == 80 * DAY
    quiet = category_seasonal_demand(store, "EMPTY", START, END)
    assert quiet["category"]["seasonal_strength"] == "no_demand"
    with raises_code(NotFoundError, "category_not_found"):
        category_seasonal_demand(store, "NOPE", START, END)
    with raises_code(NotFoundError, "depot_not_found"):
        seasonal_demand_report(store, START, END, depot_code="NOPE")


def test_partial_window_clipping_and_coverage(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    power = insert_category(store, "POWER")
    customer = insert_customer(store, "CUST-1")
    gen = insert_asset(store, "GEN-1", north, power)
    # Straddles the window start and the January/February boundary.
    insert_reservation(
        store,
        customer,
        [(gen, 10000)],
        starts_at="2026-01-30T12:00:00Z",
        ends_at="2026-02-02T12:00:00Z",
        quoted_cents=30000,
    )
    report = seasonal_demand_report(store, "2026-01-31T00:00:00Z", "2026-02-03T00:00:00Z")
    assert [row["label"] for row in report["monthly_series"]] == ["2026-01", "2026-02"]
    months = by_name(report["months"])
    assert months["January"]["exposure_seconds"] == DAY
    assert months["January"]["demand_seconds"] == DAY
    assert months["February"]["exposure_seconds"] == 2 * DAY
    # 1 Feb 00:00 to 2 Feb 12:00 is a day and a half of demand.
    assert months["February"]["demand_seconds"] == 3 * DAY // 2
    assert months["March"]["exposure_seconds"] == 0
    assert months["March"]["demand_index"] is None
    assert months["January"]["years_observed"] == 1
    assert months["March"]["years_observed"] == 0
    # Three exposed days cannot prove a seasonal swing.
    assert report["totals"]["complete_year"] is False
    assert report["totals"]["seasonal_strength"] == "insufficient_coverage"
    assert report["totals"]["year_over_year_comparisons"] == 0


def test_flat_demand_band_and_ratio(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    power = insert_category(store, "POWER")
    customer = insert_customer(store, "CUST-1")
    gen = insert_asset(store, "GEN-1", north, power)
    # Five demand days in every month of 2026: near-flat profile.
    for month in range(1, 13):
        insert_reservation(
            store,
            customer,
            [(gen, 10000)],
            starts_at=f"2026-{month:02d}-01T00:00:00Z",
            ends_at=f"2026-{month:02d}-06T00:00:00Z",
            quoted_cents=50000,
        )
    report = seasonal_demand_report(store, "2026-01-01T00:00:00Z", "2027-01-01T00:00:00Z")
    assert report["totals"]["demand_seconds"] == 60 * DAY
    # February's daily rate (5/28) peaks; 31-day months trough at 5/31.
    assert report["peak_month"] == "February"
    assert report["trough_month"] == "January"
    # Indices: Feb (5/28)/(60/365)*100 = 108.63, Jan 98.12.
    assert report["totals"]["amplitude_index_points"] == 10.51
    assert report["totals"]["peak_to_trough_ratio"] == 1.11
    assert report["totals"]["seasonal_strength"] == "flat"
    assert report["totals"]["top_three_month_share_percent"] == 25.0


def test_offset_equivalence_and_read_only(store: Store) -> None:
    seed_world(store)
    before = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert before is not None
    plain = seasonal_demand_report(store, START, END)
    equivalent = seasonal_demand_report(
        store, "2025-01-01T02:00:00+02:00", "2027-01-01T02:00:00+02:00"
    )
    assert equivalent == plain
    as_datetimes = seasonal_demand_report(
        store, datetime(2025, 1, 1, tzinfo=UTC), datetime(2027, 1, 1, tzinfo=UTC)
    )
    assert as_datetimes == plain
    after = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert after is not None
    assert after["n"] == before["n"]


def test_empty_store_and_rows(store: Store) -> None:
    report = seasonal_demand_report(store, START, END)
    assert report["totals"]["demand_seconds"] == 0
    assert report["totals"]["seasonal_strength"] == "no_demand"
    assert report["peak_month"] is None
    assert report["by_category"] == []
    assert seasonal_demand_rows(report) == []
    seed_world(store)
    rows = seasonal_demand_rows(seasonal_demand_report(store, START, END))
    assert len(rows) == 36
    january = next(row for row in rows if row["category_code"] == "POWER" and row["month"] == 1)
    assert january["name"] == "January"
    assert january["years_observed"] == 2
    assert january["demand_seconds"] == 30 * DAY
    assert january["demand_index"] == 588.71
    assert sum(row["demand_seconds"] for row in rows) == 80 * DAY
    with raises_code(ValidationError, "bad_report"):
        seasonal_demand_rows({"by_category": []} | {"by_category": [{"months": []}]})
    with raises_code(ValidationError, "bad_report"):
        seasonal_demand_rows({})


@pytest.mark.parametrize(
    ("starts", "ends", "code"),
    [
        (END, START, "bad_window"),
        (START, START, "bad_window"),
        ("2025-01-01T00:00:00.500Z", END, "bad_time"),
        ("2025-01-01T00:00:00", END, "bad_time"),
        (START, "not-a-time", "bad_time"),
        ("2025-01-01T00:00:00Z", "2036-01-01T00:00:00Z", "bad_window"),
    ],
)
def test_validation_matrix(store: Store, starts: str, ends: str, code: str) -> None:
    with raises_code(ValidationError, code):
        seasonal_demand_report(store, starts, ends)
    with raises_code(ValidationError, "bad_time"):
        seasonal_demand_report(store, datetime(2025, 1, 1), END)

    class OffsetLess(tzinfo):
        def utcoffset(self, dt: datetime | None) -> timedelta | None:
            return None

        def tzname(self, dt: datetime | None) -> str | None:
            return None

        def dst(self, dt: datetime | None) -> timedelta | None:
            return None

    with raises_code(ValidationError, "bad_time"):
        seasonal_demand_report(store, datetime(2025, 1, 1, tzinfo=OffsetLess()), END)
    with raises_code(NotFoundError, "category_not_found"):
        seasonal_demand_report(store, START, END, category_code="NOPE")
    for bad_limit in (0, 1001, True):
        with raises_code(ValidationError, "bad_int"):
            seasonal_demand_report(store, START, END, limit=bad_limit)  # type: ignore[arg-type]
    with raises_code(ValidationError, "bad_int"):
        seasonal_demand_report(store, START, END, limit=10**5000)
