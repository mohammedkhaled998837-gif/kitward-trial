"""Depot cancellation trend: is each depot losing more of its bookings?

The depot booking trend counts intake and the asset cancellation trend
reads the lost share per machine. This joins the two per depot: over
calendar months, what share of each depot's bookings -- counted in the
UTC month the reservation was created, whenever the hire falls --
ended cancelled or expired, and is that share rising or falling, with
released hire time and quoted value beside the rate. A booking belongs
to its first line's depot (depot code, then asset code), so depot
months sum to the fleet exactly; cross-depot hires count once, at the
first line's depot, and line-less bookings sit on an ``unattributed``
row shown only when one exists. Depot and category are current
register values; ``category_code`` narrows to bookings whose first
line is in it. Every reservation created in the half-open window
counts once, whatever its status, so lost (cancelled plus expired)
over all bookings has an honest denominator; drafts stay in it, shown
separately. Released seconds and lost quoted cents are the booking's
full hire length and quoted value, counted once at its depot.

Notice comes from the earliest ``reservation.cancelled`` audit row:
hire start less that instant, negative after the start; no audit row
is ``unknown_notice``, never an invented instant, and expired bookings
are not judged for notice. Short notice is under forty-eight hours.
Trend reads the monthly rate in percentage points over booked months
only -- a month with no bookings has no rate, never zero percent --
with an exact least-squares slope against calendar month index, so
gaps count: ``strong_worsening`` at five points a month, ``worsening``
at one, improvements mirrored, ``stable`` between, under three booked
months ``insufficient_data``, never booked ``no_bookings``. Halves and
momentum pool lost over bookings. Every depot appears zero-filled,
inactive included, with its register shape. Ten-year cap; ``limit``
caps the ranked list only. Read-only.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.asset_cancellation_trend import _LOST, DIRECTIONS, _total, _trend
from kitward.category_demand_trend import (
    _checked_limit,
    _percent,
)
from kitward.depot_cancellation_trend_cohort import blank as _blank
from kitward.depot_cancellation_trend_cohort import cohort as _cohort
from kitward.depot_cancellation_trend_entry import depot_entries as _depot_entries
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

Instant = datetime | str

__all__ = [
    "Instant",
    "depot_cancellation_trend",
    "depot_cancellation_trend_report",
    "depot_cancellation_trend_rows",
]


def depot_cancellation_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Cancellation trend per depot; read-only, zero-filled, ranked by lost."""
    starts, ends, segments, month_index, exposure, labels = _rate_window(starts_at, ends_at)
    category = require_code(category_code, field="category_code") if category_code else None
    _require_category_code(store, category)
    cap = _checked_limit(limit)
    cohort = _cohort(store, starts, ends, category, month_index)
    fleet_months = _cohort_fleet_months(
        _blank, cohort.values(), segments, union_keys=("customers", "assets")
    )
    fleet_trend = _trend(fleet_months, labels)
    depots = _depot_register(store, "fleet")
    shapes: list[dict[str, Any]] = [
        dict(
            **_depot_entry_head(depot),
            fleet_assets=int(depot["fleet_assets"]),
            rentable_assets=int(depot["rentable_assets"]),
        )
        for depot in depots
    ]
    if "unattributed" in cohort:
        shapes.append(
            dict(
                depot_code="unattributed",
                name="Unattributed",
                active=True,
                fleet_assets=0,
                rentable_assets=0,
            )
        )
    entries = _depot_entries(shapes, cohort, labels, int(fleet_trend["lost"]))
    fastest, worst = _finish_exact(
        entries,
        slope_key="_exact_slope",
        rate_key="_exact_rate",
        event_key="lost",
        eligible=lambda e: e["depot_code"] != "unattributed",
    )
    direction_counts = _direction_counts(entries, DIRECTIONS)
    complete = _complete_flags(segments)
    return {
        "starts_at": format_instant(starts),
        "ends_at": format_instant(ends),
        "category_code": category,
        "months": [
            {
                **_month_head(year, month, labels, exposure, pos, complete[pos]),
                "bookings": int(fleet_months[pos]["bookings"]),
                "lost": sum(int(fleet_months[pos][s]) for s in _LOST),
                "cancellation_rate_percent": _percent(
                    sum(int(fleet_months[pos][s]) for s in _LOST),
                    int(fleet_months[pos]["bookings"]),
                ),
                **_month_ints(fleet_months[pos], ("released_seconds", "quoted_lost_cents")),
            }
            for pos, (year, month, _) in enumerate(segments)
        ],
        "depots": _select_entries(entries, code_key="depot_code", wanted=None, limit=cap)[0],
        "totals": {
            "bookings": fleet_trend["bookings"],
            "lost": fleet_trend["lost"],
            "cancelled": _total(entries, "cancelled"),
            "expired": _total(entries, "expired"),
            "cancellation_rate_percent": fleet_trend["cancellation_rate_percent"],
            "released_seconds": _total(entries, "released_seconds"),
            "quoted_lost_cents": _total(entries, "quoted_lost_cents"),
            "unknown_notice": _total(entries, "unknown_notice"),
            "months_touched": len(segments),
            "complete_months": sum(complete),
            "depots": len(depots),
            "active_depots": sum(1 for shape in shapes if shape["active"]),
            "depots_with_cancellations": sum(
                1 for e in entries if int(e["lost"]) > 0 and e["depot_code"] != "unattributed"
            ),
            "unattributed_bookings": (
                _total(cohort["unattributed"], "bookings") if "unattributed" in cohort else 0
            ),
            "fleet_direction": fleet_trend["direction"],
            "fleet_slope_points_per_month": fleet_trend["slope_points_per_month"],
            "direction_counts": direction_counts,
            "fastest_worsening_depot": str(fastest["depot_code"]) if fastest else None,
            "highest_rate_depot": str(worst["depot_code"]) if worst else None,
        },
    }


depot_cancellation_trend = _rate_single_fn(
    depot_cancellation_trend_report, {"fleet_lost": "lost"}, head=("category_code",), pick=True
)


depot_cancellation_trend_rows = _scoped_rows_fn(
    "depot",
    "report is not a depot cancellation trend report",
    (
        "label",
        "bookings",
        "cancelled",
        "expired",
        "lost",
        "cancellation_rate_percent",
        "released_days",
        "quoted_lost_cents",
        "short_notice",
        "unknown_notice",
        "customers",
        "assets",
        "lines",
    ),
)
