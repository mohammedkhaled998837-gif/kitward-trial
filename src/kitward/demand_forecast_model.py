"""Fitting the daily demand model: weekday effects and Holt smoothing.

Seasonality is an additive weekday effect: each weekday's mean daily
demand minus the overall mean, so the seven effects sum to zero over
a balanced history and a weekday that never rents forecasts lower
rather than being divided by a zero index. The deseasonalised series
(demand minus its weekday effect) feeds Holt's linear-trend
exponential smoothing with exact rational weights: the level starts
at the first deseasonalised day, the trend at the end-to-end slope,
and each later day updates level and trend in the standard way.
Forecast day ``h`` expects ``max(0, level + trend * h + weekday
effect)`` asset-days; the floor keeps a falling series from
forecasting negative demand. The report module stays loading and
assembly only.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from fractions import Fraction

from kitward.errors import ValidationError
from kitward.timeparse import aware_instant
from kitward.trend_support import rounded_places as _rounded_places

Instant = datetime | str


def rounded(value: Fraction, places: str = "0.0001") -> float:
    """An exact rational presented half-up at the given places."""
    return _rounded_places(value, places)


DAY = timedelta(days=1)
SECONDS_PER_DAY = 86_400
WEEKDAY_NAMES = (
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday",
)


def moment(value: Instant, *, field: str) -> datetime:
    """An aware whole-second instant; fractional seconds refused.

    Offset-less tzinfo is naive in effect; refuse, never localise.
    """
    return aware_instant(value, field=field, fractional="refuse_short_offset")


def checked(value: int, *, field: str, low: int, high: int) -> int:
    """A bounded whole number; absurd values refused without rendering."""
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValidationError(f"{field} must be a whole number {low} to {high}", code="bad_int")
    return value


def percent(part: Fraction, total: Fraction) -> float | None:
    """``part`` as a percentage of ``total``; ``None`` unless positive."""
    if total <= 0:
        return None
    return rounded(part * 100 / total, "0.01")


def fit(
    series: list[Fraction], weekdays: list[int], alpha: Fraction, beta: Fraction
) -> tuple[list[Fraction], Fraction, Fraction, list[Fraction]]:
    """Weekday effects, Holt level/trend and one-step residuals.

    ``series`` is daily asset-days, ``weekdays`` the matching UTC
    weekday numbers. Returns the seven additive effects, the final
    level and trend of the deseasonalised series, and the one-step
    forecast errors (actual minus forecast) for every day after the
    first, seasonality included in each one-step forecast.
    """
    overall = sum(series, Fraction(0)) / len(series)
    effects: list[Fraction] = []
    for weekday in range(7):
        days = [value for value, day in zip(series, weekdays, strict=True) if day == weekday]
        mean = sum(days, Fraction(0)) / len(days) if days else overall
        effects.append(mean - overall)
    adjusted = [value - effects[day] for value, day in zip(series, weekdays, strict=True)]
    level = adjusted[0]
    trend = (adjusted[-1] - adjusted[0]) / (len(adjusted) - 1) if len(adjusted) > 1 else Fraction(0)
    residuals: list[Fraction] = []
    for index in range(1, len(adjusted)):
        one_step = level + trend
        residuals.append(series[index] - max(Fraction(0), one_step + effects[weekdays[index]]))
        new_level = alpha * adjusted[index] + (1 - alpha) * one_step
        trend = beta * (new_level - level) + (1 - beta) * trend
        level = new_level
    return effects, level, trend, residuals


def forecast_days(
    effects: list[Fraction],
    level: Fraction,
    trend: Fraction,
    first_day: datetime,
    horizon: int,
) -> list[Fraction]:
    """Floored daily forecasts for ``horizon`` days from ``first_day``."""
    return [
        max(Fraction(0), level + trend * step + effects[(first_day + (step - 1) * DAY).weekday()])
        for step in range(1, horizon + 1)
    ]
