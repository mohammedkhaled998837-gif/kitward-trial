"""Daily demand forecast: weekday effects, Holt smoothing, backtest.

History is seeded as raw reservation rows so every figure can be
computed by hand. The anchor is Monday 2026-01-19; with fourteen
history days the history runs Monday 2026-01-05 to Sunday 2026-01-18
and the seven-day horizon runs 2026-01-19 to 2026-01-25.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone, tzinfo

import pytest

from conftest import insert_asset, insert_category, insert_customer, insert_depot, raises_code
from kitward import demand_forecast
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

UTC = timezone.utc
AS_OF = datetime(2026, 1, 19, 9, 0, tzinfo=UTC)  # Monday of the horizon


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
    """POWER rents two assets Mon-Fri and none at weekends; LIFT one daily.

    POWER (fleet 3 rentable: 2 available, 1 maintenance, 1 retired):
    daily demand 2 on weekdays, 0 at weekends, both history weeks.
    Overall mean 20/14 = 10/7; weekday effect +4/7, weekend -10/7;
    the deseasonalised series is constant 10/7, so Holt holds level
    10/7 and trend 0 and the forecast repeats the pattern exactly.
    One POWER asset is already committed Mon-Wed of the horizon.
    LIFT (fleet 1): demand 1 every day, no weekday effect, forecast
    1 daily against a fleet of 1, which is tight. EMPTY: nothing.
    """
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    lift = insert_category(store, "LIFT")
    insert_category(store, "EMPTY")
    customer = insert_customer(store, "CUST-1")
    gen1 = insert_asset(store, "GEN-1", north, power)
    gen2 = insert_asset(store, "GEN-2", north, power)
    insert_asset(store, "GEN-3", south, power, status="maintenance")
    insert_asset(store, "GEN-OLD", north, power, status="retired")
    lift1 = insert_asset(store, "LIFT-1", north, lift)

    with store.transaction():
        for monday in ("2026-01-05", "2026-01-12"):
            saturday = "2026-01-10" if monday == "2026-01-05" else "2026-01-17"
            _reservation(
                store, customer, [gen1, gen2], f"{monday}T00:00:00Z", f"{saturday}T00:00:00Z"
            )
        # Draft and cancelled weekend hires must not create demand.
        _reservation(
            store,
            customer,
            [gen1],
            "2026-01-10T00:00:00Z",
            "2026-01-12T00:00:00Z",
            status="draft",
        )
        _reservation(
            store,
            customer,
            [gen2],
            "2026-01-17T00:00:00Z",
            "2026-01-19T00:00:00Z",
            status="cancelled",
        )
        _reservation(store, customer, [lift1], "2026-01-05T00:00:00Z", "2026-01-19T00:00:00Z")
        # Committed horizon demand: one POWER asset Monday to Wednesday.
        _reservation(store, customer, [gen1], "2026-01-19T00:00:00Z", "2026-01-22T00:00:00Z")


def _report(store: Store, **kwargs: object) -> dict:
    return demand_forecast.demand_forecast_report(
        store,
        as_of=AS_OF,
        history_days=14,
        horizon_days=7,
        **kwargs,  # type: ignore[arg-type]
    )


def _entry(report: dict, code: str) -> dict:
    return next(entry for entry in report["categories"] if entry["category_code"] == code)


def test_weekday_pattern_forecast_exact(store: Store) -> None:
    _seed(store)
    report = _report(store)
    assert report["history_start"] == "2026-01-05T00:00:00Z"
    assert report["horizon_start"] == "2026-01-19T00:00:00Z"
    assert [entry["category_code"] for entry in report["categories"]] == [
        "POWER",
        "LIFT",
        "EMPTY",
    ]

    power = _entry(report, "POWER")
    assert power["rank"] == 1
    assert power["fleet_size"] == 3
    assert power["retired_assets"] == 1
    assert power["history_asset_days"] == 20.0
    assert power["history_daily_average"] == 1.4286
    effects = {row["weekday"]: row["effect_asset_days"] for row in power["weekday_effects"]}
    assert effects == {
        "Monday": 0.5714,
        "Tuesday": 0.5714,
        "Wednesday": 0.5714,
        "Thursday": 0.5714,
        "Friday": 0.5714,
        "Saturday": -1.4286,
        "Sunday": -1.4286,
    }
    assert power["level_asset_days"] == 1.4286
    assert power["trend_asset_days_per_day"] == 0.0
    assert power["residual_mae_asset_days"] == 0.0
    assert power["residual_bias_asset_days"] == 0.0
    assert power["residual_rmse_asset_days"] == 0.0
    assert power["backtest"] == {
        "days": 7,
        "mae_asset_days": 0.0,
        "mape_percent": 0.0,
        "bias_asset_days": 0.0,
    }
    assert [day["forecast_asset_days"] for day in power["forecast"]] == [
        2.0,
        2.0,
        2.0,
        2.0,
        2.0,
        0.0,
        0.0,
    ]
    assert [day["committed_asset_days"] for day in power["forecast"]] == [
        1.0,
        1.0,
        1.0,
        0.0,
        0.0,
        0.0,
        0.0,
    ]
    assert [day["unbooked_asset_days"] for day in power["forecast"]] == [
        1.0,
        1.0,
        1.0,
        2.0,
        2.0,
        0.0,
        0.0,
    ]
    assert power["forecast"][0]["date"] == "2026-01-19T00:00:00Z"
    assert power["forecast"][0]["weekday"] == "Monday"
    assert power["forecast_total_asset_days"] == 10.0
    assert power["forecast_daily_average"] == 1.4286
    assert power["forecast_peak_asset_days"] == 2.0
    assert power["committed_total_asset_days"] == 3.0
    assert power["unbooked_total_asset_days"] == 7.0
    assert power["committed_share_percent"] == 30.0
    assert power["shortfall_asset_days"] == 0.0
    assert power["forecast_fleet_percent"] == 66.67
    assert power["days_over_fleet"] == 0
    assert power["shortage_risk"] == "ok"

    lift = _entry(report, "LIFT")
    assert lift["history_asset_days"] == 14.0
    assert all(row["effect_asset_days"] == 0.0 for row in lift["weekday_effects"])
    assert [day["forecast_asset_days"] for day in lift["forecast"]] == [1.0] * 7
    assert lift["forecast_fleet_percent"] == 100.0
    assert lift["shortage_risk"] == "tight"
    assert lift["committed_share_percent"] == 0.0

    empty = _entry(report, "EMPTY")
    assert empty["forecast_total_asset_days"] == 0.0
    assert empty["committed_share_percent"] is None
    assert empty["forecast_fleet_percent"] is None
    assert empty["backtest"]["mape_percent"] is None
    assert empty["shortage_risk"] == "ok"

    assert report["totals"] == {
        "categories": 3,
        "fleet_size": 4,
        "history_asset_days": 34.0,
        "forecast_total_asset_days": 17.0,
        "forecast_peak_asset_days": 3.0,
        "committed_total_asset_days": 3.0,
        "unbooked_total_asset_days": 14.0,
        "shortage_categories": 0,
        "tight_categories": 1,
        "committed_share_percent": 17.65,
    }


def test_trend_and_backtest_exact(store: Store) -> None:
    """Demand doubles in week two; alpha 100, beta 0 keeps it exact.

    Each weekday sees 1 then 2, so every weekday mean equals the
    overall mean 1.5 and all effects are zero. The initial trend is
    (2 - 1) / 13 = 1/13; with beta 0 it never moves, and with alpha
    100 the final level is the last day, 2. Forecast day h is
    2 + h/13. The backtest fits the constant first week, forecasts 1
    against an actual 2 every day: MAE 1, MAPE 50, bias +1.
    """
    depot = insert_depot(store, "NORTH")
    power = insert_category(store, "POWER")
    customer = insert_customer(store, "CUST-1")
    gen1 = insert_asset(store, "GEN-1", depot, power)
    gen2 = insert_asset(store, "GEN-2", depot, power)
    insert_asset(store, "GEN-3", depot, power)
    with store.transaction():
        _reservation(store, customer, [gen1], "2026-01-05T00:00:00Z", "2026-01-12T00:00:00Z")
        _reservation(store, customer, [gen1, gen2], "2026-01-12T00:00:00Z", "2026-01-19T00:00:00Z")

    report = _report(store, alpha_percent=100, beta_percent=0)
    power_entry = _entry(report, "POWER")
    assert power_entry["level_asset_days"] == 2.0
    assert power_entry["trend_asset_days_per_day"] == 0.0769
    assert [day["forecast_asset_days"] for day in power_entry["forecast"]] == [
        2.0769,
        2.1538,
        2.2308,
        2.3077,
        2.3846,
        2.4615,
        2.5385,
    ]
    assert power_entry["forecast_total_asset_days"] == 16.1538
    assert power_entry["backtest"] == {
        "days": 7,
        "mae_asset_days": 1.0,
        "mape_percent": 50.0,
        "bias_asset_days": 1.0,
    }
    # One-step residuals: twelve days over-forecast by the 1/13 trend
    # and the step day under-forecasts by 12/13, so MAE is 24/169
    # and bias cancels to zero.
    assert power_entry["residual_mae_asset_days"] == 0.142
    assert power_entry["residual_bias_asset_days"] == 0.0
    first = power_entry["forecast"][0]
    assert first["lower_asset_days"] == 1.9349
    assert first["upper_asset_days"] == 2.2189


def test_depot_filter_limit_single_and_rows(store: Store) -> None:
    _seed(store)
    south = _report(store, depot_code="SOUTH")
    power = _entry(south, "POWER")
    # Only the maintenance asset is homed SOUTH; it never rents, so
    # demand and forecast are zero against a fleet of one.
    assert power["fleet_size"] == 1
    assert power["history_asset_days"] == 0.0
    assert power["forecast_total_asset_days"] == 0.0
    assert south["totals"]["fleet_size"] == 1

    limited = _report(store, limit=1)
    assert [entry["category_code"] for entry in limited["categories"]] == ["POWER"]
    assert limited["totals"]["categories"] == 3
    assert limited["totals"]["forecast_total_asset_days"] == 17.0

    single = demand_forecast.category_demand_forecast(
        store, "LIFT", as_of=AS_OF, history_days=14, horizon_days=7
    )
    assert single["category_code"] == "LIFT"
    assert single["rank"] == 2

    rows = demand_forecast.demand_forecast_rows(_report(store))
    assert len(rows) == 21
    assert rows[0] == {
        "category_code": "POWER",
        "rank": 1,
        "fleet_size": 3,
        "shortage_risk": "ok",
        "date": "2026-01-19T00:00:00Z",
        "weekday": "Monday",
        "forecast_asset_days": 2.0,
        "lower_asset_days": 2.0,
        "upper_asset_days": 2.0,
        "committed_asset_days": 1.0,
        "unbooked_asset_days": 1.0,
    }
    with raises_code(ValidationError, "bad_report"):
        demand_forecast.demand_forecast_rows({"categories": [{"category_code": "POWER"}]})
    with raises_code(ValidationError, "bad_report"):
        demand_forecast.demand_forecast_rows({})


def test_shortage_without_rentable_fleet(store: Store) -> None:
    depot = insert_depot(store, "NORTH")
    power = insert_category(store, "POWER")
    customer = insert_customer(store, "CUST-1")
    old = insert_asset(store, "GEN-OLD", depot, power, status="retired")
    with store.transaction():
        _reservation(store, customer, [old], "2026-01-05T00:00:00Z", "2026-01-19T00:00:00Z")
    power_entry = _entry(_report(store), "POWER")
    assert power_entry["fleet_size"] == 0
    assert power_entry["forecast_peak_asset_days"] == 1.0
    assert power_entry["shortfall_asset_days"] == 1.0
    assert power_entry["forecast_fleet_percent"] is None
    assert power_entry["days_over_fleet"] == 7
    assert power_entry["shortage_risk"] == "shortage"


def test_empty_store_and_read_only(store: Store) -> None:
    _seed(store)
    before = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    _report(store)
    after = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert before is not None and after is not None
    assert before["n"] == after["n"]


def test_offset_equivalence_and_bad_instants(store: Store) -> None:
    _seed(store)
    by_offset = demand_forecast.demand_forecast_report(
        store, as_of="2026-01-19T11:00:00+02:00", history_days=14, horizon_days=7
    )
    assert by_offset["totals"] == _report(store)["totals"]
    assert by_offset["horizon_start"] == "2026-01-19T00:00:00Z"

    class _NoOffset(tzinfo):
        def utcoffset(self, dt: datetime | None) -> timedelta | None:
            return None

        def tzname(self, dt: datetime | None) -> str | None:
            return None

        def dst(self, dt: datetime | None) -> timedelta | None:
            return None

    for bad in (
        "2026-01-19T09:00:00.500Z",
        "2026-01-19T09:00:00",
        datetime(2026, 1, 19, 9, 0),
        datetime(2026, 1, 19, 9, 0, tzinfo=_NoOffset()),
        datetime(2026, 1, 19, 9, 0, 0, 500, tzinfo=UTC),
    ):
        with raises_code(ValidationError, "bad_time"):
            demand_forecast.demand_forecast_report(store, as_of=bad)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"history_days": 13},
        {"history_days": 366},
        {"history_days": 10**5000},
        {"horizon_days": 0},
        {"horizon_days": 61},
        {"alpha_percent": 0},
        {"alpha_percent": 101},
        {"beta_percent": -1},
        {"beta_percent": 10**5000},
        {"limit": 0},
        {"limit": True},
    ],
)
def test_validation_matrix(store: Store, kwargs: dict) -> None:
    with raises_code(ValidationError, "bad_int"):
        demand_forecast.demand_forecast_report(store, as_of=AS_OF, **kwargs)


def test_unknown_filters(store: Store) -> None:
    _seed(store)
    with raises_code(NotFoundError, "category_not_found"):
        _report(store, category_code="NOPE")
    with raises_code(NotFoundError, "depot_not_found"):
        _report(store, depot_code="NOPE")
    with raises_code(NotFoundError, "category_not_found"):
        demand_forecast.category_demand_forecast(store, "NOPE", as_of=AS_OF)
