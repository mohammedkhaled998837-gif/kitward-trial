"""Per-category entry shaping for the daily demand forecast.

The report module (:mod:`kitward.demand_forecast`) validates the
window, loads clipped demand seconds and the fleet, ranks categories
and totals the fleet. This module shapes one category: it fits the
weekday effects and Holt smoothing from
:mod:`kitward.demand_forecast_model`, backtests the same method on
the last seven history days, judges shortage risk against the
rentable fleet, and returns the presented entry beside the exact
figures the report ranks and totals from.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward.demand_forecast_model import DAY as _DAY
from kitward.demand_forecast_model import WEEKDAY_NAMES as _WEEKDAY_NAMES
from kitward.demand_forecast_model import fit as _fit
from kitward.demand_forecast_model import forecast_days as _forecast_days
from kitward.demand_forecast_model import percent as _percent
from kitward.demand_forecast_model import rounded as _rounded
from kitward.timeparse import format_instant

_TIGHT_SHARE = Fraction(85, 100)


def category_entry(
    category: Mapping[str, Any],
    *,
    series: list[Fraction],
    committed: list[Fraction],
    history_weekdays: list[int],
    alpha: Fraction,
    beta: Fraction,
    horizon_start: datetime,
    history: int,
    horizon: int,
    statuses: dict[str, int],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """One category's presented entry and its exact ranking figures."""
    effects, level, trend, residuals = _fit(series, history_weekdays, alpha, beta)
    forecast = _forecast_days(effects, level, trend, horizon_start, horizon)
    mae = sum((abs(error) for error in residuals), Fraction(0)) / len(residuals)
    bias = sum(residuals, Fraction(0)) / len(residuals)
    rmse = float(sum((error * error for error in residuals), Fraction(0)) / len(residuals)) ** 0.5

    # Backtest: refit without the last seven days, forecast them.
    back_effects, back_level, back_trend, _ = _fit(series[:-7], history_weekdays[:-7], alpha, beta)
    back_forecast = _forecast_days(
        back_effects, back_level, back_trend, horizon_start - 7 * _DAY, 7
    )
    back_errors = [
        actual - predicted for actual, predicted in zip(series[-7:], back_forecast, strict=True)
    ]
    back_mae = sum((abs(error) for error in back_errors), Fraction(0)) / 7
    back_bias = sum(back_errors, Fraction(0)) / 7
    scored = [
        abs(error) / actual
        for error, actual in zip(back_errors, series[-7:], strict=True)
        if actual > 0
    ]
    back_mape = _rounded(sum(scored, Fraction(0)) / len(scored) * 100, "0.01") if scored else None

    fleet_size = statuses.get("available", 0) + statuses.get("maintenance", 0)
    peak = max(forecast)
    forecast_total = sum(forecast, Fraction(0))
    committed_total = sum(committed, Fraction(0))
    unbooked = [
        max(Fraction(0), day - booked) for day, booked in zip(forecast, committed, strict=True)
    ]
    if peak > fleet_size:
        risk = "shortage"
    elif fleet_size > 0 and peak >= _TIGHT_SHARE * fleet_size:
        risk = "tight"
    else:
        risk = "ok"
    entry = {
        "category_code": category["code"],
        "category_name": category["name"],
        "fleet_size": fleet_size,
        "available_assets": statuses.get("available", 0),
        "maintenance_assets": statuses.get("maintenance", 0),
        "retired_assets": statuses.get("retired", 0),
        "lost_assets": statuses.get("lost", 0),
        "history_asset_days": _rounded(sum(series, Fraction(0))),
        "history_daily_average": _rounded(sum(series, Fraction(0)) / history),
        "weekday_effects": [
            {"weekday": _WEEKDAY_NAMES[day], "effect_asset_days": _rounded(effects[day])}
            for day in range(7)
        ],
        "level_asset_days": _rounded(level),
        "trend_asset_days_per_day": _rounded(trend),
        "residual_mae_asset_days": _rounded(mae),
        "residual_bias_asset_days": _rounded(bias),
        "residual_rmse_asset_days": round(rmse, 4),
        "backtest": {
            "days": 7,
            "mae_asset_days": _rounded(back_mae),
            "mape_percent": back_mape,
            "bias_asset_days": _rounded(back_bias),
        },
        "forecast": [
            {
                "date": format_instant(horizon_start + index * _DAY),
                "weekday": _WEEKDAY_NAMES[(horizon_start + index * _DAY).weekday()],
                "forecast_asset_days": _rounded(forecast[index]),
                "lower_asset_days": _rounded(max(Fraction(0), forecast[index] - mae)),
                "upper_asset_days": _rounded(forecast[index] + mae),
                "committed_asset_days": _rounded(committed[index]),
                "unbooked_asset_days": _rounded(unbooked[index]),
            }
            for index in range(horizon)
        ],
        "forecast_total_asset_days": _rounded(forecast_total),
        "forecast_daily_average": _rounded(forecast_total / horizon),
        "forecast_peak_asset_days": _rounded(peak),
        "committed_total_asset_days": _rounded(committed_total),
        "unbooked_total_asset_days": _rounded(sum(unbooked, Fraction(0))),
        "committed_share_percent": _percent(committed_total, forecast_total),
        "shortfall_asset_days": _rounded(max(Fraction(0), peak - fleet_size)),
        "forecast_fleet_percent": _percent(peak, Fraction(fleet_size)),
        "days_over_fleet": sum(1 for day in forecast if day > fleet_size),
        "shortage_risk": risk,
    }
    exact = {
        "peak": peak,
        "forecast": forecast,
        "committed": committed,
        "unbooked": unbooked,
        "history_total": sum(series, Fraction(0)),
        "fleet_size": fleet_size,
        "risk": risk,
    }
    return entry, exact
