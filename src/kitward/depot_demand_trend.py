"""Depot demand trend: is each depot's demand rising or fading?

Depot growth compares one window with the equal window before it, and depot utilisation
trend reads booked time against exposure. This report answers the direction question
between them: over a window of calendar months, is demand at each depot trending up,
holding, or falling away, how fast, and is it gaining or losing fleet share while it
does so? Demand is gross clipped asset-seconds of ``confirmed`` and ``fulfilled`` lines
overlapping the half-open window, the same demand seasonal demand measures: drafts,
cancellations and expiries never held an asset, endpoint touches contribute nothing,
and two lines on one asset both count. A line belongs to its asset's current home depot;
each second is attributed to the UTC month it falls in, splitting lines at month
boundaries, so depot months sum to the fleet month and window total exactly. Distinct
reservations touching a depot in a month sit beside the seconds; a hire spanning two
depots counts once in each, and once in the fleet month. Trend is read on the monthly
**rate** -- demand over exposure seconds that month, asset-days demanded per day --
never raw monthly seconds, so February and partial edge months are not punished for
being short. The slope is an exact least-squares fit of rate against month index;
direction compares it with the exposure-weighted mean rate: ``strong_growth`` at a gain
of at least five percent of the mean per month, ``growing`` at one percent, declines
mirrored, ``stable`` between. Under three touched months is ``insufficient_data``; a
depot that demanded nothing is ``no_demand``. First half against second half (an odd
middle month belongs to neither) gives the rate change and fleet share in each half,
share shift in points; recent momentum compares the last three months with the three
before, ``None`` under six months; volatility is the population standard deviation of
monthly rates with its coefficient of variation. A change against a zero earlier rate
is ``None``, never an invented infinity; peak and trough read the rate, ties earliest.
Beside the trend, each depot carries its current register shape -- active flag, homed
and rentable fleet (retired and lost excluded) -- and demand per rentable asset; an
inactive depot still answers with its history, flagged, never omitted. Window capped
at ten years; ``limit`` caps the ranked depot list only.
"""

from __future__ import annotations

from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward.category_demand_trend import _full_month_seconds
from kitward.depot_demand_trend_cohort import category_filter as _category_filter
from kitward.depot_demand_trend_cohort import demand as _demand
from kitward.depot_demand_trend_cohort import month_segments as _month_segments
from kitward.depot_demand_trend_reading import DIRECTIONS
from kitward.depot_demand_trend_reading import change_percent as _change_percent
from kitward.depot_demand_trend_reading import percent as _percent
from kitward.depot_demand_trend_reading import reasons as _reasons
from kitward.depot_demand_trend_reading import rounded as _rounded
from kitward.depot_demand_trend_reading import slope as _slope
from kitward.depot_demand_trend_reading import trend as _trend
from kitward.scoped_trend_support import complete_flags as _complete_flags
from kitward.scoped_trend_support import depot_entry_head as _depot_entry_head
from kitward.scoped_trend_support import depot_register as _depot_register
from kitward.scoped_trend_support import direction_counts as _direction_counts
from kitward.scoped_trend_support import finish_exact as _finish_exact
from kitward.scoped_trend_support import month_head as _month_head
from kitward.scoped_trend_support import rank_entries as _rank_entries
from kitward.scoped_trend_support import rate_window as _rate_window
from kitward.scoped_trend_support import scoped_rate_single_fn as _rate_single_fn
from kitward.scoped_trend_support import scoped_rows_fn as _scoped_rows_fn
from kitward.scoped_trend_support import select_entries as _select_entries
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.trend_support import checked_limit as _checked_limit
from kitward.trend_support import moment as _moment

Instant = datetime | str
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
__all__ = [
    "DIRECTIONS",
    "MONTH_NAMES",
    "Instant",
    "_change_percent",
    "_checked_limit",
    "_full_month_seconds",
    "_moment",
    "_month_segments",
    "_percent",
    "_rounded",
    "_slope",
    "depot_demand_trend",
    "depot_demand_trend_report",
    "depot_demand_trend_rows",
]


def depot_demand_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Demand trend per depot over a window of calendar months.

    Read-only; every depot zero-filled, ranked by demand then code.
    """
    starts, ends, segments, month_index, exposure, labels = _rate_window(
        starts_at, ends_at, moment_fn=_moment
    )
    category = _category_filter(store, category_code)
    cap = _checked_limit(limit)
    seconds_by_depot, seen_by_depot, fleet_seen = _demand(
        store, starts, ends, month_index, category
    )
    fleet_demand = [sum(s[pos] for s in seconds_by_depot.values()) for pos in range(len(segments))]
    fleet_total = sum(fleet_demand)
    depots = _depot_register(store, "fleet")
    entries: list[dict[str, Any]] = []
    for depot in depots:
        code = str(depot["code"])
        rentable = int(depot["rentable_assets"])
        demand = seconds_by_depot.get(code, [0] * len(segments))
        seen = seen_by_depot.get(code, [set() for _ in segments])
        trend = _trend(demand, exposure, fleet_demand, labels)
        entry: dict[str, Any] = {
            **_depot_entry_head(depot),
            "fleet_assets": int(depot["fleet_assets"]),
            "rentable_assets": rentable,
            "demand_per_rentable_asset_days": (
                _rounded(Fraction(trend["demand_seconds"], 86400 * rentable), "0.0001")
                if rentable
                else None
            ),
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
    entries = _rank_entries(
        entries, lambda entry: (-int(entry["demand_seconds"]), str(entry["depot_code"]))
    )
    fastest, steepest = _finish_exact(
        entries,
        slope_key="_exact_slope_share",
        eligible=lambda e: len(segments) >= 3,
        drop_keys=("_exact_share_shift",),
    )
    direction_counts = _direction_counts(entries, DIRECTIONS)
    fleet_trend = _trend(fleet_demand, exposure, fleet_demand, labels)
    complete = _complete_flags(segments)
    return {
        "starts_at": format_instant(starts),
        "ends_at": format_instant(ends),
        "category_code": category,
        "months": [
            {
                **_month_head(year, month, labels, exposure, pos, complete[pos]),
                "demand_seconds": fleet_demand[pos],
                "demand_asset_days": _rounded(Fraction(fleet_demand[pos], 86400), "0.0001"),
                "rate": _rounded(Fraction(fleet_demand[pos], exposure[pos]), "0.0001"),
                "reservations": len(fleet_seen[pos]),
            }
            for pos, (year, month, _) in enumerate(segments)
        ],
        "depots": _select_entries(entries, code_key="depot_code", wanted=None, limit=cap)[0],
        "totals": {
            "demand_seconds": fleet_total,
            "demand_asset_days": _rounded(Fraction(fleet_total, 86400), "0.0001"),
            "months_touched": len(segments),
            "complete_months": sum(complete),
            "depots": len(depots),
            "active_depots": sum(1 for e in entries if e["active"]),
            "depots_with_demand": sum(1 for e in entries if int(e["demand_seconds"]) > 0),
            "fleet_direction": fleet_trend["direction"],
            "fleet_slope_rate_per_month": fleet_trend["slope_rate_per_month"],
            "fleet_slope_percent_of_mean": fleet_trend["slope_percent_of_mean"],
            "direction_counts": direction_counts,
            "fastest_growing_depot": str(fastest["depot_code"]) if fastest else None,
            "steepest_declining_depot": str(steepest["depot_code"]) if steepest else None,
        },
    }


depot_demand_trend = _rate_single_fn(
    depot_demand_trend_report,
    {"fleet_demand_seconds": "demand_seconds"},
    head=("category_code",),
    pick=True,
    exists=True,
)


depot_demand_trend_rows = _scoped_rows_fn(
    "depot",
    "report is not a depot demand trend report",
    (
        "label",
        "demand_seconds",
        "demand_asset_days",
        "rate",
        "share_percent",
        "reservations",
    ),
)
