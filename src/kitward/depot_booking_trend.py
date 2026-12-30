"""Depot booking trend: is each depot taking more bookings over time?

Between depot demand trend (booked asset-seconds) and the booking
funnel (one cohort's conversion): over calendar months, how many
bookings was each depot *taking* -- reservations created in the month,
whatever happened later -- is intake rising or fading, gaining or
losing fleet share? A booking belongs to its creation month (UTC) and
first line's depot (depot code, then asset code), so depot months sum
to the fleet exactly; cross-depot hires count once, line-less bookings
sit on an ``unattributed`` row shown only when one exists.
Depot/category are current register values; ``category_code`` narrows
to bookings whose first line is in it. Beside intake, each month
carries the cohort's fate: confirmed (status, confirmation audit, or
rental), checked out, returned, mutually exclusive outcomes (a rental
wins over status), snapshotted quoted cents; deposits never appear.
Trend reads monthly **rate** (bookings per exposure day), never raw
counts. Exact least-squares slope vs exposure-weighted mean:
``strong_growth`` >=5% of mean/month, ``growing`` >=1%, declines
mirrored, ``stable`` between, ``insufficient_data`` under three months,
``no_bookings`` when quiet. Halves (odd middle in neither), momentum
(last three vs prior three, ``None`` under six), CV, peak/trough by
rate, change against zero ``None``. Every depot zero-filled; ten-year
cap; ``limit`` caps the ranked list only.
"""

from __future__ import annotations

from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward.depot_booking_trend_cohort import blank_month as _blank_month
from kitward.depot_booking_trend_cohort import cohort as _cohort
from kitward.depot_booking_trend_entry import depot_entries as _depot_entries
from kitward.depot_booking_trend_reading import BOOKING_DIRECTIONS as _BOOKING_DIRECTIONS
from kitward.depot_booking_trend_reading import trend as _trend
from kitward.depot_demand_trend import (
    _checked_limit,
    _moment,
    _percent,
    _rounded,
)
from kitward.scoped_trend_support import cohort_fleet_months as _cohort_fleet_months
from kitward.scoped_trend_support import complete_flags as _complete_flags
from kitward.scoped_trend_support import depot_entry_head as _depot_entry_head
from kitward.scoped_trend_support import depot_register as _depot_register
from kitward.scoped_trend_support import direction_counts as _direction_counts
from kitward.scoped_trend_support import finish_exact as _finish_exact
from kitward.scoped_trend_support import month_head as _month_head
from kitward.scoped_trend_support import month_sums as _month_sums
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
    "depot_booking_trend",
    "depot_booking_trend_report",
    "depot_booking_trend_rows",
]

_ROW_KEYS = (
    "bookings",
    "confirmed",
    "checked_out",
    "returned",
    "cancelled",
    "expired",
    "quoted_cents",
    "rate_bookings_per_day",
    "share_percent",
    "confirmation_rate_percent",
    "cancellation_rate_percent",
)


def depot_booking_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    starts, ends, segments, month_index, exposure, labels = _rate_window(
        starts_at, ends_at, moment_fn=_moment
    )
    category = require_code(category_code, field="category_code") if category_code else None
    _require_category_code(store, category)
    cap = _checked_limit(limit)
    cohort = _cohort(store, starts, ends, category)
    by_depot: dict[str, list[dict[str, int]]] = {}
    for booking in cohort:
        months = by_depot.setdefault(str(booking["depot_code"]), [_blank_month() for _ in segments])
        bucket = months[month_index[booking["month"]]]
        bucket["bookings"] += 1
        bucket[str(booking["outcome"])] += 1
        bucket["quoted_cents"] += int(booking["quoted_cents"])
        # "returned" is counted once, as its outcome above.
        for key in ("confirmed", "checked_out"):
            if booking[key]:
                bucket[key] += 1
        if booking["confirmed"]:
            bucket["confirmed_quoted_cents"] += int(booking["quoted_cents"])
    fleet_months = _cohort_fleet_months(_blank_month, by_depot.values(), segments)
    fleet_bookings = [bucket["bookings"] for bucket in fleet_months]
    fleet_total = sum(fleet_bookings)
    depots = _depot_register(store, "fleet")
    shapes: list[dict[str, Any]] = [
        dict(
            **_depot_entry_head(depot),
            fleet_assets=int(depot["fleet_assets"]),
            rentable_assets=int(depot["rentable_assets"]),
        )
        for depot in depots
    ]
    if "unattributed" in by_depot:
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
        shapes,
        by_depot,
        month_count=len(segments),
        exposure=exposure,
        fleet_bookings=fleet_bookings,
        fleet_total=fleet_total,
        labels=labels,
    )
    fastest, steepest = _finish_exact(
        entries,
        slope_key="_exact_slope_share",
        eligible=lambda e: len(segments) >= 3 and e["depot_code"] != "unattributed",
        drop_keys=("_exact_share_shift",),
    )
    direction_counts = _direction_counts(entries, _BOOKING_DIRECTIONS)
    fleet_trend = _trend(fleet_bookings, exposure, fleet_bookings, labels)
    fleet_totals = _month_sums(fleet_months, _blank_month())
    complete = _complete_flags(segments)
    return dict(
        starts_at=format_instant(starts),
        ends_at=format_instant(ends),
        category_code=category,
        months=[
            dict(
                **_month_head(year, month, labels, exposure, pos, complete[pos]),
                **fleet_months[pos],
                rate_bookings_per_day=_rounded(
                    Fraction(fleet_bookings[pos] * 86400, exposure[pos]), "0.0001"
                ),
                confirmation_rate_percent=_percent(
                    fleet_months[pos]["confirmed"], fleet_bookings[pos]
                ),
                cancellation_rate_percent=_percent(
                    fleet_months[pos]["cancelled"], fleet_bookings[pos]
                ),
            )
            for pos, (year, month, _) in enumerate(segments)
        ],
        depots=_select_entries(entries, code_key="depot_code", wanted=None, limit=cap)[0],
        totals=dict(
            **fleet_totals,
            months_touched=len(segments),
            complete_months=sum(complete),
            depots=len(depots),
            active_depots=sum(1 for s in shapes if s["active"]),
            depots_with_bookings=sum(
                1 for e in entries if int(e["bookings"]) > 0 and e["depot_code"] != "unattributed"
            ),
            unattributed_bookings=(
                sum(b["bookings"] for b in by_depot["unattributed"])
                if "unattributed" in by_depot
                else 0
            ),
            confirmation_rate_percent=_percent(fleet_totals["confirmed"], fleet_total),
            checkout_rate_percent=_percent(fleet_totals["checked_out"], fleet_totals["confirmed"]),
            return_rate_percent=_percent(fleet_totals["returned"], fleet_totals["checked_out"]),
            cancellation_rate_percent=_percent(fleet_totals["cancelled"], fleet_total),
            average_quoted_cents=(
                _rounded(Fraction(fleet_totals["quoted_cents"], fleet_total))
                if fleet_total
                else None
            ),
            fleet_direction=fleet_trend["direction"],
            fleet_slope_bookings_per_day_per_month=fleet_trend["slope_bookings_per_day_per_month"],
            fleet_slope_percent_of_mean=fleet_trend["slope_percent_of_mean"],
            direction_counts=direction_counts,
            fastest_growing_depot=str(fastest["depot_code"]) if fastest else None,
            steepest_declining_depot=str(steepest["depot_code"]) if steepest else None,
        ),
    )


depot_booking_trend = _rate_single_fn(
    depot_booking_trend_report, {"fleet_bookings": "bookings"}, head=("category_code",), pick=True
)


depot_booking_trend_rows = _scoped_rows_fn(
    "depot", "report is not a depot booking trend report", ("label", *_ROW_KEYS)
)
