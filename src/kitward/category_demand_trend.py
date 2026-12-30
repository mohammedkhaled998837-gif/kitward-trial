"""Category demand trend: is each category's demand rising or fading?

Seasonal demand folds the calendar into months and seasons, and the demand
forecast projects the coming days. This report answers the direction
question between them: over a window of calendar months, is demand for each
category trending up, holding, or falling away, how fast, and is it gaining
or losing fleet share while it does so -- so a category quietly doubling
inside a flat fleet, or one fading while the fleet grows, is visible by
name. Demand is gross clipped asset-seconds of ``confirmed`` and
``fulfilled`` lines overlapping the half-open window, the same demand
seasonal demand measures: drafts, cancellations and expiries never held an
asset, endpoint touches contribute nothing, and two lines on one asset both
count. Each second is attributed to the UTC month it falls in, splitting
lines at month boundaries, so category months sum to the fleet month and
window total exactly. Distinct reservations touching a category in a month
sit beside the seconds; a hire spanning two categories counts once in each,
and once in the fleet month.

Trend is read on the monthly **rate** -- demand over exposure seconds that
month, asset-days demanded per day -- never raw monthly seconds, so
February and partial edge months are not punished for being short. The
slope is an exact least-squares fit of rate against month index; direction
compares it with the exposure-weighted mean rate: ``strong_growth`` at a
gain of at least five percent of the mean per month, ``growing`` at one
percent, declines mirrored, ``stable`` between. Under three touched months
is ``insufficient_data``; a category that demanded nothing is
``no_demand``. First half against second half (an odd middle month belongs
to neither) gives the rate change and fleet share in each half, share shift
in points. Recent momentum compares the last three months with the three
before, ``None`` under six months; volatility is the population standard
deviation of monthly rates with its coefficient of variation. A change
against a zero earlier rate is ``None``, never an invented infinity. Peak
and trough read the rate, ties earliest. Category and depot are current
register values. The window is capped at ten years; ``limit`` caps the
ranked category list only.
"""

from __future__ import annotations

from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward.category_demand_trend_cohort import demand as _demand
from kitward.category_demand_trend_cohort import depot_filter as _depot_filter
from kitward.category_demand_trend_cohort import month_segments as _month_segments
from kitward.category_demand_trend_reading import DIRECTIONS
from kitward.category_demand_trend_reading import change_percent as _change_percent
from kitward.category_demand_trend_reading import direction as _direction
from kitward.category_demand_trend_reading import percent as _percent
from kitward.category_demand_trend_reading import reasons as _reasons
from kitward.category_demand_trend_reading import rounded as _rounded
from kitward.category_demand_trend_reading import slope as _slope
from kitward.category_demand_trend_reading import streaks as _streaks
from kitward.category_demand_trend_reading import trend as _trend
from kitward.scoped_trend_support import MONTH_NAMES, _full_month_seconds, _moment
from kitward.scoped_trend_support import direction_counts as _direction_counts
from kitward.scoped_trend_support import finish_exact as _finish_exact
from kitward.scoped_trend_support import rate_window as _rate_window
from kitward.scoped_trend_support import scoped_rate_single_fn as _rate_single_fn
from kitward.scoped_trend_support import scoped_rows_fn as _scoped_rows_fn
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.trend_support import checked_limit as _checked_limit

Instant = datetime | str
__all__ = [
    "DIRECTIONS",
    "MONTH_NAMES",
    "Instant",
    "_change_percent",
    "_checked_limit",
    "_direction",
    "_month_segments",
    "_percent",
    "_reasons",
    "_rounded",
    "_slope",
    "_streaks",
    "_trend",
    "category_demand_trend",
    "category_demand_trend_report",
    "category_demand_trend_rows",
]


def category_demand_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    depot_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Demand trend per category over a window of calendar months.

    Read-only; every category zero-filled, ranked by demand then code.
    """
    starts, ends, segments, month_index, exposure, labels = _rate_window(
        starts_at, ends_at, moment_fn=_moment
    )
    depot = _depot_filter(store, depot_code)
    cap = _checked_limit(limit)
    seconds_by_category, seen_by_category, fleet_seen = _demand(
        store, starts, ends, month_index, depot
    )
    fleet_demand = [
        sum(series[pos] for series in seconds_by_category.values()) for pos in range(len(segments))
    ]
    fleet_total = sum(fleet_demand)
    codes = [
        str(row["code"]) for row in store.fetch_all("SELECT code FROM categories ORDER BY code")
    ]
    entries: list[dict[str, Any]] = []
    for code in codes:
        demand = seconds_by_category.get(code, [0] * len(segments))
        seen = seen_by_category.get(code, [set() for _ in segments])
        trend = _trend(demand, exposure, fleet_demand, labels)
        entry: dict[str, Any] = {
            "category_code": code,
            "months_touched": len(segments),
            "share_percent": _percent(trend["demand_seconds"], fleet_total),
            "reservations": len(set().union(*seen)) if seen else 0,
            **trend,
            "months": [
                {
                    "label": labels[pos],
                    "demand_seconds": demand[pos],
                    "demand_asset_days": _rounded(Fraction(demand[pos], 86400), "0.0001"),
                    "rate": _rounded(Fraction(demand[pos], exposure[pos]), "0.0001"),
                    "share_percent": _percent(demand[pos], fleet_demand[pos]),
                    "reservations": len(seen[pos]),
                }
                for pos in range(len(segments))
            ],
        }
        entry["reasons"] = _reasons(entry)
        entries.append(entry)
    entries.sort(key=lambda entry: (-int(entry["demand_seconds"]), str(entry["category_code"])))
    for rank, entry in enumerate(entries, start=1):
        entry["rank"] = rank
    fastest, steepest = _finish_exact(
        entries,
        slope_key="_exact_slope_share",
        eligible=lambda e: len(segments) >= 3,
        drop_keys=("_exact_share_shift",),
    )
    direction_counts = _direction_counts(entries, DIRECTIONS)
    fleet_trend = _trend(fleet_demand, exposure, fleet_demand, labels)
    return {
        "starts_at": format_instant(starts),
        "ends_at": format_instant(ends),
        "depot_code": depot,
        "months": [
            {
                "year": year,
                "month": month,
                "name": MONTH_NAMES[month - 1],
                "label": labels[pos],
                "exposure_seconds": exposure[pos],
                "complete": exposure[pos] == _full_month_seconds(year, month),
                "demand_seconds": fleet_demand[pos],
                "demand_asset_days": _rounded(Fraction(fleet_demand[pos], 86400), "0.0001"),
                "rate": _rounded(Fraction(fleet_demand[pos], exposure[pos]), "0.0001"),
                "reservations": len(fleet_seen[pos]),
            }
            for pos, (year, month, _) in enumerate(segments)
        ],
        "categories": entries[:cap] if cap is not None else entries,
        "totals": {
            "demand_seconds": fleet_total,
            "demand_asset_days": _rounded(Fraction(fleet_total, 86400), "0.0001"),
            "months_touched": len(segments),
            "complete_months": sum(
                1
                for pos, (year, month, _) in enumerate(segments)
                if exposure[pos] == _full_month_seconds(year, month)
            ),
            "categories": len(codes),
            "categories_with_demand": sum(1 for e in entries if int(e["demand_seconds"]) > 0),
            "fleet_direction": fleet_trend["direction"],
            "fleet_slope_rate_per_month": fleet_trend["slope_rate_per_month"],
            "fleet_slope_percent_of_mean": fleet_trend["slope_percent_of_mean"],
            "direction_counts": direction_counts,
            "fastest_growing_category": str(fastest["category_code"]) if fastest else None,
            "steepest_declining_category": str(steepest["category_code"]) if steepest else None,
        },
    }


category_demand_trend = _rate_single_fn(
    category_demand_trend_report,
    {"fleet_demand_seconds": "demand_seconds"},
    head=("depot_code",),
    pick=True,
    exists=True,
)


category_demand_trend_rows = _scoped_rows_fn(
    "category",
    "report is not a category demand trend report",
    (
        "label",
        "demand_seconds",
        "demand_asset_days",
        "rate",
        "share_percent",
        "reservations",
    ),
    entries_key="categories",
)
