"""Demand forecast: exact weekly demand, moving average, trend and risk.

History is seeded as raw reservation rows so every weekly figure can be
computed by hand. The anchor week starts Monday 2026-03-02; with four
trailing weeks the history weeks start 2026-02-02, 02-09, 02-16 and
02-23, and the forecast horizon starts 2026-03-02.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from conftest import insert_asset, insert_category, insert_customer, insert_depot
from kitward import forecast
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

UTC = timezone.utc
AS_OF = datetime(2026, 3, 4, 12, 0, tzinfo=UTC)  # Wednesday of horizon week


def _reservation(
    store: Store,
    customer_id: int,
    asset_ids: list[int],
    starts_at: str,
    ends_at: str,
    *,
    status: str = "confirmed",
) -> None:
    cursor = store.connection.execute(
        "INSERT INTO reservations(customer_id, starts_at, ends_at, status, created_at) "
        "VALUES (?, ?, ?, ?, '2026-01-01T00:00:00Z')",
        (customer_id, starts_at, ends_at, status),
    )
    reservation_id = int(cursor.lastrowid or 0)
    for asset_id in asset_ids:
        store.connection.execute(
            "INSERT INTO reservation_lines(reservation_id, asset_id, daily_rate_cents, "
            "deposit_cents) VALUES (?, ?, 10000, 50000)",
            (reservation_id, asset_id),
        )


def _seed(store: Store) -> None:
    """Three categories with hand-computable demand.

    POWER (fleet 3 rentable: 2 available, 1 maintenance, 1 retired):
    weekly average assets demanded 1, 2, 1.5, 0.
    LIFT (fleet 1): weekly averages 0, 1, 1, 1.
    PUMP (fleet 2): weekly average 1.75 every week.
    EMPTY: no assets, no demand.
    """
    depot = insert_depot(store, "NORTH")
    power = insert_category(store, "POWER")
    lift = insert_category(store, "LIFT")
    pump = insert_category(store, "PUMP")
    insert_category(store, "EMPTY")
    customer = insert_customer(store, "CUST-1")
    gen1 = insert_asset(store, "GEN-1", depot, power)
    gen2 = insert_asset(store, "GEN-2", depot, power)
    insert_asset(store, "GEN-3", depot, power, status="maintenance")
    insert_asset(store, "GEN-OLD", depot, power, status="retired")
    lift1 = insert_asset(store, "LIFT-1", depot, lift)
    pump1 = insert_asset(store, "PUMP-1", depot, pump)
    pump2 = insert_asset(store, "PUMP-2", depot, pump)

    with store.transaction():
        # POWER week 1: one asset all week -> 7 asset-days, average 1.
        _reservation(store, customer, [gen1], "2026-02-02T00:00:00Z", "2026-02-09T00:00:00Z")
        # POWER week 2: two assets all week -> 14 asset-days, average 2.
        _reservation(store, customer, [gen1, gen2], "2026-02-09T00:00:00Z", "2026-02-16T00:00:00Z")
        # POWER week 3: one asset all week, one for 3.5 days -> 10.5, average 1.5.
        _reservation(store, customer, [gen1], "2026-02-16T00:00:00Z", "2026-02-23T00:00:00Z")
        _reservation(store, customer, [gen2], "2026-02-16T00:00:00Z", "2026-02-19T12:00:00Z")
        # POWER week 4: no confirmed demand. Draft, cancelled and expired
        # lines covering the week must not count.
        for status in ("draft", "cancelled", "expired"):
            _reservation(
                store,
                customer,
                [gen1],
                "2026-02-23T00:00:00Z",
                "2026-03-02T00:00:00Z",
                status=status,
            )
        # LIFT: nothing in week 1, then the single asset out all week.
        for start, end in (
            ("2026-02-09T00:00:00Z", "2026-02-16T00:00:00Z"),
            ("2026-02-16T00:00:00Z", "2026-02-23T00:00:00Z"),
            ("2026-02-23T00:00:00Z", "2026-03-02T00:00:00Z"),
        ):
            _reservation(store, customer, [lift1], start, end)
        # PUMP: one asset all week plus one for 5.25 days, every week:
        # 12.25 asset-days, average 1.75.
        for monday, sunday in (
            ("2026-02-02", "2026-02-07"),
            ("2026-02-09", "2026-02-14"),
            ("2026-02-16", "2026-02-21"),
            ("2026-02-23", "2026-02-28"),
        ):
            next_monday = {
                "2026-02-02": "2026-02-09",
                "2026-02-09": "2026-02-16",
                "2026-02-16": "2026-02-23",
                "2026-02-23": "2026-03-02",
            }[monday]
            _reservation(
                store, customer, [pump1], f"{monday}T00:00:00Z", f"{next_monday}T00:00:00Z"
            )
            _reservation(store, customer, [pump2], f"{monday}T00:00:00Z", f"{sunday}T06:00:00Z")


def _category(report: dict[str, object], code: str) -> dict[str, object]:
    categories = report["categories"]
    assert isinstance(categories, list)
    for entry in categories:
        if entry["category_code"] == code:
            return entry
    raise AssertionError(f"category {code} missing")


def test_weekly_history_moving_average_and_trend(store: Store) -> None:
    _seed(store)
    report = forecast.demand_forecast(store, as_of=AS_OF, trailing_weeks=4, horizon_weeks=4)
    assert report["as_of"] == "2026-03-04T12:00:00Z"
    assert report["history_start"] == "2026-02-02T00:00:00Z"
    assert report["horizon_start"] == "2026-03-02T00:00:00Z"
    assert [entry["category_code"] for entry in report["categories"]] == [
        "EMPTY",
        "LIFT",
        "POWER",
        "PUMP",
    ]

    power = _category(report, "POWER")
    assert power["fleet_size"] == 3
    assert power["available_assets"] == 2
    assert power["maintenance_assets"] == 1
    assert power["retired_assets"] == 1
    assert power["lost_assets"] == 0
    assert power["history"] == [
        {
            "week_start": "2026-02-02T00:00:00Z",
            "week_end": "2026-02-09T00:00:00Z",
            "reservation_lines": 1,
            "asset_days": 7.0,
            "average_assets_demanded": 1.0,
        },
        {
            "week_start": "2026-02-09T00:00:00Z",
            "week_end": "2026-02-16T00:00:00Z",
            "reservation_lines": 2,
            "asset_days": 14.0,
            "average_assets_demanded": 2.0,
        },
        {
            "week_start": "2026-02-16T00:00:00Z",
            "week_end": "2026-02-23T00:00:00Z",
            "reservation_lines": 2,
            "asset_days": 10.5,
            "average_assets_demanded": 1.5,
        },
        {
            "week_start": "2026-02-23T00:00:00Z",
            "week_end": "2026-03-02T00:00:00Z",
            "reservation_lines": 0,
            "asset_days": 0.0,
            "average_assets_demanded": 0.0,
        },
    ]
    # Mean of 1, 2, 1.5, 0 is 1.125; least-squares slope is -0.35/week.
    assert power["moving_average_assets"] == 1.125
    assert power["trend_assets_per_week"] == -0.35
    assert power["historical_peak_assets"] == 2.0
    # Baseline plus trend per forecast week, floored at zero.
    assert [week["forecast_average_assets"] for week in power["forecast"]] == [
        0.775,
        0.425,
        0.075,
        0.0,
    ]
    assert [week["week_start"] for week in power["forecast"]] == [
        "2026-03-02T00:00:00Z",
        "2026-03-09T00:00:00Z",
        "2026-03-16T00:00:00Z",
        "2026-03-23T00:00:00Z",
    ]
    assert power["forecast_peak_assets"] == 0.775
    assert power["shortfall_assets"] == 0.0
    assert power["forecast_fleet_percent"] == 25.83
    assert power["shortage_risk"] == "ok"


def test_shortage_and_tight_risk_against_fleet(store: Store) -> None:
    _seed(store)
    report = forecast.demand_forecast(store, as_of=AS_OF, trailing_weeks=4, horizon_weeks=2)

    lift = _category(report, "LIFT")
    # Mean of 0, 1, 1, 1 is 0.75; slope is 0.3/week, so the forecast
    # weeks expect 1.05 and 1.35 average assets from a fleet of one.
    assert lift["moving_average_assets"] == 0.75
    assert lift["trend_assets_per_week"] == 0.3
    assert [week["forecast_average_assets"] for week in lift["forecast"]] == [1.05, 1.35]
    assert lift["forecast_peak_assets"] == 1.35
    assert lift["shortfall_assets"] == 0.35
    assert lift["forecast_fleet_percent"] == 135.0
    assert lift["shortage_risk"] == "shortage"

    pump = _category(report, "PUMP")
    # Constant 1.75 against a fleet of two is 87.5 percent: tight.
    assert pump["moving_average_assets"] == 1.75
    assert pump["trend_assets_per_week"] == 0.0
    assert pump["forecast_peak_assets"] == 1.75
    assert pump["shortfall_assets"] == 0.0
    assert pump["forecast_fleet_percent"] == 87.5
    assert pump["shortage_risk"] == "tight"

    empty = _category(report, "EMPTY")
    assert empty["fleet_size"] == 0
    assert empty["moving_average_assets"] == 0.0
    assert empty["forecast_peak_assets"] == 0.0
    assert empty["forecast_fleet_percent"] is None
    assert empty["shortage_risk"] == "ok"
    assert all(week["reservation_lines"] == 0 for week in empty["history"])


def test_hire_spanning_weeks_is_clipped_and_touching_weeks_excluded(store: Store) -> None:
    depot = insert_depot(store, "NORTH")
    power = insert_category(store, "POWER")
    customer = insert_customer(store, "CUST-1")
    gen1 = insert_asset(store, "GEN-1", depot, power)
    with store.transaction():
        # Sunday to Tuesday across the 2026-02-23 boundary: one clipped
        # asset-day in each of the two trailing weeks.
        _reservation(store, customer, [gen1], "2026-02-22T00:00:00Z", "2026-02-24T00:00:00Z")
        # Ends exactly at the history start and starts exactly at the
        # horizon start: outside the half-open history window.
        _reservation(store, customer, [gen1], "2026-02-09T00:00:00Z", "2026-02-16T00:00:00Z")
        _reservation(store, customer, [gen1], "2026-03-02T00:00:00Z", "2026-03-09T00:00:00Z")
        # Fulfilled hires count, like confirmed ones.
        _reservation(
            store,
            customer,
            [gen1],
            "2026-02-23T00:00:00Z",
            "2026-02-24T00:00:00Z",
            status="fulfilled",
        )

    report = forecast.demand_forecast(store, as_of=AS_OF, trailing_weeks=2, horizon_weeks=1)
    power_report = _category(report, "POWER")
    assert [
        (week["reservation_lines"], week["asset_days"]) for week in power_report["history"]
    ] == [(1, 1.0), (2, 2.0)]
    # Weekly averages 1/7 and 2/7: mean 3/14, slope 1/7 per week.
    assert power_report["moving_average_assets"] == 0.2143
    assert power_report["trend_assets_per_week"] == 0.1429
    assert power_report["forecast"][0]["forecast_average_assets"] == 0.3571


def test_single_trailing_week_has_no_trend(store: Store) -> None:
    _seed(store)
    report = forecast.demand_forecast(
        store, as_of="2026-03-04T14:00:00+02:00", trailing_weeks=1, horizon_weeks=3
    )
    assert report["as_of"] == "2026-03-04T12:00:00Z"
    lift = _category(report, "LIFT")
    assert lift["moving_average_assets"] == 1.0
    assert lift["trend_assets_per_week"] == 0.0
    assert [week["forecast_average_assets"] for week in lift["forecast"]] == [1.0, 1.0, 1.0]
    assert lift["shortage_risk"] == "tight"


def test_category_filter_and_unknown_category(store: Store) -> None:
    _seed(store)
    report = forecast.demand_forecast(
        store, as_of=AS_OF, trailing_weeks=4, horizon_weeks=1, category_code="LIFT"
    )
    assert [entry["category_code"] for entry in report["categories"]] == ["LIFT"]
    with pytest.raises(NotFoundError) as caught:
        forecast.demand_forecast(store, as_of=AS_OF, category_code="NOPE")
    assert caught.value.code == "category_not_found"
    assert caught.value.exit_status == 1


@pytest.mark.parametrize(
    "kwargs",
    [
        {"trailing_weeks": 0},
        {"trailing_weeks": 53},
        {"trailing_weeks": True},
        {"horizon_weeks": 0},
        {"horizon_weeks": 27},
        {"horizon_weeks": 2.5},
    ],
)
def test_week_counts_are_validated(store: Store, kwargs: dict[str, object]) -> None:
    with pytest.raises(ValidationError) as caught:
        forecast.demand_forecast(store, as_of=AS_OF, **kwargs)  # type: ignore[arg-type]
    assert caught.value.code == "bad_int"
    assert caught.value.exit_status == 2


@pytest.mark.parametrize(
    "as_of",
    [datetime(2026, 3, 4, 12, 0), "2026-03-04 12:00", "not a time", 20260304],
)
def test_as_of_must_be_an_aware_instant(store: Store, as_of: object) -> None:
    with pytest.raises(ValidationError) as caught:
        forecast.demand_forecast(store, as_of=as_of)  # type: ignore[arg-type]
    assert caught.value.code == "bad_time"
    assert caught.value.exit_status == 2


def test_forecast_is_read_only(store: Store) -> None:
    _seed(store)
    before = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    forecast.demand_forecast(store, as_of=AS_OF, trailing_weeks=4, horizon_weeks=4)
    after = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert before == after == {"n": 0}
