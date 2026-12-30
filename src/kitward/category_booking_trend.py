"""Category booking trend: is booking intake rising per category?

Demand trend measures hire time overlapping a window; this measures
the earlier question -- bookings *created* in each calendar month, by
the categories they touch -- so a filling or emptying order book is
visible before the hires land. The cohort is reservations created in
the half-open window, whatever their current status, so conversion
(confirmed plus fulfilled) and cancellation rates have an honest
denominator; a booking created before the window is not pulled in
because its hire falls inside it.

A booking touching two categories counts once in each and once in
the fleet month; share reads against attributed bookings (the sum
over categories), so shares sum to one hundred. Quoted cents split
evenly across lines, remainder on the first line by depot then asset
code (the house split rule), and a category collects its lines'
shares: category quoted sums to fleet quoted less line-less
bookings, shown as unattributed, never invented into a category.
Converted, draft and lost (cancelled plus expired) quoted shares
partition category quoted exactly. Lead time is hire start less
creation; duration is the hire window.

Trend reads bookings per day, never raw counts, so February and
partial edge months are not punished for being short: exact
least-squares slope against month index, direction versus the
exposure-weighted mean (``strong_growth`` at five percent of the
mean per month, ``growing`` at one, declines mirrored), halves and
share shift, recent momentum, volatility, peak/trough by rate.
Under three months is ``insufficient_data``; no bookings is
``no_bookings``; a change against zero is ``None``. Category/depot
are current register values; the depot filter narrows to bookings
with a line homed there. Ten-year cap; ``limit`` caps the list
only. Read-only.
"""

from __future__ import annotations

from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward.category_booking_trend_cohort import STATUSES
from kitward.category_booking_trend_cohort import collect as _collect
from kitward.category_booking_trend_entry import category_entries as _category_entries
from kitward.category_booking_trend_reading import month_view as _month_view
from kitward.category_booking_trend_reading import trend as _trend
from kitward.category_demand_trend import (
    MONTH_NAMES,
    _checked_limit,
    _full_month_seconds,
    _percent,
    _rounded,
)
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
    "DIRECTIONS",
    "STATUSES",
    "Instant",
    "category_booking_trend",
    "category_booking_trend_report",
    "category_booking_trend_rows",
]

DIRECTIONS = (
    "strong_growth",
    "growing",
    "stable",
    "declining",
    "strong_decline",
    "insufficient_data",
    "no_bookings",
)


def category_booking_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    depot_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Booking-intake trend per category over a window of months.

    Read-only; every category zero-filled, ranked by bookings, then
    quoted cents, then code. ``limit`` caps the list only.
    """
    starts, ends, segments, month_index, exposure, labels = _rate_window(starts_at, ends_at)
    depot = _depot_filter(store, depot_code)
    cap = _checked_limit(limit)
    by_category, fleet, unattributed = _collect(store, starts, ends, month_index, depot)
    attributed = [
        sum(buckets[pos]["bookings"] for buckets in by_category.values())
        for pos in range(len(segments))
    ]
    codes = [
        str(row["code"]) for row in store.fetch_all("SELECT code FROM categories ORDER BY code")
    ]
    entries = _category_entries(
        codes,
        by_category,
        month_count=len(segments),
        exposure=exposure,
        attributed=attributed,
        labels=labels,
    )
    fastest, steepest = _finish_exact(
        entries,
        slope_key="_exact_slope_share",
        eligible=lambda e: len(segments) >= 3,
        drop_keys=("_exact_share_shift",),
    )
    direction_counts = _direction_counts(entries, DIRECTIONS)
    fleet_counts = [int(bucket["bookings"]) for bucket in fleet]
    fleet_trend = _trend(fleet_counts, exposure, attributed, labels)
    fleet_statuses = {
        status: sum(int(bucket["statuses"][status]) for bucket in fleet) for status in STATUSES
    }
    fleet_customers: set[int] = set()
    for bucket in fleet:
        fleet_customers |= bucket["customers"]
    months = []
    for pos, (year, month, _) in enumerate(segments):
        view = dict(year=year, month=month, name=MONTH_NAMES[month - 1])
        view.update(exposure_seconds=exposure[pos])
        view.update(complete=exposure[pos] == _full_month_seconds(year, month))
        view.update(_month_view(fleet[pos], labels[pos], attributed[pos]))
        view.update(share_percent=None, attributed_bookings=attributed[pos])
        view.update(unattributed_bookings=int(unattributed[pos]["bookings"]))
        view.update(rate=_rounded(Fraction(fleet_counts[pos] * 86400, exposure[pos]), "0.0001"))
        months.append(view)
    converted = fleet_statuses["confirmed"] + fleet_statuses["fulfilled"]
    totals: dict[str, Any] = dict(bookings=sum(fleet_counts), attributed_bookings=sum(attributed))
    totals.update(unattributed_bookings=sum(int(b["bookings"]) for b in unattributed))
    totals.update(unattributed_quoted_cents=sum(int(b["quoted_cents"]) for b in unattributed))
    totals.update(lines=sum(int(b["lines"]) for b in fleet), customers=len(fleet_customers))
    totals.update(fleet_statuses)
    totals.update(converted=converted, conversion_percent=_percent(converted, sum(fleet_counts)))
    totals.update(cancellation_percent=_percent(fleet_statuses["cancelled"], sum(fleet_counts)))
    totals.update(quoted_cents=sum(int(b["quoted_cents"]) for b in fleet))
    totals.update(quoted_share_cents=sum(int(e["quoted_cents"]) for e in entries))
    totals.update(
        months_touched=len(segments),
        complete_months=sum(1 for m in months if m["complete"]),
    )
    totals.update(categories=len(codes))
    totals.update(categories_with_bookings=sum(1 for e in entries if int(e["bookings"]) > 0))
    totals.update(fleet_direction=fleet_trend["direction"])
    totals.update(
        fleet_slope_bookings_per_day_per_month=fleet_trend["slope_bookings_per_day_per_month"]
    )
    totals.update(fleet_slope_percent_of_mean=fleet_trend["slope_percent_of_mean"])
    totals.update(direction_counts=direction_counts)
    totals.update(fastest_growing_category=str(fastest["category_code"]) if fastest else None)
    totals.update(steepest_declining_category=str(steepest["category_code"]) if steepest else None)
    return dict(
        starts_at=format_instant(starts),
        ends_at=format_instant(ends),
        depot_code=depot,
        months=months,
        categories=entries[:cap] if cap is not None else entries,
        totals=totals,
    )


category_booking_trend = _rate_single_fn(
    category_booking_trend_report,
    {"fleet_bookings": "bookings", "attributed_bookings": "attributed_bookings"},
    head=("depot_code",),
    pick=True,
    exists=True,
)


category_booking_trend_rows = _scoped_rows_fn(
    "category",
    "report is not a category booking trend report",
    (
        "label",
        "bookings",
        "lines",
        "customers",
        "converted",
        "conversion_percent",
        "cancelled",
        "rate",
        "share_percent",
        "quoted_cents",
    ),
    entries_key="categories",
)
