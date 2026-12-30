"""Depot damage trend: is each depot's kit coming back damaged more often?

The asset damage trend reads the damaged share per machine and the
depot late trend reads late returns per depot. This joins the two
per depot: of the rentals returned in each UTC month, what share
came back with a positive damage charge for each depot, and is that
share rising or falling, with the money beside the rate. The cohort
is rentals whose ``returned_at`` falls in the half-open window,
whenever they were checked out. A rental belongs to its first
line's depot (depot code, then asset code), so depot months sum to
the fleet exactly; cross-depot hires count once, at the first
line's depot and at full value, and line-less rentals sit on an
``unattributed`` row shown only when one exists. Depot and category
are current register values; ``category_code`` narrows to rentals
whose first line is in it.

A return is ``damaged`` when its rental carries at least one
positive ``damage`` charge, whenever that charge was recorded --
the cohort reads the ledger as it stands now, so a charge booked
after the window for a return inside it still counts, and a later
credit shows beside the gross rather than erasing the incident.
Gross, credits (negative damage charges) and net stay apart, each
counted in full at the attributed depot. Damage already charged on
rentals still out at the window end is counted per depot beside
the trend -- open exposure, not history -- and never enters the
rate. Trend reads the monthly damage rate in percentage points
over returned months only -- a month with no returns has no rate,
never zero percent -- with an exact least-squares slope against
calendar month index, so gaps count: ``strong_worsening`` at five
points a month, ``worsening`` at one, improvements mirrored,
``stable`` between, under three returned months
``insufficient_data``, never returned ``no_returns``. Halves and
momentum pool damaged over returns. Every depot appears
zero-filled, inactive included, with its register shape. Ten-year
cap; ``limit`` caps the ranked list only. Read-only.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.asset_cancellation_trend import _total
from kitward.asset_damage_trend import _SEVERE_NET_CENTS, DIRECTIONS, _trend
from kitward.category_demand_trend import (
    _checked_limit,
    _percent,
)
from kitward.depot_damage_trend_cohort import blank as _blank
from kitward.depot_damage_trend_cohort import cohort as _cohort
from kitward.depot_damage_trend_cohort import open_damage as _open_damage
from kitward.depot_damage_trend_entry import depot_entries as _depot_entries
from kitward.scoped_trend_support import cohort_fleet_months as _cohort_fleet_months
from kitward.scoped_trend_support import complete_flags as _complete_flags
from kitward.scoped_trend_support import depot_entry_head as _depot_entry_head
from kitward.scoped_trend_support import depot_register as _depot_register
from kitward.scoped_trend_support import direction_counts as _direction_counts
from kitward.scoped_trend_support import finish_exact as _finish_exact
from kitward.scoped_trend_support import month_head as _month_head
from kitward.scoped_trend_support import month_ints as _month_ints
from kitward.scoped_trend_support import rate_window as _rate_window
from kitward.scoped_trend_support import require_category_code as _require_category_code
from kitward.scoped_trend_support import scoped_rate_single_fn as _rate_single_fn
from kitward.scoped_trend_support import scoped_rows_fn as _scoped_rows_fn
from kitward.scoped_trend_support import select_entries as _select_entries
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.validation import require_code

__all__ = [
    "Instant",
    "depot_damage_trend",
    "depot_damage_trend_report",
    "depot_damage_trend_rows",
]

Instant = datetime | str


def depot_damage_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Damage trend per depot; read-only, zero-filled, ranked by damaged."""
    starts, ends, segments, month_index, exposure, labels = _rate_window(starts_at, ends_at)
    category = require_code(category_code, field="category_code") if category_code else None
    _require_category_code(store, category)
    cap = _checked_limit(limit)
    cohort = _cohort(store, starts, ends, category, month_index)
    open_damage = _open_damage(store, ends, category)
    fleet_months = _cohort_fleet_months(
        _blank,
        cohort.values(),
        segments,
        union_keys=("customers", "assets"),
        max_keys=("max_net_cents",),
    )
    fleet_trend = _trend(fleet_months, labels)
    fleet_net = _total(fleet_months, "net_cents")
    depots = _depot_register(store, "fleet")
    shapes: list[dict[str, Any]] = [
        dict(
            **_depot_entry_head(depot),
            fleet_assets=int(depot["fleet_assets"]),
            rentable_assets=int(depot["rentable_assets"]),
        )
        for depot in depots
    ]
    if "unattributed" in cohort or "unattributed" in open_damage:
        shapes.append(
            dict(
                depot_code="unattributed",
                name="Unattributed",
                active=True,
                fleet_assets=0,
                rentable_assets=0,
            )
        )
    entries = _depot_entries(
        shapes, cohort, open_damage, labels, int(fleet_trend["damaged"]), fleet_net
    )
    fastest, worst = _finish_exact(
        entries,
        slope_key="_exact_slope",
        rate_key="_exact_rate",
        event_key="damaged",
        eligible=lambda e: e["depot_code"] != "unattributed",
    )
    direction_counts = _direction_counts(entries, DIRECTIONS)
    complete = _complete_flags(segments)
    return {
        "starts_at": format_instant(starts),
        "ends_at": format_instant(ends),
        "category_code": category,
        "severe_net_cents": _SEVERE_NET_CENTS,
        "months": [
            {
                **_month_head(year, month, labels, exposure, pos, complete[pos]),
                **_month_ints(fleet_months[pos], ("returns", "damaged")),
                "damage_rate_percent": _percent(
                    int(fleet_months[pos]["damaged"]), int(fleet_months[pos]["returns"])
                ),
                **_month_ints(fleet_months[pos], ("gross_cents", "credits_cents", "net_cents")),
            }
            for pos, (year, month, _) in enumerate(segments)
        ],
        "depots": _select_entries(entries, code_key="depot_code", wanted=None, limit=cap)[0],
        "totals": {
            "returns": fleet_trend["returns"],
            "damaged": fleet_trend["damaged"],
            "clean": fleet_trend["clean"],
            "damage_rate_percent": fleet_trend["damage_rate_percent"],
            "charges": _total(entries, "charges"),
            "gross_cents": _total(entries, "gross_cents"),
            "credits_cents": _total(entries, "credits_cents"),
            "net_cents": _total(entries, "net_cents"),
            "severe": _total(entries, "severe"),
            "open_damaged": _total(entries, "open_damaged"),
            "open_net_cents": _total(entries, "open_net_cents"),
            "months_touched": len(segments),
            "complete_months": sum(complete),
            "depots": len(depots),
            "active_depots": sum(1 for depot in depots if depot["active"]),
            "depots_with_damage": sum(
                1 for e in entries if int(e["damaged"]) > 0 and e["depot_code"] != "unattributed"
            ),
            "unattributed_returns": (
                _total(cohort["unattributed"], "returns") if "unattributed" in cohort else 0
            ),
            "fleet_direction": fleet_trend["direction"],
            "fleet_slope_points_per_month": fleet_trend["slope_points_per_month"],
            "direction_counts": direction_counts,
            "fastest_worsening_depot": str(fastest["depot_code"]) if fastest else None,
            "highest_rate_depot": str(worst["depot_code"]) if worst else None,
        },
    }


depot_damage_trend = _rate_single_fn(
    depot_damage_trend_report, {"fleet_damaged": "damaged"}, head=("category_code",), pick=True
)


depot_damage_trend_rows = _scoped_rows_fn(
    "depot",
    "report is not a depot damage trend report",
    (
        "label",
        "returns",
        "damaged",
        "clean",
        "damage_rate_percent",
        "charges",
        "gross_cents",
        "credits_cents",
        "net_cents",
        "max_net_cents",
        "severe",
        "customers",
        "assets",
        "lines",
    ),
)
