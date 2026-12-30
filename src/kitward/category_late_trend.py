"""Category late trend: which kinds of kit keep coming back late?

The asset late trend reads the billable-late share per machine and
the category cancellation trend reads lost bookings per category.
This joins the two per category: of the rentals returned in each
UTC month, what share came back billably late for each category,
and is that share rising or falling, with late asset-days, raw
overrun and money beside the rate. The cohort is rentals whose
``returned_at`` falls in the half-open window, whenever they were
checked out or due. A rental counts once per category it touches
and once in the fleet month, so a generator-and-drill hire is one
return for each category and one for the fleet; ``lines`` beside
the count is the asset lines behind it. Line-less returned rentals
are unattributed, never invented into a category. Two lateness
figures stay apart, as in the asset report: ``late_seconds`` is
asset-seconds of raw overrun past due, floored at zero, and
``late_days`` is asset-days of the billable figure the return path
computes, whole days past due plus the two-hour grace, rounded up,
per line -- so categories sum to the fleet on both. A return is
``late`` at one billable day or more, ``within_grace`` after due
but inside grace, ``early`` before due, ``on_time`` at or before
due. Expected cents are billable days times each line's
snapshotted daily rate; charged cents are the ledger's ``late``
charges split evenly across lines, remainder on the first line by
depot then asset code, the house split rule, and a category
collects its lines' shares, so category shares plus the
unattributed charge reconcile to the fleet. Variance (charged
less expected) is reported, never explained away. Rentals still
out past due at the window end are counted per category beside
the trend -- the live chase list, not history -- and never enter
the rate. Trend reads the monthly late rate in percentage points
over returned months only -- a month with no returns has no rate,
never zero percent -- with an exact least-squares slope against
calendar month index, so gaps count: ``strong_worsening`` at five
points a month, ``worsening`` at one, improvements mirrored,
``stable`` between, under three returned months
``insufficient_data``, never returned ``no_returns``. Halves and
momentum pool late over returns. Every category appears
zero-filled; category/depot are current register values and the
depot filter narrows to rentals with a line homed there.
Ten-year cap; ``limit`` caps the ranked list only. Read-only.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.asset_cancellation_trend import _total
from kitward.asset_late_trend import DIRECTIONS, _trend
from kitward.category_demand_trend import (
    MONTH_NAMES,
    _checked_limit,
    _full_month_seconds,
    _percent,
)
from kitward.category_late_trend_cohort import collect as _collect
from kitward.category_late_trend_cohort import still_out as _still_out
from kitward.category_late_trend_entry import category_entries as _category_entries
from kitward.rentals import LATE_GRACE
from kitward.scoped_trend_support import depot_filter as _depot_filter
from kitward.scoped_trend_support import direction_counts as _direction_counts
from kitward.scoped_trend_support import finish_exact as _finish_exact
from kitward.scoped_trend_support import rate_window as _rate_window
from kitward.scoped_trend_support import scoped_rate_single_fn as _rate_single_fn
from kitward.scoped_trend_support import scoped_rows_fn as _scoped_rows_fn
from kitward.store import Store
from kitward.timeparse import format_instant

Instant = datetime | str

__all__ = [
    "Instant",
    "category_late_trend",
    "category_late_trend_report",
    "category_late_trend_rows",
]


def category_late_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    depot_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Late trend per category; read-only, zero-filled, ranked by late."""
    starts, ends, segments, month_index, exposure, labels = _rate_window(starts_at, ends_at)
    depot = _depot_filter(store, depot_code)
    cap = _checked_limit(limit)
    by_category, fleet, unattributed = _collect(store, starts, ends, month_index, depot)
    still_out, fleet_still_out = _still_out(store, ends, depot)
    attributed_late = sum(_total(months, "late") for months in by_category.values())
    fleet_trend = _trend(fleet, labels)
    register = store.fetch_all(
        "SELECT categories.code AS code, COUNT(assets.id) AS assets, "
        "SUM(CASE WHEN assets.status NOT IN ('retired', 'lost') THEN 1 ELSE 0 END) "
        "AS rentable FROM categories "
        "LEFT JOIN assets ON assets.category_id = categories.id "
        "GROUP BY categories.code ORDER BY categories.code"
    )
    entries = _category_entries(
        register, by_category, len(segments), labels, attributed_late, still_out
    )
    fastest, worst = _finish_exact(
        entries, slope_key="_exact_slope", rate_key="_exact_rate", event_key="late"
    )
    direction_counts = _direction_counts(entries, DIRECTIONS)
    return {
        "starts_at": format_instant(starts),
        "ends_at": format_instant(ends),
        "depot_code": depot,
        "grace_seconds": int(LATE_GRACE.total_seconds()),
        "months": [
            {
                "year": year,
                "month": month,
                "name": MONTH_NAMES[month - 1],
                "label": labels[pos],
                "exposure_seconds": exposure[pos],
                "complete": exposure[pos] == _full_month_seconds(year, month),
                "returns": int(fleet[pos]["returns"]),
                "lines": int(fleet[pos]["lines"]),
                "late": int(fleet[pos]["late"]),
                "late_rate_percent": _percent(int(fleet[pos]["late"]), int(fleet[pos]["returns"])),
                "late_days": int(fleet[pos]["late_days"]),
                "expected_cents": int(fleet[pos]["expected_cents"]),
                "charged_cents": int(fleet[pos]["charged_cents"]),
                "unattributed_returns": int(unattributed[pos]["returns"]),
                "unattributed_late": int(unattributed[pos]["late"]),
            }
            for pos, (year, month, _) in enumerate(segments)
        ],
        "categories": entries[:cap] if cap is not None else entries,
        "totals": {
            "returns": fleet_trend["returns"],
            "attributed_returns": sum(int(e["returns"]) for e in entries),
            "unattributed_returns": _total(unattributed, "returns"),
            "unattributed_late": _total(unattributed, "late"),
            "unattributed_charged_cents": _total(unattributed, "charged_cents"),
            "lines": _total(fleet, "lines"),
            "late": fleet_trend["late"],
            "attributed_late": attributed_late,
            "within_grace": _total(fleet, "within_grace"),
            "early": _total(fleet, "early"),
            "on_time": _total(fleet, "on_time"),
            "late_rate_percent": fleet_trend["late_rate_percent"],
            "late_days": _total(fleet, "late_days"),
            "late_seconds": _total(fleet, "late_seconds"),
            "expected_cents": _total(fleet, "expected_cents"),
            "charged_cents": _total(fleet, "charged_cents"),
            "charged_share_cents": sum(int(e["charged_cents"]) for e in entries),
            "variance_cents": _total(fleet, "charged_cents") - _total(fleet, "expected_cents"),
            "still_out_overdue": fleet_still_out["still_out_overdue"],
            "attributed_still_out_overdue": sum(int(e["still_out_overdue"]) for e in entries),
            "still_out_billable": fleet_still_out["still_out_billable"],
            "months_touched": len(segments),
            "complete_months": sum(
                1
                for pos, (year, month, _) in enumerate(segments)
                if exposure[pos] == _full_month_seconds(year, month)
            ),
            "categories": len(entries),
            "categories_with_late": sum(1 for e in entries if int(e["late"]) > 0),
            "fleet_direction": fleet_trend["direction"],
            "fleet_slope_points_per_month": fleet_trend["slope_points_per_month"],
            "direction_counts": direction_counts,
            "fastest_worsening_category": str(fastest["category_code"]) if fastest else None,
            "highest_rate_category": str(worst["category_code"]) if worst else None,
        },
    }


category_late_trend = _rate_single_fn(
    category_late_trend_report,
    {"fleet_late": "late"},
    head=("depot_code",),
    pick=True,
    exists=True,
)


category_late_trend_rows = _scoped_rows_fn(
    "category",
    "report is not a category late trend report",
    (
        "label",
        "returns",
        "lines",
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
    ),
    entries_key="categories",
)
