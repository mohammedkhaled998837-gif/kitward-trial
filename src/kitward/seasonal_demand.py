"""Seasonal demand profile across years, seasons and categories.

The seasonality report indexes one window's months and weekdays, and
the demand forecast projects coming days. This report answers the
planning question between them: over a window that may span several
years, which calendar months and meteorological seasons reliably
carry demand, how concentrated that demand is, and whether the same
month is growing year over year -- for the fleet and for each
category, so a summer-peaking category is never hidden inside a
flat fleet average.

Demand is gross clipped asset-seconds of ``confirmed`` and
``fulfilled`` reservation lines overlapping the half-open window:
drafts, cancellations and expiries never held an asset, a line
touching the window only at an endpoint contributes nothing, and two
lines on one asset both count, because both were demanded (the
seasonality report's merged booked time answers the different
question of how busy the asset was). Each demand second is
attributed to the UTC calendar month it falls in, splitting lines at
month boundaries, so a hire crossing a month end contributes to both
months exactly and category rows sum to the fleet total.

Three views share those seconds. The **monthly series** lists every
year-month the window touches, with exposure (window seconds in that
month), demand, share, a daily-rate index against the window average
(100 is average, ``None`` when the window demanded nothing), and the
year-over-year change in daily rate against the same calendar month
a year earlier (``None`` for the first occurrence, and when the
earlier rate was zero, rather than an invented infinity). The
**calendar-month profile** folds the series into twelve months
across years, naming how many years observed each month, so a
profile built from one March says so. The **season profile** folds
the same months into meteorological seasons -- winter December to
February, spring March to May, summer June to August, autumn
September to November -- regardless of which year each December
belonged to.

Per category, amplitude is the peak calendar-month index minus the
trough over exposed months, the peak-to-trough ratio compares their
exact daily rates (``None`` when the trough demanded nothing), and
concentration is the share of the three strongest calendar months.
The strength band reads amplitude only when all twelve months were
exposed -- ``strong`` at 75 points, ``moderate`` at 40, ``mild`` at
15, else ``flat`` -- because a window covering only summer cannot
prove a seasonal swing; shorter windows read
``insufficient_coverage``, and a category with no demand reads
``no_demand``. Peak and trough ties go to the earliest month or
season. Category and depot are current register values, so
reclassifying an asset moves its past demand. Shares, indices and
changes are exact rationals rounded half-up to two decimals,
asset-days to four. The window is capped at ten years.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from kitward.errors import ValidationError
from kitward.seasonal_demand_cohort import checked_limit as _checked_limit
from kitward.seasonal_demand_cohort import demand_by_category_month as _demand_by_category_month
from kitward.seasonal_demand_cohort import moment as _moment
from kitward.seasonal_demand_cohort import month_segments as _month_segments
from kitward.seasonal_demand_profile import MONTH_NAMES, SEASONS
from kitward.seasonal_demand_profile import monthly_series as _monthly_series
from kitward.seasonal_demand_profile import percent as _percent
from kitward.seasonal_demand_profile import profile as _profile
from kitward.store import Store
from kitward.timeparse import format_instant, require_window
from kitward.trend_support import category_depot_filters as _filters
from kitward.trend_support import require_window_cap

Instant = datetime | str

__all__ = [
    "MONTH_NAMES",
    "SEASONS",
    "Instant",
    "category_seasonal_demand",
    "seasonal_demand_report",
    "seasonal_demand_rows",
]


def seasonal_demand_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    category_code: str | None = None,
    depot_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Seasonal demand profile over a half-open window. Read-only.

    Fleet monthly series, calendar-month and season profiles, and the
    same profile per category ranked by demand; ``limit`` caps the
    category list only. Unknown filter codes are refused, never read
    as empty.
    """
    starts = _moment(starts_at, field="starts_at")
    ends = _moment(ends_at, field="ends_at")
    require_window(starts, ends)
    require_window_cap(starts, ends)
    checked_limit = _checked_limit(limit)
    category, depot = _filters(store, category_code, depot_code)
    window_seconds = int((ends - starts).total_seconds())
    exposure = {(year, month): seconds for year, month, seconds in _month_segments(starts, ends)}
    demand = _demand_by_category_month(store, starts, ends, category, depot)

    fleet: dict[tuple[int, int], int] = {}
    for per_month in demand.values():
        for key, seconds in per_month.items():
            fleet[key] = fleet.get(key, 0) + seconds
    fleet_profile = _profile(fleet, exposure, window_seconds)
    fleet_total = int(fleet_profile["demand_seconds"])

    if category is not None:
        codes = [category]
    else:
        codes = [
            str(row["code"]) for row in store.fetch_all("SELECT code FROM categories ORDER BY code")
        ]
    categories: list[dict[str, Any]] = []
    for code in codes:
        profile = _profile(demand.get(code, {}), exposure, window_seconds)
        categories.append(
            {
                "category_code": code,
                "demand_share_percent": _percent(int(profile["demand_seconds"]), fleet_total),
                **profile,
            }
        )
    categories.sort(key=lambda entry: (-int(entry["demand_seconds"]), str(entry["category_code"])))
    for rank, entry in enumerate(categories, start=1):
        entry["rank"] = rank
    if checked_limit is not None:
        categories = categories[:checked_limit]

    series = _monthly_series(fleet, exposure, window_seconds)
    changes = [
        float(entry["year_over_year_change_percent"])
        for entry in series
        if entry["year_over_year_change_percent"] is not None
    ]
    return {
        "starts_at": format_instant(starts),
        "ends_at": format_instant(ends),
        "category_code": category,
        "depot_code": depot,
        "window_seconds": window_seconds,
        "monthly_series": series,
        "months": fleet_profile["months"],
        "seasons": fleet_profile["seasons"],
        "peak_month": fleet_profile["peak_month"],
        "trough_month": fleet_profile["trough_month"],
        "peak_season": fleet_profile["peak_season"],
        "trough_season": fleet_profile["trough_season"],
        "by_category": categories,
        "totals": {
            "demand_seconds": fleet_total,
            "demand_asset_days": fleet_profile["demand_asset_days"],
            "complete_year": fleet_profile["complete_year"],
            "amplitude_index_points": fleet_profile["amplitude_index_points"],
            "peak_to_trough_ratio": fleet_profile["peak_to_trough_ratio"],
            "top_three_month_share_percent": fleet_profile["top_three_month_share_percent"],
            "seasonal_strength": fleet_profile["seasonal_strength"],
            "year_over_year_comparisons": len(changes),
            "categories_with_demand": sum(
                1 for code in codes if sum(demand.get(code, {}).values()) > 0
            ),
        },
    }


def category_seasonal_demand(
    store: Store,
    category_code: str,
    starts_at: Instant,
    ends_at: Instant,
    *,
    depot_code: str | None = None,
) -> dict[str, Any]:
    """One category's seasonal profile beside the fleet totals.

    Unknown codes are refused ``category_not_found``; a registered
    category with no demand answers a zero profile, never an error.
    The entry keeps its fleet rank and demand share.
    """
    category, _ = _filters(store, category_code, depot_code)
    report = seasonal_demand_report(store, starts_at, ends_at, depot_code=depot_code)
    entry = next(e for e in report["by_category"] if e["category_code"] == category)
    return {
        "starts_at": report["starts_at"],
        "ends_at": report["ends_at"],
        "depot_code": report["depot_code"],
        "category": entry,
        "monthly_series": report["monthly_series"],
        "totals": report["totals"],
    }


def seasonal_demand_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flat category-by-calendar-month rows for CSV/table rendering."""
    categories = report.get("by_category") if isinstance(report, Mapping) else None
    if not isinstance(categories, list) or any(
        not isinstance(entry, Mapping)
        or "category_code" not in entry
        or not isinstance(entry.get("months"), list)
        for entry in categories
    ):
        raise ValidationError("report is not a seasonal demand report", code="bad_report")
    rows: list[dict[str, Any]] = []
    for entry in categories:
        for month in entry["months"]:
            if not isinstance(month, Mapping) or "month" not in month:
                raise ValidationError("report is not a seasonal demand report", code="bad_report")
            rows.append(
                {
                    "category_code": entry["category_code"],
                    "month": month["month"],
                    "name": month["name"],
                    "years_observed": month["years_observed"],
                    "exposure_seconds": month["exposure_seconds"],
                    "demand_seconds": month["demand_seconds"],
                    "demand_asset_days": month["demand_asset_days"],
                    "demand_share_percent": month["demand_share_percent"],
                    "demand_index": month["demand_index"],
                }
            )
    return rows
