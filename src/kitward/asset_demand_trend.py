"""Asset demand trend: is demand for each machine rising or fading?

The category demand trend reads direction per category, and the monthly
utilisation trend reads how full each asset's calendar was. This report
answers the per-machine demand question between them: over a window of
calendar months, is demand for this asset trending up, holding, or falling
away, how fast, and is it gaining or losing fleet share while it does so --
so one machine quietly doubling inside a flat category, or fading while
its category grows, is visible by name. Demand is gross clipped
asset-seconds of ``confirmed`` and ``fulfilled`` lines overlapping the
half-open window, the same demand the category trend measures: drafts,
cancellations and expiries never held an asset, endpoint touches
contribute nothing, and two overlapping lines on one asset both count.
That last point is deliberate and distinct from utilisation, which merges
overlaps: gross demand can exceed the month, and a month where it does is
flagged ``overbooked`` rather than silently capped at a full calendar.
Each second is attributed to the UTC month it falls in, splitting lines at
month boundaries, so asset months sum to the fleet month and window total
exactly. Distinct reservations touching an asset in a month sit beside the
seconds; a hire spanning two assets counts once in each, and once in the
fleet month.

Trend is read on the monthly **rate** -- demand over exposure seconds that
month, asset-days demanded per day -- never raw monthly seconds, so
February and partial edge months are not punished for being short, and an
overbooked month reads above 1.0. The slope is an exact least-squares fit
of rate against month index; direction compares it with the
exposure-weighted mean rate: ``strong_growth`` at a gain of at least five
percent of the mean per month, ``growing`` at one percent, declines
mirrored, ``stable`` between. Under three touched months is
``insufficient_data``; an asset that demanded nothing is ``no_demand``.
First half against second half (an odd middle month belongs to neither)
gives the rate change and fleet share in each half, share shift in points.
Recent momentum compares the last three months with the three before,
``None`` under six months; volatility is the population standard deviation
of monthly rates with its coefficient of variation. A change against a
zero earlier rate is ``None``, never an invented infinity. Peak and trough
read the rate, ties earliest.

Every registered asset appears zero-filled, retired and lost included --
their recorded demand is history, and the current status rides beside it
as a reason flag rather than erasing the series. Depot and category are
current register values; the optional depot/category filters narrow the
fleet itself, so shares and the fleet trend describe the filtered fleet.
The window is capped at ten years; ``limit`` caps the ranked asset list
only. Read-only.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.asset_demand_trend_cohort import demand as _demand
from kitward.category_demand_trend import (
    DIRECTIONS,
    _moment,
    _month_segments,
    _percent,
    _reasons,
    _trend,
)
from kitward.store import Store
from kitward.timeparse import require_window
from kitward.trend_support import complete_month_count as _complete_months
from kitward.trend_support import direction_counts as _direction_counts
from kitward.trend_support import drop_exact as _drop_exact
from kitward.trend_support import exposure_share as _exposure_share
from kitward.trend_support import finish_rate_report as _finish
from kitward.trend_support import rank_entries as _rank_entries
from kitward.trend_support import rate_asset_single_fn as _single_fn
from kitward.trend_support import rate_flat_rows_fn as _flat_rows_fn
from kitward.trend_support import rate_month_head as _month_head
from kitward.trend_support import rate_report_scaffold as _scaffold
from kitward.trend_support import seconds_days as _seconds_days
from kitward.trend_support import slope_extreme as _slope_extreme
from kitward.trend_support import union_count as _union_count

Instant = datetime | str


def asset_demand_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    depot_code: str | None = None,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Demand trend per asset over a window of calendar months.

    Read-only; every asset in scope zero-filled, ranked by demand then
    code. ``limit`` caps the ranked list only.
    """

    def cohort(scope: Any) -> dict[str, list[dict[str, Any]]]:
        seconds, seen, _fleet_seen = _demand(
            store, scope.starts, scope.ends, scope.month_index, scope.depot, scope.category
        )
        return {
            code: [
                {"demand_seconds": seconds[code][pos], "reservations": seen[code][pos]}
                for pos in range(len(scope.segments))
            ]
            for code in seconds
        }

    scope, assets, by_asset, fleet_cohort, fleet_trend, _ = _scaffold(
        store,
        starts_at,
        ends_at,
        depot_code,
        category_code,
        limit,
        _moment,
        require_window,
        _month_segments,
        cohort,
        lambda: {"demand_seconds": 0, "reservations": set()},
        fleet_trend_fn=lambda s, fleet: _trend(
            [int(month["demand_seconds"]) for month in fleet],
            s.exposure,
            [int(month["demand_seconds"]) for month in fleet],
            s.labels,
        ),
        set_keys=("reservations",),
    )
    segments, exposure, labels = scope.segments, scope.exposure, scope.labels
    fleet_demand = [int(month["demand_seconds"]) for month in fleet_cohort]
    fleet_total = sum(fleet_demand)
    entries: list[dict[str, Any]] = []
    for asset in assets:
        code = str(asset["asset_code"])
        months = by_asset.get(code, [])
        demand = [int(month["demand_seconds"]) for month in months] or [0] * len(segments)
        seen = [month["reservations"] for month in months] or [set() for _ in segments]
        trend = _trend(demand, exposure, fleet_demand, labels)
        overbooked = sum(1 for pos in range(len(segments)) if demand[pos] > exposure[pos])
        entry: dict[str, Any] = {
            **asset,
            "months_touched": len(segments),
            "share_percent": _percent(trend["demand_seconds"], fleet_total),
            "reservations": _union_count(seen),
            "overbooked_months": overbooked,
            **trend,
            "months": [
                {
                    "label": labels[pos],
                    "demand_seconds": demand[pos],
                    "demand_asset_days": _seconds_days(demand[pos]),
                    "rate": _exposure_share(demand[pos], exposure[pos]),
                    "share_percent": _percent(demand[pos], fleet_demand[pos]),
                    "reservations": len(seen[pos]),
                    "overbooked": demand[pos] > exposure[pos],
                }
                for pos in range(len(segments))
            ],
        }
        reasons = _reasons(entry)
        if overbooked:
            reasons.append("overbooked")
        if entry["status"] in ("retired", "lost"):
            reasons.append(str(entry["status"]))
        entry["reasons"] = reasons
        entries.append(entry)
    entries = _rank_entries(
        entries, lambda entry: (-int(entry["demand_seconds"]), str(entry["asset_code"]))
    )
    fastest = _slope_extreme(entries, "_exact_slope_share", segment_count=len(segments))
    steepest = _slope_extreme(
        entries, "_exact_slope_share", steepest=True, segment_count=len(segments)
    )
    direction_counts = _direction_counts(entries, DIRECTIONS)
    _drop_exact(entries, "_exact_slope_share", "_exact_share_shift")
    months = [
        {
            **_month_head(scope, pos),
            "demand_seconds": fleet_demand[pos],
            "demand_asset_days": _seconds_days(fleet_demand[pos]),
            "rate": _exposure_share(fleet_demand[pos], exposure[pos]),
            "reservations": len(fleet_cohort[pos]["reservations"]),
        }
        for pos in range(len(segments))
    ]
    return _finish(
        scope,
        months,
        entries,
        {
            "demand_seconds": fleet_total,
            "demand_asset_days": _seconds_days(fleet_total),
            "months_touched": len(segments),
            "complete_months": _complete_months(scope),
            "assets": len(assets),
            "assets_with_demand": sum(1 for e in entries if int(e["demand_seconds"]) > 0),
            "overbooked_assets": sum(1 for e in entries if int(e["overbooked_months"]) > 0),
            "fleet_direction": fleet_trend["direction"],
            "fleet_slope_rate_per_month": fleet_trend["slope_rate_per_month"],
            "fleet_slope_percent_of_mean": fleet_trend["slope_percent_of_mean"],
            "direction_counts": direction_counts,
            "fastest_growing_asset": str(fastest["asset_code"]) if fastest else None,
            "steepest_declining_asset": str(steepest["asset_code"]) if steepest else None,
        },
    )


asset_demand_trend = _single_fn(asset_demand_trend_report, "fleet_demand_seconds", "demand_seconds")


asset_demand_trend_rows = _flat_rows_fn(
    "demand",
    "demand_seconds demand_asset_days rate share_percent reservations overbooked",
    customers=False,
    asset_first=True,
)
