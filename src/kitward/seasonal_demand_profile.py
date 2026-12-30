"""Seasonal demand profile: calendar-month, season and series figures.

The pure computation layer behind ``seasonal_demand``: exact-rational
presentation helpers, the calendar-month and meteorological-season
profile folded from per-(year, month) demand and exposure mappings,
and the monthly series with year-over-year change. Nothing here
touches the store; the report module loads demand seconds and hands
the mappings over.
"""

from __future__ import annotations

from collections.abc import Mapping
from fractions import Fraction
from typing import Any

from kitward.trend_support import percent as percent
from kitward.trend_support import rounded_places as rounded

MONTH_NAMES = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)
# (name, calendar months) in meteorological order starting at winter.
SEASONS = (
    ("winter", (12, 1, 2)),
    ("spring", (3, 4, 5)),
    ("summer", (6, 7, 8)),
    ("autumn", (9, 10, 11)),
)


def index(demand: int, exposure: int, total: int, window_seconds: int) -> Fraction | None:
    """Exact daily-rate index; ``None`` without exposure or demand."""
    if exposure <= 0 or total <= 0:
        return None
    return Fraction(demand * window_seconds * 100, exposure * total)


def profile(
    demand_by_year_month: Mapping[tuple[int, int], int],
    exposure_by_year_month: Mapping[tuple[int, int], int],
    window_seconds: int,
) -> dict[str, Any]:
    """Calendar-month and season profile for one demand mapping."""
    total = sum(demand_by_year_month.values())
    months: list[dict[str, Any]] = []
    exact_indices: list[Fraction | None] = []
    for month in range(1, 13):
        exposure = sum(
            seconds for (_, seen), seconds in exposure_by_year_month.items() if seen == month
        )
        demand = sum(
            seconds for (_, seen), seconds in demand_by_year_month.items() if seen == month
        )
        years = sum(1 for (_, seen) in exposure_by_year_month if seen == month)
        month_index = index(demand, exposure, total, window_seconds)
        exact_indices.append(month_index)
        months.append(
            {
                "month": month,
                "name": MONTH_NAMES[month - 1],
                "years_observed": years,
                "exposure_seconds": exposure,
                "demand_seconds": demand,
                "demand_asset_days": rounded(Fraction(demand, 86400), "0.0001"),
                "demand_share_percent": percent(demand, total),
                "demand_index": rounded(month_index) if month_index is not None else None,
            }
        )
    seasons: list[dict[str, Any]] = []
    season_indices: list[Fraction | None] = []
    for name, members in SEASONS:
        exposure = sum(int(months[member - 1]["exposure_seconds"]) for member in members)
        demand = sum(int(months[member - 1]["demand_seconds"]) for member in members)
        season_index = index(demand, exposure, total, window_seconds)
        season_indices.append(season_index)
        seasons.append(
            {
                "season": name,
                "months": list(members),
                "exposure_seconds": exposure,
                "demand_seconds": demand,
                "demand_asset_days": rounded(Fraction(demand, 86400), "0.0001"),
                "demand_share_percent": percent(demand, total),
                "demand_index": rounded(season_index) if season_index is not None else None,
            }
        )

    def extremes(indices: list[Fraction | None]) -> tuple[int | None, int | None]:
        exposed = [(entry, position) for position, entry in enumerate(indices) if entry is not None]
        if not exposed:
            return None, None
        peak = max(exposed, key=lambda entry: (entry[0], -entry[1]))[1]
        trough = min(exposed, key=lambda entry: (entry[0], entry[1]))[1]
        return peak, trough

    peak_month, trough_month = extremes(exact_indices)
    peak_season, trough_season = extremes(season_indices)
    amplitude: Fraction | None = None
    ratio: Fraction | None = None
    if peak_month is not None and trough_month is not None:
        peak_index = exact_indices[peak_month]
        trough_index = exact_indices[trough_month]
        assert peak_index is not None and trough_index is not None
        amplitude = peak_index - trough_index
        if trough_index > 0:
            ratio = peak_index / trough_index
    complete_year = all(int(month["exposure_seconds"]) > 0 for month in months)
    if total <= 0:
        band = "no_demand"
    elif not complete_year:
        band = "insufficient_coverage"
    elif amplitude is not None and amplitude >= 75:
        band = "strong"
    elif amplitude is not None and amplitude >= 40:
        band = "moderate"
    elif amplitude is not None and amplitude >= 15:
        band = "mild"
    else:
        band = "flat"
    strongest_three = sum(
        sorted((int(month["demand_seconds"]) for month in months), reverse=True)[:3]
    )
    return {
        "demand_seconds": total,
        "demand_asset_days": rounded(Fraction(total, 86400), "0.0001"),
        "complete_year": complete_year,
        "months": months,
        "seasons": seasons,
        "peak_month": MONTH_NAMES[peak_month] if peak_month is not None else None,
        "trough_month": MONTH_NAMES[trough_month] if trough_month is not None else None,
        "peak_season": SEASONS[peak_season][0] if peak_season is not None else None,
        "trough_season": SEASONS[trough_season][0] if trough_season is not None else None,
        "amplitude_index_points": rounded(amplitude) if amplitude is not None else None,
        "peak_to_trough_ratio": rounded(ratio) if ratio is not None else None,
        "top_three_month_share_percent": percent(strongest_three, total),
        "seasonal_strength": band,
    }


def monthly_series(
    demand_by_year_month: Mapping[tuple[int, int], int],
    exposure_by_year_month: Mapping[tuple[int, int], int],
    window_seconds: int,
) -> list[dict[str, Any]]:
    """Every touched year-month in order, with year-over-year change."""
    total = sum(demand_by_year_month.values())
    series: list[dict[str, Any]] = []
    for year, month in sorted(exposure_by_year_month):
        exposure = exposure_by_year_month[(year, month)]
        demand = demand_by_year_month.get((year, month), 0)
        month_index = index(demand, exposure, total, window_seconds)
        previous_exposure = exposure_by_year_month.get((year - 1, month))
        change: float | None = None
        if previous_exposure:
            previous_demand = demand_by_year_month.get((year - 1, month), 0)
            if previous_demand > 0:
                rate = Fraction(demand, exposure)
                previous_rate = Fraction(previous_demand, previous_exposure)
                change = rounded((rate - previous_rate) * 100 / previous_rate)
        series.append(
            {
                "year": year,
                "month": month,
                "name": MONTH_NAMES[month - 1],
                "label": f"{year:04d}-{month:02d}",
                "exposure_seconds": exposure,
                "demand_seconds": demand,
                "demand_asset_days": rounded(Fraction(demand, 86400), "0.0001"),
                "demand_share_percent": percent(demand, total),
                "demand_index": rounded(month_index) if month_index is not None else None,
                "year_over_year_change_percent": change,
            }
        )
    return series
