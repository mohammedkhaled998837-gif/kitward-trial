"""Depot late trend: is each depot getting its kit back later?

The asset late trend reads the late share per machine and the depot
cancellation trend reads lost bookings per depot. This joins the two
per depot: of the rentals returned in each UTC month, what share
came back billably late for each depot, and is that share rising or
falling, with late days, raw overrun and money beside the rate. The
cohort is rentals whose ``returned_at`` falls in the half-open
window, whenever they were checked out or due. A rental belongs to
its first line's depot (depot code, then asset code), so depot
months sum to the fleet exactly; cross-depot hires count once, at
the first line's depot, and line-less rentals sit on an
``unattributed`` row shown only when one exists. Depot and category
are current register values; ``category_code`` narrows to rentals
whose first line is in it.

Two lateness figures stay apart, as in the asset report:
``late_seconds`` is the raw overrun past due, floored at zero;
``late_days`` is the billable figure the return path computes, whole
days past due plus the two-hour grace, rounded up. A return is
``late`` at one billable day or more, ``within_grace`` after due but
inside grace, ``early`` before due, ``on_time`` at or before due.
Expected cents are billable days times the summed snapshotted daily
rates of the rental's lines; charged cents are the ledger's ``late``
charges in full, so variance (charged less expected) is reported,
never explained away. Rentals still out past due at the window end
are counted per depot beside the trend -- the live chase list, not
history -- and never enter the rate. Trend reads the monthly late
rate in percentage points over returned months only -- a month with
no returns has no rate, never zero percent -- with an exact
least-squares slope against calendar month index, so gaps count:
``strong_worsening`` at five points a month, ``worsening`` at one,
improvements mirrored, ``stable`` between, under three returned
months ``insufficient_data``, never returned ``no_returns``. Halves
and momentum pool late over returns. Every depot appears
zero-filled, inactive included, with its register shape. Ten-year
cap; ``limit`` caps the ranked list only. Read-only.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.asset_cancellation_trend import _total
from kitward.asset_late_trend import DIRECTIONS, _trend
from kitward.category_demand_trend import (
    _checked_limit,
    _percent,
)
from kitward.depot_late_trend_cohort import blank as _blank
from kitward.depot_late_trend_cohort import cohort as _cohort
from kitward.depot_late_trend_cohort import grouped as _grouped
from kitward.depot_late_trend_cohort import still_out as _still_out
from kitward.depot_late_trend_entry import depot_entries as _depot_entries
from kitward.rentals import LATE_GRACE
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
    "_blank",
    "_cohort",
    "_grouped",
    "_still_out",
    "depot_late_trend",
    "depot_late_trend_report",
    "depot_late_trend_rows",
]


def depot_late_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Late trend per depot; read-only, zero-filled, ranked by late."""
    starts, ends, segments, month_index, exposure, labels = _rate_window(starts_at, ends_at)
    category = require_code(category_code, field="category_code") if category_code else None
    _require_category_code(store, category)
    cap = _checked_limit(limit)
    cohort = _cohort(store, starts, ends, category, month_index)
    still_out = _still_out(store, ends, category)
    fleet_months = _cohort_fleet_months(
        _blank,
        cohort.values(),
        segments,
        union_keys=("customers", "assets"),
        max_keys=("max_late_days",),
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
    if "unattributed" in cohort or "unattributed" in still_out:
        shapes.append(
            dict(
                depot_code="unattributed",
                name="Unattributed",
                active=True,
                fleet_assets=0,
                rentable_assets=0,
            )
        )
    entries = _depot_entries(shapes, cohort, still_out, labels, int(fleet_trend["late"]))
    fastest, worst = _finish_exact(
        entries,
        slope_key="_exact_slope",
        rate_key="_exact_rate",
        event_key="late",
        eligible=lambda e: e["depot_code"] != "unattributed",
    )
    direction_counts = _direction_counts(entries, DIRECTIONS)
    complete = _complete_flags(segments)
    return {
        "starts_at": format_instant(starts),
        "ends_at": format_instant(ends),
        "category_code": category,
        "grace_seconds": int(LATE_GRACE.total_seconds()),
        "months": [
            {
                **_month_head(year, month, labels, exposure, pos, complete[pos]),
                **_month_ints(fleet_months[pos], ("returns", "late")),
                "late_rate_percent": _percent(
                    int(fleet_months[pos]["late"]), int(fleet_months[pos]["returns"])
                ),
                **_month_ints(fleet_months[pos], ("late_days", "expected_cents", "charged_cents")),
            }
            for pos, (year, month, _) in enumerate(segments)
        ],
        "depots": _select_entries(entries, code_key="depot_code", wanted=None, limit=cap)[0],
        "totals": {
            "returns": fleet_trend["returns"],
            "late": fleet_trend["late"],
            "within_grace": _total(entries, "within_grace"),
            "early": _total(entries, "early"),
            "on_time": _total(entries, "on_time"),
            "late_rate_percent": fleet_trend["late_rate_percent"],
            "late_days": _total(entries, "late_days"),
            "late_seconds": _total(entries, "late_seconds"),
            "expected_cents": _total(entries, "expected_cents"),
            "charged_cents": _total(entries, "charged_cents"),
            "variance_cents": _total(entries, "variance_cents"),
            "still_out_overdue": _total(entries, "still_out_overdue"),
            "still_out_billable": _total(entries, "still_out_billable"),
            "months_touched": len(segments),
            "complete_months": sum(complete),
            "depots": len(depots),
            "active_depots": sum(1 for depot in depots if depot["active"]),
            "depots_with_late": sum(
                1 for e in entries if int(e["late"]) > 0 and e["depot_code"] != "unattributed"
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


depot_late_trend = _rate_single_fn(
    depot_late_trend_report, {"fleet_late": "late"}, head=("category_code",), pick=True
)


depot_late_trend_rows = _scoped_rows_fn(
    "depot",
    "report is not a depot late trend report",
    (
        "label",
        "returns",
        "late",
        "within_grace",
        "early",
        "on_time",
        "late_rate_percent",
        "late_days",
        "late_seconds",
        "max_late_days",
        "expected_cents",
        "charged_cents",
        "customers",
        "assets",
        "lines",
    ),
)
