"""Kit demand trend: is each kit's demand rising or fading?

Kit utilisation reads complete weeks against capacity, and kit revenue
reads billed months. This report answers the direction question for
demand itself: over calendar months, is each kit's demand trending
up, holding, or falling away, how fast, and is it gaining or losing
share of kit-attributed demand while it does so? Demand is gross
clipped component-seconds of ``confirmed`` and ``fulfilled`` lines
overlapping the half-open window: drafts, cancellations and expiries
never held an asset, endpoint touches contribute nothing, and two
lines on one component both count. Each second is attributed to the
UTC month it falls in, splitting lines at month boundaries, so kit
months sum to the kit total exactly. Membership is the current
register, so an asset in two kits counts in both; fleet demand is
therefore kit-attributed and shares sum to one hundred, while
``distinct_component_demand_seconds`` counts each component asset in
any kit once, beside it. A reservation touching every component in a
month is whole-kit that month, one touching some is partial.

Trend is read on the monthly **rate** -- demand over exposure seconds
that month, component-days demanded per day -- never raw monthly
seconds, so February and partial edge months are not punished. The
slope is an exact least-squares fit of rate against month index;
direction compares it with the exposure-weighted mean rate:
``strong_growth`` at five percent of the mean per month, ``growing``
at one percent, declines mirrored, ``stable`` between. Under three
touched months is ``insufficient_data``; no demand is ``no_demand``.
First half against second half (an odd middle month in neither)
gives rate change, share in each half, and share shift in points.
Recent momentum compares the last three months with the three
before, ``None`` under six; volatility is the population standard
deviation of monthly rates with its coefficient of variation. A
change against a zero earlier rate is ``None``, never invented
infinity. Peak and trough read the rate, ties earliest. The window
is capped at ten years; ``kit_code`` lists only that kit at its
fleet rank and ``limit`` caps the ranked list only. Read-only.
"""

from __future__ import annotations

from calendar import month_name
from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward.category_demand_trend import _full_month_seconds
from kitward.kit_demand_trend_cohort import load as _load
from kitward.kit_demand_trend_cohort import month_segments as _month_segments
from kitward.kit_demand_trend_reading import DIRECTIONS
from kitward.kit_demand_trend_reading import change_percent as _change_percent
from kitward.kit_demand_trend_reading import percent as _percent
from kitward.kit_demand_trend_reading import reasons as _reasons
from kitward.kit_demand_trend_reading import rounded as _rounded
from kitward.kit_demand_trend_reading import slope as _slope
from kitward.kit_demand_trend_reading import trend as _trend
from kitward.scoped_trend_support import complete_flags as _complete_flags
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
from kitward.validation import require_code

Instant = datetime | str
MONTH_NAMES = tuple(month_name[1:])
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
    "_reasons",
    "_rounded",
    "_slope",
    "_trend",
    "kit_demand_trend",
    "kit_demand_trend_report",
    "kit_demand_trend_rows",
]
_UNRENTABLE = ("retired", "lost")


def kit_demand_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    kit_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Demand trend per kit over a window of calendar months.

    Read-only; every kit zero-filled, ranked by demand then code.
    ``kit_code`` lists only that kit at its fleet rank; totals and
    fleet months always cover every kit.
    """
    starts, ends, segments, _month_index, exposure, labels = _rate_window(
        starts_at, ends_at, moment_fn=_moment
    )
    cap = _checked_limit(limit)
    wanted = require_code(kit_code, field="kit_code") if kit_code is not None else None
    count = len(segments)

    cohort = _load(store, starts, ends, segments, wanted)
    kits = cohort.kits
    components = cohort.components
    kits_of_asset = cohort.kits_of_asset
    demand = cohort.demand
    lines = cohort.lines
    seen = cohort.seen
    distinct_demand = cohort.distinct_demand
    fleet_seen = cohort.fleet_seen

    fleet_demand = [sum(series[pos] for series in demand.values()) for pos in range(count)]
    fleet_total = sum(fleet_demand)
    entries: list[dict[str, Any]] = []
    for kit in kits:
        kit_id = int(kit["id"])
        members = components[kit_id]
        component_ids = {int(member["asset_id"]) for member in members}
        series = demand[kit_id]
        trend = _trend(series, exposure, fleet_demand, labels)
        month_rows: list[dict[str, Any]] = []
        for pos in range(count):
            touching = seen[kit_id][pos]
            whole = sum(1 for assets in touching.values() if assets == component_ids)
            month_rows.append(
                {
                    "label": labels[pos],
                    "demand_seconds": series[pos],
                    "demand_component_days": _rounded(Fraction(series[pos], 86400), "0.0001"),
                    "rate": _rounded(Fraction(series[pos], exposure[pos]), "0.0001"),
                    "share_percent": _percent(series[pos], fleet_demand[pos]),
                    "reservations": len(touching),
                    "whole_kit_reservations": whole if component_ids else 0,
                    "partial_reservations": len(touching) - whole if component_ids else 0,
                    "reservation_lines": lines[kit_id][pos],
                    "active_components": len(
                        set().union(*touching.values()) if touching else set()
                    ),
                }
            )
        entry: dict[str, Any] = {
            "kit_code": str(kit["code"]),
            "kit_name": str(kit["name"]),
            "component_count": len(members),
            "empty": not members,
            "has_unrentable_component": any(
                str(member["status"]) in _UNRENTABLE for member in members
            ),
            "months_touched": count,
            "share_percent": _percent(trend["demand_seconds"], fleet_total),
            "reservations": len(set().union(*(s.keys() for s in seen[kit_id]))),
            "whole_kit_reservations": sum(int(row["whole_kit_reservations"]) for row in month_rows),
            "partial_reservations": sum(int(row["partial_reservations"]) for row in month_rows),
            **trend,
            "months": month_rows,
        }
        entry["reasons"] = _reasons(entry)
        entries.append(entry)
    entries = _rank_entries(
        entries, lambda entry: (-int(entry["demand_seconds"]), str(entry["kit_code"]))
    )
    fastest, steepest = _finish_exact(
        entries,
        slope_key="_exact_slope_share",
        eligible=lambda e: count >= 3,
        drop_keys=("_exact_share_shift",),
    )
    direction_counts = _direction_counts(entries, DIRECTIONS)
    fleet_trend = _trend(fleet_demand, exposure, fleet_demand, labels)
    shown, _truncated = _select_entries(entries, code_key="kit_code", wanted=wanted, limit=cap)
    return {
        "starts_at": format_instant(starts),
        "ends_at": format_instant(ends),
        "months": [
            {
                **_month_head(year, month, labels, exposure, pos),
                "demand_seconds": fleet_demand[pos],
                "demand_component_days": _rounded(Fraction(fleet_demand[pos], 86400), "0.0001"),
                "distinct_component_demand_seconds": distinct_demand[pos],
                "rate": _rounded(Fraction(fleet_demand[pos], exposure[pos]), "0.0001"),
                "reservations": len(fleet_seen[pos]),
                "active_kits": sum(1 for e in entries if e["months"][pos]["demand_seconds"] > 0),
            }
            for pos, (year, month, _) in enumerate(segments)
        ],
        "kits": shown,
        "totals": {
            "demand_seconds": fleet_total,
            "demand_component_days": _rounded(Fraction(fleet_total, 86400), "0.0001"),
            "distinct_component_demand_seconds": sum(distinct_demand),
            "distinct_component_assets": len(kits_of_asset),
            "months_touched": count,
            "complete_months": sum(_complete_flags(segments)),
            "kits": len(entries),
            "kits_with_demand": sum(1 for e in entries if int(e["demand_seconds"]) > 0),
            "empty_kits": sum(1 for e in entries if e["empty"]),
            "fleet_direction": fleet_trend["direction"],
            "fleet_slope_rate_per_month": fleet_trend["slope_rate_per_month"],
            "fleet_slope_percent_of_mean": fleet_trend["slope_percent_of_mean"],
            "direction_counts": direction_counts,
            "fastest_growing_kit": str(fastest["kit_code"]) if fastest else None,
            "steepest_declining_kit": str(steepest["kit_code"]) if steepest else None,
        },
    }


kit_demand_trend = _rate_single_fn(
    kit_demand_trend_report,
    {
        "fleet_demand_seconds": "demand_seconds",
        "distinct_component_demand_seconds": "distinct_component_demand_seconds",
    },
)


kit_demand_trend_rows = _scoped_rows_fn(
    "kit",
    "report is not a kit demand trend report",
    (
        "label",
        "demand_seconds",
        "demand_component_days",
        "rate",
        "share_percent",
        "reservations",
        "whole_kit_reservations",
        "partial_reservations",
        "reservation_lines",
        "active_components",
    ),
)
